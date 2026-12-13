package main

// The spend ledger. Hetzner has no spending cap, so drillbox keeps its own
// record of what each drill box costs, and `up` refuses a box that would take
// the month past the budget (docs/maintainers/drill-boxes.md, "The spend
// ledger").
//
// The ledger is an append-only file of JSON lines, ledger.jsonl in the state
// directory: an "up" line when a box starts, an "end" line when down or reap
// deletes it, a "seen" line each time a reconcile finds it still live. A
// reconcile reads the live server list and mends the ledger: it adopts a live
// box the ledger has never heard of, and ends a box that has vanished (one the
// reaper on another machine deleted).
//
// Cost is billed per started hour, at the hourly price of the server type plus
// its primary IPv4 address in that location.

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

const (
	defaultBudgetUSD = 10.0
	warnFraction     = 0.8
	// A "seen" line is written at most this often per box.
	seenEvery = 10 * time.Minute
	// Hetzner prices in euros unless the project bills in dollars; this
	// pinned rate (rounded up) converts euro prices, so the budget stays in
	// dollars.
	eurToUSD = 1.20
)

// fallbackHourlyUSD is the pinned price table used when the pricing API
// cannot be reached: the hourly price in US dollars of the server type plus
// its primary IPv4 address, GST included, rounded up. "eu" covers hel1, nbg1
// and fsn1; "us" covers ash and hil. Read from Hetzner's price list on
// 2026-12-07; check it against the live prices when the types change.
var fallbackHourlyUSD = map[string]struct{ eu, us float64 }{
	"cpx12": {0.021, 0.030},
	"cpx22": {0.034, 0.045},
	"cpx32": {0.064, 0.100},
	"cx23":  {0.012, 0.020},
	"cax11": {0.012, 0.020},
	"cpx11": {0.020, 0.028},
}

// priceTable holds hourly prices in US dollars by "type@location".
type priceTable struct {
	Source string             `json:"source"` // "Hetzner API", "cache" or "pinned fallback"
	Date   string             `json:"date"`   // UTC day fetched
	Hourly map[string]float64 `json:"hourly"`
}

func fallbackPrice(typ, loc string) (float64, bool) {
	p, ok := fallbackHourlyUSD[typ]
	if !ok {
		return 0, false
	}
	if loc == "ash" || loc == "hil" {
		return p.us, true
	}
	return p.eu, true
}

// price returns the hourly price of a type in a location. A pair the API list
// lacks falls back to the pinned table, and one that neither has is priced at
// the dearest known, so that the budget errs high.
func (t priceTable) price(typ, loc string) float64 {
	if p, ok := t.Hourly[typ+"@"+loc]; ok {
		return p
	}
	if p, ok := fallbackPrice(typ, loc); ok {
		return p
	}
	max := 0.0
	for _, p := range t.Hourly {
		max = math.Max(max, p)
	}
	for t := range fallbackHourlyUSD {
		for _, l := range []string{"hel1", "ash"} {
			if p, _ := fallbackPrice(t, l); p > max {
				max = p
			}
		}
	}
	return max
}

func pinnedTable() priceTable {
	t := priceTable{Source: "pinned fallback", Hourly: map[string]float64{}}
	for typ := range fallbackHourlyUSD {
		for _, loc := range []string{"hel1", "nbg1", "fsn1", "ash", "hil"} {
			t.Hourly[typ+"@"+loc], _ = fallbackPrice(typ, loc)
		}
	}
	return t
}

// pricer is implemented by a provider that can say what its servers cost.
type pricer interface {
	// HourlyPrices returns the gross hourly price of each server type plus
	// its primary IPv4, by "type@location", and the currency of the figures.
	HourlyPrices(ctx context.Context) (map[string]float64, string, error)
}

