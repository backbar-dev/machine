package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// The spend ledger's tests use a stubbed price list and a stubbed server
// list; no real Hetzner call is made.

// stubPrices: cpx12 costs 0.02 an hour everywhere, cpx22 0.05.
func stubPrices(context.Context) priceTable {
	return priceTable{Source: "stub", Hourly: map[string]float64{
		"cpx12@hel1": 0.02, "cpx22@hel1": 0.05, "cpx12@ash": 0.04}}
}

var t0 = time.Date(2026, 12, 10, 9, 0, 0, 0, time.UTC)

func liveServer(id, run, typ, loc string, created, expires time.Time) cloudServer {
	return cloudServer{ID: id, Name: "drill-" + run, Type: typ, Location: loc, Created: created,
		Labels: drillLabels(run, expires)}
}

func spendApp(t *testing.T, now time.Time) *app {
	t.Helper()
	return &app{stateDir: filepath.Join(t.TempDir(), "state"), now: func() time.Time { return now },
		out: &bytes.Buffer{}, errOut: &bytes.Buffer{}, budgetUSD: 10, prices: stubPrices}
}

func TestStartedHours(t *testing.T) {
	for _, c := range []struct {
		d    time.Duration
		want int
	}{{0, 1}, {time.Minute, 1}, {time.Hour, 1}, {time.Hour + time.Second, 2}, {3 * time.Hour, 3}, {170 * time.Minute, 3}} {
		if got := startedHours(t0, t0.Add(c.d)); got != c.want {
			t.Errorf("%s: %d hours, want %d", c.d, got, c.want)
		}
	}
}

func TestHoursInMonthSplitsAtMidnightUTC(t *testing.T) {
	from := time.Date(2026, 12, 1, 0, 0, 0, 0, time.UTC)
	to := time.Date(2027, 1, 1, 0, 0, 0, 0, time.UTC)
	start := time.Date(2026, 12, 31, 22, 30, 0, 0, time.UTC) // hours begin 22:30, 23:30, 00:30, 01:30
	end := start.Add(4 * time.Hour)
	if got := hoursInMonth(start, end, from, to); got != 2 {
		t.Errorf("December has %d of the hours, want 2", got)
	}
	jan, feb := to, to.AddDate(0, 1, 0)
	if got := hoursInMonth(start, end, jan, feb); got != 2 {
		t.Errorf("January has %d of the hours, want 2", got)
	}
	if got := hoursInMonth(start, end, from.AddDate(0, -1, 0), from); got != 0 {
		t.Errorf("November has %d hours, want 0", got)
	}
}

func TestCostIsPerStartedHourAtTheTypeAndLocationPrice(t *testing.T) {
	a := spendApp(t, t0.Add(5*time.Hour))
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(a.ledgerAppend(
		a.upEvent(liveServer("1", "a", "cpx12", "hel1", t0, t0.Add(3*time.Hour)), "up"),
		ledgerEvent{Event: "end", ServerID: "1", End: t0.Add(90 * time.Minute).Format(time.RFC3339), Reason: "down"}, // 2 hours
		a.upEvent(liveServer("2", "b", "cpx22", "hel1", t0, t0.Add(time.Hour)), "up"),
		ledgerEvent{Event: "end", ServerID: "2", End: t0.Add(time.Minute).Format(time.RFC3339), Reason: "down"}, // 1 hour
		a.upEvent(liveServer("3", "c", "cpx12", "ash", t0, t0.Add(4*time.Hour)), "up"),
		ledgerEvent{Event: "end", ServerID: "3", End: t0.Add(4 * time.Hour).Format(time.RFC3339), Reason: "reap"}, // 4 hours
	))
	rep, err := a.buildReport(stubPrices(nil))
	must(err)
	want := 2*0.02 + 1*0.05 + 4*0.04
	if d := rep.SpentUSD - want; d > 1e-9 || d < -1e-9 {
		t.Errorf("spent %v, want %v", rep.SpentUSD, want)
	}
	if len(rep.Boxes) != 3 || rep.RemainingUSD != 10-rep.CommittedUSD {
		t.Errorf("report: %+v", rep)
	}
}