// loadPrices returns today's price table: the day's cache if there is one,
// else the provider's pricing API (cached for the rest of the UTC day), else
// the pinned fallback table. It never fails.
func (a *app) loadPrices(ctx context.Context) priceTable {
	if a.prices != nil {
		return a.prices(ctx)
	}
	today := a.now().UTC().Format("2006-01-02")
	cache := filepath.Join(a.stateDir, "prices.json")
	if data, err := os.ReadFile(cache); err == nil {
		var t priceTable
		if json.Unmarshal(data, &t) == nil && t.Date == today && len(t.Hourly) > 0 {
			t.Source = "cache of " + t.Date
			return t
		}
	}
	p, ok := a.api.(pricer)
	if !ok {
		return pinnedTable()
	}
	raw, cur, err := p.HourlyPrices(ctx)
	if err == nil && len(raw) == 0 {
		err = errors.New("the price list was empty")
	}
	if err != nil {
		a.logf("could not fetch prices (%v); using the pinned price table", err)
		return pinnedTable()
	}
	rate := 1.0
	switch strings.ToUpper(cur) {
	case "USD":
	case "EUR":
		rate = eurToUSD
	default:
		a.logf("prices are in %q, which drillbox cannot convert; using the pinned price table", cur)
		return pinnedTable()
	}
	t := priceTable{Source: "Hetzner API", Date: today, Hourly: map[string]float64{}}
	for k, v := range raw {
		t.Hourly[k] = v * rate
	}
	if err := os.MkdirAll(a.stateDir, 0o700); err == nil {
		if data, err := json.Marshal(t); err == nil {
			_ = os.WriteFile(cache, data, 0o600)
		}
	}
	return t
}

// ---- the ledger ----

type ledgerEvent struct {
	Event    string `json:"event"` // up, end, seen
	At       string `json:"at"`
	ServerID string `json:"server_id"`
	Run      string `json:"run,omitempty"`
	Name     string `json:"name,omitempty"`
	Type     string `json:"type,omitempty"`
	Location string `json:"location,omitempty"`
	Start    string `json:"start,omitempty"`
	Expires  string `json:"expires,omitempty"`
	End      string `json:"end,omitempty"`
	Reason   string `json:"reason,omitempty"` // down, reap, reconcile; or how an up began
}

type ledgerBox struct {
	ID, Run, Name, Type, Location string
	Start                         time.Time
	Expires                       time.Time // zero when unknown
	End                           time.Time // zero while open
	LastSeen                      time.Time
	EndReason                     string
}

func (a *app) ledgerPath() string { return filepath.Join(a.stateDir, "ledger.jsonl") }

func (a *app) ledgerAppend(evs ...ledgerEvent) error {
	if err := os.MkdirAll(a.stateDir, 0o700); err != nil {
		return err
	}
	f, err := os.OpenFile(a.ledgerPath(), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	defer f.Close()
	for _, ev := range evs {
		if ev.At == "" {
			ev.At = a.now().UTC().Format(time.RFC3339)
		}
		b, err := json.Marshal(ev)
		if err != nil {
			return err
		}
		if _, err := f.Write(append(b, '\n')); err != nil {
			return err
		}
	}
	return f.Sync()
}

func parseTime(s string) time.Time {
	t, _ := time.Parse(time.RFC3339, s)
	return t
}

// readLedger folds the ledger into one record per server, in order of first
// appearance. Unreadable lines are skipped and counted.
func (a *app) readLedger() ([]*ledgerBox, int, error) {
	f, err := os.Open(a.ledgerPath())
	if errors.Is(err, os.ErrNotExist) {
		return nil, 0, nil
	}
	if err != nil {
		return nil, 0, err
	}
	defer f.Close()
	var boxes []*ledgerBox
	byID := map[string]*ledgerBox{}
	bad := 0
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64*1024), 1<<20)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" {
			continue
		}
		var ev ledgerEvent
		if json.Unmarshal([]byte(line), &ev) != nil || ev.ServerID == "" {
			bad++
			continue
		}
		b := byID[ev.ServerID]
		switch ev.Event {
		case "up":
			if b != nil {
				continue
			}
			b = &ledgerBox{ID: ev.ServerID, Run: ev.Run, Name: ev.Name, Type: ev.Type, Location: ev.Location,
				Start: parseTime(ev.Start), Expires: parseTime(ev.Expires)}
			b.LastSeen = b.Start
			byID[ev.ServerID] = b
			boxes = append(boxes, b)
		case "seen":
			if b != nil {
				if t := parseTime(ev.At); t.After(b.LastSeen) {
					b.LastSeen = t
				}
			}
		case "end":
			if b != nil && b.End.IsZero() {
				b.End = parseTime(ev.End)
				b.EndReason = ev.Reason
			}
		default:
			bad++
		}
	}
	return boxes, bad, sc.Err()
}