func TestMonthIsCalendarUTC(t *testing.T) {
	a := spendApp(t, time.Date(2026, 12, 2, 0, 0, 0, 0, time.UTC))
	old := time.Date(2026, 11, 20, 0, 0, 0, 0, time.UTC)
	_ = a.ledgerAppend(a.upEvent(liveServer("1", "old", "cpx12", "hel1", old, old.Add(time.Hour)), "up"),
		ledgerEvent{Event: "end", ServerID: "1", End: old.Add(time.Hour).Format(time.RFC3339), Reason: "down"})
	rep, _ := a.buildReport(stubPrices(nil))
	if len(rep.Boxes) != 0 || rep.SpentUSD != 0 {
		t.Errorf("a November box counted in December: %+v", rep)
	}
}

func TestReconcileAdoptsAndEnds(t *testing.T) {
	now := t0.Add(10 * time.Hour)
	a := spendApp(t, now)
	// A: live, unknown to the ledger. B: in the ledger, gone, expired (the
	// reaper deleted it). C: in the ledger, gone before its expiry (by hand).
	b := liveServer("B", "b", "cpx12", "hel1", t0, t0.Add(3*time.Hour))
	c := liveServer("C", "c", "cpx12", "hel1", t0, t0.Add(12*time.Hour))
	_ = a.ledgerAppend(a.upEvent(b, "up"), a.upEvent(c, "up"))
	live := []cloudServer{liveServer("A", "a", "cpx12", "hel1", t0.Add(9*time.Hour), t0.Add(12*time.Hour))}
	if err := a.reconcile(live); err != nil {
		t.Fatal(err)
	}
	boxes, _, _ := a.readLedger()
	got := map[string]*ledgerBox{}
	for _, x := range boxes {
		got[x.ID] = x
	}
	if got["A"] == nil || !got["A"].End.IsZero() {
		t.Errorf("A was not adopted as an open box: %+v", got["A"])
	}
	if got["B"].End != t0.Add(3*time.Hour) {
		t.Errorf("B ended at %v, want its expiry", got["B"].End)
	}
	if got["C"].End != t0 {
		t.Errorf("C ended at %v, want when last seen (its start)", got["C"].End)
	}
	// A second reconcile writes nothing.
	before, _ := os.ReadFile(a.ledgerPath())
	_ = a.reconcile(live)
	after, _ := os.ReadFile(a.ledgerPath())
	if !bytes.Equal(before, after) {
		t.Errorf("a repeated reconcile changed the ledger")
	}
}

func TestReconcileEndsAtLastSeenWhenSeenPastExpiry(t *testing.T) {
	a := spendApp(t, t0.Add(10*time.Hour))
	s := liveServer("1", "x", "cpx12", "hel1", t0, t0.Add(3*time.Hour))
	_ = a.ledgerAppend(a.upEvent(s, "up"), ledgerEvent{Event: "seen", ServerID: "1", At: t0.Add(5 * time.Hour).Format(time.RFC3339)})
	_ = a.reconcile(nil)
	boxes, _, _ := a.readLedger()
	if boxes[0].End != t0.Add(5*time.Hour) {
		t.Errorf("ended at %v, want the later last-seen time", boxes[0].End)
	}
}

func TestLedgerIsAppendOnlyAndSkipsBadLines(t *testing.T) {
	a := spendApp(t, t0)
	_ = a.ledgerAppend(a.upEvent(liveServer("1", "a", "cpx12", "hel1", t0, t0.Add(time.Hour)), "up"))
	f, _ := os.OpenFile(a.ledgerPath(), os.O_APPEND|os.O_WRONLY, 0)
	f.WriteString("not json\n")
	f.Close()
	first, _ := os.ReadFile(a.ledgerPath())
	_ = a.ledgerAppend(ledgerEvent{Event: "end", ServerID: "1", End: t0.Format(time.RFC3339), Reason: "down"})
	second, _ := os.ReadFile(a.ledgerPath())
	if !bytes.HasPrefix(second, first) {
		t.Errorf("the ledger was rewritten, not appended")
	}
	boxes, bad, err := a.readLedger()
	if err != nil || bad != 1 || len(boxes) != 1 || boxes[0].End.IsZero() {
		t.Errorf("read: %v bad=%d boxes=%+v", err, bad, boxes)
	}
	if info, _ := os.Stat(a.ledgerPath()); info.Mode().Perm() != 0o600 {
		t.Errorf("ledger mode is %v", info.Mode().Perm())
	}
	for _, line := range strings.Split(strings.TrimSpace(string(second)), "\n")[:1] {
		var ev ledgerEvent
		if json.Unmarshal([]byte(line), &ev) != nil || ev.Run != "a" || ev.Type != "cpx12" || ev.Location != "hel1" || ev.Start == "" {
			t.Errorf("up line lacks name, type, location or start: %s", line)
		}
	}
}

func upOpts(name string, ttl time.Duration, soak bool) upOptions {
	return upOptions{name: name, serverType: "cpx12", location: "hel1", ttl: ttl, maxServers: 3, wait: false, soak: soak}
}

func TestUpRecordsInTheLedgerAndDownEndsIt(t *testing.T) {
	f, srv := newFake(t)
	f.clock = t0
	a, _ := testApp(t, f, srv.URL, t0)
	if err := a.up(context.Background(), upOpts("r1", 3*time.Hour, false)); err != nil {
		t.Fatal(err)
	}
	boxes, _, _ := a.readLedger()
	if len(boxes) != 1 || boxes[0].Run != "r1" || boxes[0].Type != "cpx12" || boxes[0].Location != "hel1" || !boxes[0].End.IsZero() {
		t.Fatalf("after up: %+v", boxes)
	}
	a.now = func() time.Time { return t0.Add(20 * time.Minute) }
	if err := a.down(context.Background(), "r1"); err != nil {
		t.Fatal(err)
	}
	boxes, _, _ = a.readLedger()
	if len(boxes) != 1 || boxes[0].End.IsZero() || boxes[0].EndReason != "down" {
		t.Errorf("after down: %+v", boxes)
	}
	rep, _ := a.buildReport(stubPrices(nil))
	if rep.SpentUSD != 0.02 {
		t.Errorf("a 20 minute box cost %v, want one hour at 0.02", rep.SpentUSD)
	}
}

func TestReapEndsTheBoxInTheLedger(t *testing.T) {
	f, srv := newFake(t)
	f.clock = t0
	a, _ := testApp(t, f, srv.URL, t0)
	if err := a.up(context.Background(), upOpts("r1", time.Hour, false)); err != nil {
		t.Fatal(err)
	}
	a.now = func() time.Time { return t0.Add(2 * time.Hour) }
	if err := a.reap(context.Background(), false); err != nil {
		t.Fatal(err)
	}
	boxes, _, _ := a.readLedger()
	if len(boxes) != 1 || boxes[0].EndReason != "reap" {
		t.Errorf("after reap: %+v", boxes)
	}
}

func TestUpRefusesPastTheBudgetAndCreatesNothing(t *testing.T) {
	f, srv := newFake(t)
	f.clock = t0
	a, _ := testApp(t, f, srv.URL, t0)
	// 11 hours at 0.02 is 0.22; ten dollars leaves room, so squeeze the budget.
	a.budgetUSD = 0.20
	err := a.up(context.Background(), upOpts("big", 11*time.Hour, false))
	if err == nil || !strings.Contains(err.Error(), "monthly budget") {
		t.Fatalf("want a budget refusal, got %v", err)
	}
	if len(f.servers) != 0 || len(f.keys) != 0 {
		t.Errorf("a refused up created %d servers and %d keys", len(f.servers), len(f.keys))
	}
	a.budgetUSD = 0.22
	if err := a.up(context.Background(), upOpts("big", 11*time.Hour, false)); err != nil {
		t.Errorf("a box exactly on the budget was refused: %v", err)
	}
}