func (a *app) upEvent(s cloudServer, reason string) ledgerEvent {
	start := s.Created
	if start.IsZero() {
		start = a.now()
	}
	ev := ledgerEvent{Event: "up", ServerID: s.ID, Run: s.Labels[labelRun], Name: s.Name, Type: s.Type,
		Location: s.Location, Start: start.UTC().Format(time.RFC3339), Reason: reason}
	if exp, ok := expiry(s.Labels); ok {
		ev.Expires = exp.UTC().Format(time.RFC3339)
	}
	return ev
}

// reconcile mends the ledger from the live drill servers: it adopts a live
// server the ledger lacks (made before the ledger, or on another machine),
// notes that open boxes are still live, and ends an open box that is no
// longer live. A box that vanished at or after its expiry was deleted by a
// reaper, at the expiry or when last seen live, whichever is later; one that
// vanished before its expiry was deleted by hand, and ends when last seen.
func (a *app) reconcile(live []cloudServer) error {
	boxes, _, err := a.readLedger()
	if err != nil {
		return err
	}
	now := a.now()
	known := map[string]*ledgerBox{}
	for _, b := range boxes {
		known[b.ID] = b
	}
	liveIDs := map[string]bool{}
	var evs []ledgerEvent
	for _, s := range live {
		liveIDs[s.ID] = true
		if b := known[s.ID]; b == nil {
			evs = append(evs, a.upEvent(s, "reconcile"), ledgerEvent{Event: "seen", ServerID: s.ID})
		} else if b.End.IsZero() && now.Sub(b.LastSeen) >= seenEvery {
			evs = append(evs, ledgerEvent{Event: "seen", ServerID: s.ID})
		}
	}
	for _, b := range boxes {
		if !b.End.IsZero() || liveIDs[b.ID] {
			continue
		}
		end := b.LastSeen
		if !b.Expires.IsZero() && !now.Before(b.Expires) && b.Expires.After(end) {
			end = b.Expires
		}
		if end.After(now) {
			end = now
		}
		evs = append(evs, ledgerEvent{Event: "end", ServerID: b.ID, End: end.UTC().Format(time.RFC3339), Reason: "reconcile"})
	}
	if len(evs) == 0 {
		return nil
	}
	return a.ledgerAppend(evs...)
}

// ledgerEnd records that down or reap deleted these servers now.
func (a *app) ledgerEnd(ids []string, reason string) {
	var evs []ledgerEvent
	end := a.now().UTC().Format(time.RFC3339)
	for _, id := range ids {
		evs = append(evs, ledgerEvent{Event: "end", ServerID: id, End: end, Reason: reason})
	}
	if len(evs) == 0 {
		return
	}
	if err := a.ledgerAppend(evs...); err != nil {
		a.logf("could not write the spend ledger %s: %v", a.ledgerPath(), err)
	}
}

// ---- cost ----

// startedHours is the number of hours billed for a box that lived from start
// to end: each started hour counts, and a box counts at least one.
func startedHours(start, end time.Time) int {
	if !end.After(start) {
		return 1
	}
	return int(math.Ceil(float64(end.Sub(start)) / float64(time.Hour)))
}

// hoursInMonth counts the billed hours whose start falls inside [from, to).
// A box that crosses midnight at the month's end is billed to the month each
// hour begins in.
func hoursInMonth(start, end, from, to time.Time) int {
	total := startedHours(start, end)
	lo := 0
	if from.After(start) {
		lo = int(math.Ceil(float64(from.Sub(start)) / float64(time.Hour)))
	}
	hi := total - 1
	if to.After(start) {
		if k := int(math.Ceil(float64(to.Sub(start))/float64(time.Hour))) - 1; k < hi {
			hi = k
		}
	} else {
		hi = -1
	}
	if hi < lo {
		return 0
	}
	return hi - lo + 1
}

func monthBounds(now time.Time) (time.Time, time.Time) {
	n := now.UTC()
	from := time.Date(n.Year(), n.Month(), 1, 0, 0, 0, 0, time.UTC)
	return from, from.AddDate(0, 1, 0)
}