func TestUpCountsRunningBoxesToTheirExpiry(t *testing.T) {
	f, srv := newFake(t)
	f.clock = t0
	a, _ := testApp(t, f, srv.URL, t0)
	a.budgetUSD = 0.10
	if err := a.up(context.Background(), upOpts("one", 3*time.Hour, false)); err != nil { // 0.06 committed
		t.Fatal(err)
	}
	// Billed so far is 0.02, but the first box is committed to 0.06, so two more hours (0.04) fit and three do not.
	if err := a.up(context.Background(), upOpts("two", 3*time.Hour, false)); err == nil {
		t.Errorf("the second box was allowed although the first was committed to its expiry")
	}
	if err := a.up(context.Background(), upOpts("two", 2*time.Hour, false)); err != nil {
		t.Errorf("a box that fits was refused: %v", err)
	}
}

func TestUpWarnsAtEightyPercent(t *testing.T) {
	f, srv := newFake(t)
	f.clock = t0
	a, _ := testApp(t, f, srv.URL, t0)
	a.budgetUSD = 0.10
	if err := a.up(context.Background(), upOpts("w", 4*time.Hour, false)); err != nil { // 0.08 = 80%
		t.Fatal(err)
	}
	if !strings.Contains(a.errOut.(*bytes.Buffer).String(), "warning") {
		t.Errorf("no warning at 80%%: %s", a.errOut)
	}
	g, srv2 := newFake(t)
	g.clock = t0
	b, _ := testApp(t, g, srv2.URL, t0)
	if err := b.up(context.Background(), upOpts("q", 3*time.Hour, false)); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(b.errOut.(*bytes.Buffer).String(), "warning") {
		t.Errorf("a warning well under 80%%")
	}
}

func TestSoakPrintsTheProjectedCostFirst(t *testing.T) {
	f, srv := newFake(t)
	f.clock = t0
	a, _ := testApp(t, f, srv.URL, t0)
	if err := a.up(context.Background(), upOpts("soak1", 7*24*time.Hour, true)); err != nil {
		t.Fatal(err)
	}
	msg := a.errOut.(*bytes.Buffer).String()
	if !strings.Contains(msg, "soak:") || !strings.Contains(msg, "168 hours") || !strings.Contains(msg, "US$3.36") {
		t.Errorf("no projection for the soak: %s", msg)
	}
	if i, j := strings.Index(msg, "soak:"), strings.Index(msg, "created the server"); i < 0 || j < 0 || i > j {
		t.Errorf("the projection did not come before the box was created")
	}
}

func TestSpendReport(t *testing.T) {
	f, srv := newFake(t)
	f.clock = t0
	a, out := testApp(t, f, srv.URL, t0)
	if err := a.up(context.Background(), upOpts("s1", 3*time.Hour, false)); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err := a.spend(context.Background(), false); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"2026-12", "s1", "running", "US$0.02", "US$0.06", "US$10.00", "US$9.94", "stub"} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("spend output lacks %q:\n%s", want, out)
		}
	}
	out.Reset()
	if err := a.spend(context.Background(), true); err != nil {
		t.Fatal(err)
	}
	var rep spendReport
	if err := json.Unmarshal(out.Bytes(), &rep); err != nil || len(rep.Boxes) != 1 || rep.BudgetUSD != 10 {
		t.Errorf("spend --json: %v %+v", err, rep)
	}
}