type spendLine struct {
	Run       string  `json:"run"`
	ServerID  string  `json:"server_id"`
	Type      string  `json:"type"`
	Location  string  `json:"location"`
	Start     string  `json:"start"`
	End       string  `json:"end,omitempty"` // empty while the box is live
	EndReason string  `json:"end_reason,omitempty"`
	Hours     int     `json:"hours"`
	HourlyUSD float64 `json:"hourly_usd"`
	CostUSD   float64 `json:"cost_usd"`
	// For a live box: the cost if it runs to its expiry.
	CommittedUSD float64 `json:"committed_usd,omitempty"`
}

type spendReport struct {
	Month          string      `json:"month"`
	Boxes          []spendLine `json:"boxes"`
	SpentUSD       float64     `json:"spent_usd"`     // billed so far
	CommittedUSD   float64     `json:"committed_usd"` // spent, plus live boxes run to expiry
	BudgetUSD      float64     `json:"budget_usd"`
	RemainingUSD   float64     `json:"remaining_usd"` // budget less committed
	PriceSource    string      `json:"price_source"`
	UnreadableRows int         `json:"unreadable_ledger_lines"`
}

func (a *app) buildReport(prices priceTable) (spendReport, error) {
	boxes, bad, err := a.readLedger()
	if err != nil {
		return spendReport{}, err
	}
	now := a.now()
	from, to := monthBounds(now)
	r := spendReport{Month: from.Format("2006-01"), Boxes: []spendLine{}, BudgetUSD: a.budgetUSD,
		PriceSource: prices.Source, UnreadableRows: bad}
	for _, b := range boxes {
		if b.Start.IsZero() {
			continue
		}
		hourly := prices.price(b.Type, b.Location)
		end := b.End
		line := spendLine{Run: b.Run, ServerID: b.ID, Type: b.Type, Location: b.Location,
			Start: b.Start.UTC().Format(time.RFC3339), HourlyUSD: hourly, EndReason: b.EndReason}
		billedTo := end
		if end.IsZero() {
			billedTo = now
		} else {
			line.End = end.UTC().Format(time.RFC3339)
		}
		line.Hours = hoursInMonth(b.Start, billedTo, from, to)
		line.CostUSD = float64(line.Hours) * hourly
		if end.IsZero() {
			runTo := now
			if b.Expires.After(now) {
				runTo = b.Expires
			}
			line.CommittedUSD = float64(hoursInMonth(b.Start, runTo, from, to)) * hourly
		}
		if line.Hours == 0 && line.CommittedUSD == 0 {
			continue // none of it in this month
		}
		r.SpentUSD += line.CostUSD
		if end.IsZero() {
			r.CommittedUSD += line.CommittedUSD
		} else {
			r.CommittedUSD += line.CostUSD
		}
		r.Boxes = append(r.Boxes, line)
	}
	r.RemainingUSD = r.BudgetUSD - r.CommittedUSD
	return r, nil
}

// readBudget reads DRILLBOX_BUDGET_USD from the repo's budget.conf, which the
// wrapper names in DRILLBOX_BUDGET_FILE. There is no other source: the budget
// is not an option and not an environment variable.
func readBudget() (float64, error) {
	path := os.Getenv("DRILLBOX_BUDGET_FILE")
	if path == "" {
		return defaultBudgetUSD, nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return 0, fmt.Errorf("could not read the budget file %s: %w", path, err)
	}
	for _, line := range strings.Split(string(data), "\n") {
		k, v, ok := strings.Cut(strings.TrimSpace(line), "=")
		if !ok || strings.TrimSpace(k) != "DRILLBOX_BUDGET_USD" {
			continue
		}
		n, err := strconv.ParseFloat(strings.TrimSpace(v), 64)
		if err != nil || n <= 0 || n > 10000 {
			return 0, fmt.Errorf("DRILLBOX_BUDGET_USD in %s is %q, which is not a positive number of dollars", path, strings.TrimSpace(v))
		}
		return n, nil
	}
	return 0, fmt.Errorf("%s does not set DRILLBOX_BUDGET_USD", path)
}

func usd(v float64) string { return fmt.Sprintf("US$%.2f", v) }

// budgetCheck runs before up creates anything. It reconciles the ledger with
// the live servers, adds this month's committed spend (what has been billed,
// plus what live boxes will cost if they run to their expiry) to the worst
// case for the new box, and refuses past the budget.
func (a *app) budgetCheck(ctx context.Context, live []cloudServer, o upOptions) error {
	if err := a.reconcile(live); err != nil {
		return fmt.Errorf("could not update the spend ledger %s: %w", a.ledgerPath(), err)
	}
	prices := a.loadPrices(ctx)
	rep, err := a.buildReport(prices)
	if err != nil {
		return fmt.Errorf("could not read the spend ledger %s: %w", a.ledgerPath(), err)
	}
	hourly := prices.price(o.serverType, o.location)
	hours := startedHours(a.now(), a.now().Add(o.ttl))
	worst := float64(hours) * hourly
	total := rep.CommittedUSD + worst
	if o.soak {
		a.logf("soak: %s in %s costs about %s an hour, so %d hours is %s at most; this month's drill spending would reach %s of the %s budget (prices: %s)",
			o.serverType, o.location, usd(hourly), hours, usd(worst), usd(total), usd(a.budgetUSD), prices.Source)
	}
	if total > a.budgetUSD+1e-9 {
		return fmt.Errorf("this box could cost up to %s (%d hours at %s), and drill spending for %s is already %s counting boxes still running to their expiry, "+
			"which would make %s against the %s monthly budget; run drillbox spend, and drillbox down for any box you no longer need. The budget is DRILLBOX_BUDGET_USD in scripts/drillbox/budget.conf",
			usd(worst), hours, usd(hourly), rep.Month, usd(rep.CommittedUSD), usd(total), usd(a.budgetUSD))
	}
	if total >= warnFraction*a.budgetUSD-1e-9 {
		a.logf("warning: with this box, drill spending for %s could reach %s, which is %.0f%% of the %s monthly budget",
			rep.Month, usd(total), 100*total/a.budgetUSD, usd(a.budgetUSD))
	}
	return nil
}

func (a *app) spend(ctx context.Context, asJSON bool) error {
	if servers, err := a.drillServers(ctx); err != nil {
		a.logf("could not read the live server list (%v); the ledger is shown as it stands", err)
	} else if err := a.reconcile(servers); err != nil {
		a.logf("could not update the spend ledger: %v", err)
	}
	prices := a.loadPrices(ctx)
	rep, err := a.buildReport(prices)
	if err != nil {
		return err
	}
	if asJSON {
		return a.printJSON(rep)
	}
	sort.SliceStable(rep.Boxes, func(i, j int) bool { return rep.Boxes[i].Start < rep.Boxes[j].Start })
	fmt.Fprintf(a.out, "Drill box spending for %s (UTC)\n\n", rep.Month)
	if len(rep.Boxes) == 0 {
		fmt.Fprintln(a.out, "No drill boxes this month.")
	} else {
		fmt.Fprintf(a.out, "%-18s %-6s %-5s %-20s %-20s %5s %9s\n", "RUN", "TYPE", "WHERE", "START", "END", "HOURS", "COST")
		for _, b := range rep.Boxes {
			end := "running"
			if b.End != "" {
				end = strings.TrimSuffix(strings.Replace(b.End, "T", " ", 1), "Z")
			}
			cost := usd(b.CostUSD)
			if b.CommittedUSD > 0 {
				cost += "*"
			}
			fmt.Fprintf(a.out, "%-18s %-6s %-5s %-20s %-20s %5d %9s\n", b.Run, b.Type, b.Location,
				strings.TrimSuffix(strings.Replace(b.Start, "T", " ", 1), "Z"), end, b.Hours, cost)
		}
	}
	fmt.Fprintf(a.out, "\nBilled so far:       %s\n", usd(rep.SpentUSD))
	fmt.Fprintf(a.out, "Committed to expiry: %s  (* a running box costs more if it runs to its expiry)\n", usd(rep.CommittedUSD))
	fmt.Fprintf(a.out, "Monthly budget:      %s\n", usd(rep.BudgetUSD))
	fmt.Fprintf(a.out, "Remaining:           %s\n", usd(rep.RemainingUSD))
	fmt.Fprintf(a.out, "Prices: %s; billed per started hour, server plus primary IPv4.\n", rep.PriceSource)
	return nil
}