func TestBudgetComesFromTheRepoFileOnly(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("DRILLBOX_BUDGET_USD", "999")
	t.Setenv("DRILLBOX_BUDGET_FILE", "")
	if v, err := readBudget(); err != nil || v != 10 {
		t.Errorf("default budget: %v %v", v, err)
	}
	file := filepath.Join(dir, "budget.conf")
	os.WriteFile(file, []byte("# comment\nDRILLBOX_BUDGET_USD=7.5\n"), 0o600)
	t.Setenv("DRILLBOX_BUDGET_FILE", file)
	if v, err := readBudget(); err != nil || v != 7.5 {
		t.Errorf("file budget: %v %v", v, err)
	}
	os.WriteFile(file, []byte("DRILLBOX_BUDGET_USD=lots\n"), 0o600)
	if _, err := readBudget(); err == nil {
		t.Errorf("a bad budget was accepted")
	}
	var o, e bytes.Buffer
	if err := run(context.Background(), []string{"up", "--name", "x", "--budget", "99"}, &o, &e); err == nil {
		t.Errorf("up took a --budget option")
	}
	// The repo's own file must parse.
	t.Setenv("DRILLBOX_BUDGET_FILE", filepath.Join("..", "budget.conf"))
	if v, err := readBudget(); err != nil || v != 10 {
		t.Errorf("the repo budget.conf: %v %v", v, err)
	}
}

func TestPricingAPIParsedCachedAndFallsBack(t *testing.T) {
	calls := 0
	mock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/pricing" {
			http.NotFound(w, r)
			return
		}
		calls++
		w.Write([]byte(`{"pricing":{"currency":"EUR","primary_ips":[{"type":"ipv6","prices":[{"location":"hel1","price_hourly":{"gross":"9"}}]},
		 {"type":"ipv4","prices":[{"location":"hel1","price_hourly":{"net":"0.0010","gross":"0.0012"}}]}],
		 "server_types":[{"name":"cpx12","prices":[{"location":"hel1","price_hourly":{"gross":"0.0148"}}]},
		 {"name":"ccx63","prices":[{"location":"hel1","price_hourly":{"gross":"1"}}]}]}}`))
	}))
	defer mock.Close()
	h, err := newHetzner(mock.URL, strings.Repeat("b", 64))
	if err != nil {
		t.Fatal(err)
	}
	a := spendApp(t, t0)
	a.api, a.prices = h, nil
	tab := a.loadPrices(context.Background())
	if tab.Source != "Hetzner API" || len(tab.Hourly) != 1 {
		t.Fatalf("table: %+v", tab)
	}
	if got, want := tab.Hourly["cpx12@hel1"], (0.0148+0.0012)*eurToUSD; got < want-1e-9 || got > want+1e-9 {
		t.Errorf("cpx12@hel1 = %v, want %v", got, want)
	}
	if tab2 := a.loadPrices(context.Background()); calls != 1 || !strings.HasPrefix(tab2.Source, "cache") {
		t.Errorf("the second load called the API again (%d calls, %s)", calls, tab2.Source)
	}
	a.now = func() time.Time { return t0.Add(24 * time.Hour) }
	a.loadPrices(context.Background())
	if calls != 2 {
		t.Errorf("the next UTC day did not refetch (%d calls)", calls)
	}
	// API failure: the pinned table.
	mock.Close()
	b := spendApp(t, t0)
	b.api, b.prices = h, nil
	if tab := b.loadPrices(context.Background()); tab.Source != "pinned fallback" || tab.price("cpx12", "hel1") != fallbackHourlyUSD["cpx12"].eu {
		t.Errorf("no fallback on API failure: %+v", tab)
	}
}

func TestPriceOfAnUnknownPairErrsHigh(t *testing.T) {
	tab := priceTable{Hourly: map[string]float64{"cpx12@hel1": 0.02}}
	if p := tab.price("mystery", "hel1"); p < fallbackHourlyUSD["cpx22"].us {
		t.Errorf("unknown type priced at %v, below the dearest known", p)
	}
}
