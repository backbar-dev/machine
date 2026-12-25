package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Every drill resource carries labelDrill=1, and drillbox touches nothing
// else: each list asks the API for the label, and each delete checks the
// label again on the resource itself (isDrill), so a selector the API
// ignored, or a typo here, still cannot reach another server.
const (
	labelDrill   = "backbar-drill"
	labelExpires = "expires"
	labelRun     = "run"

	defaultTTL = 3 * time.Hour
	minTTL     = 10 * time.Minute
	maxTTL     = 12 * time.Hour
	// A soak (drill-rebuild's soak stage) leaves a box running unattended
	// for days; only up --soak may ask for more than maxTTL, and never more
	// than this.
	maxSoakTTL = 14 * 24 * time.Hour
	defaultMax = 3
	ceilingMax = 5
	// A key younger than this, with no server yet, may belong to an up that
	// is still creating its server, so reap leaves it alone.
	orphanGrace = 15 * time.Minute
)

// drillSel selects drill resources; runSel one run's.
var drillSel = map[string]string{labelDrill: "1"}

func runSel(name string) map[string]string { return map[string]string{labelDrill: "1", labelRun: name} }

var runName = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,29}$`)

func isDrill(labels map[string]string) bool { return labels[labelDrill] == "1" }

// parseTTL accepts a Go duration (90m, 3h, 2h30m) or a whole number of
// days (7d) between minTTL and max (maxTTL, or maxSoakTTL for a soak).
func parseTTL(s string, max time.Duration) (time.Duration, error) {
	s = strings.TrimSpace(s)
	var d time.Duration
	var err error
	if n, ok := strings.CutSuffix(s, "d"); ok {
		var days int64
		days, err = strconv.ParseInt(n, 10, 64)
		if err == nil && days > 0 && days <= 365 {
			d = time.Duration(days) * 24 * time.Hour
		} else if err == nil {
			err = fmt.Errorf("bad day count")
		}
	} else {
		d, err = time.ParseDuration(s)
	}
	if err != nil {
		return 0, fmt.Errorf("--ttl %q is not a duration such as 90m, 3h or 7d", s)
	}
	if d < minTTL {
		return 0, fmt.Errorf("--ttl %s is shorter than the %s minimum", d, minTTL)
	}
	if d > max {
		hint := ""
		if max == maxTTL {
			hint = " (only up --soak may ask for longer, up to 14 days)"
		}
		return 0, fmt.Errorf("--ttl %s is longer than the %s maximum%s", d, max, hint)
	}
	return d, nil
}

// expiry reads a resource's expires label. A missing or unreadable label
// counts as already expired, so that reap removes the resource (fail safe).
func expiry(labels map[string]string) (time.Time, bool) {
	v, ok := labels[labelExpires]
	if !ok {
		return time.Time{}, false
	}
	n, err := strconv.ParseInt(v, 10, 64)
	if err != nil || n <= 0 {
		return time.Time{}, false
	}
	return time.Unix(n, 0), true
}

type app struct {
	api      provider
	stateDir string // one directory per run, holding its key and ssh config
	now      func() time.Time
	out      io.Writer
	errOut   io.Writer
	keygen   func(path, comment string) error
	waitSSH  func(ctx context.Context, cfg, host string, timeout time.Duration) error
	poll     time.Duration
	maxWait  time.Duration
	// The spend ledger (spend.go): the monthly budget in US dollars, and a
	// stand-in for the price list that tests supply.
	budgetUSD float64
	prices    func(ctx context.Context) priceTable
}

func (a *app) logf(format string, args ...any) {
	fmt.Fprintf(a.errOut, "drillbox: "+format+"\n", args...)
}

func (a *app) printJSON(v any) error {
	enc := json.NewEncoder(a.out)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}

type upOptions struct {
	name, serverType, location string
	ttl                        time.Duration
	maxServers                 int
	wait, soak                 bool
}

// box is what up prints and saves as box.json: everything a drill script
// needs to reach the server.
type box struct {
	Run        string `json:"run"`
	Provider   string `json:"provider"`
	ServerID   string `json:"server_id"`
	ServerName string `json:"server_name"`
	IPv4       string `json:"ipv4"`
	IPv6       string `json:"ipv6,omitempty"`
	SSHPort    int    `json:"ssh_port"`
	SSHUser    string `json:"ssh_user"`
	SSHHost    string `json:"ssh_host"`
	SSHConfig  string `json:"ssh_config"`
	KeyPath    string `json:"key_path"`
	KnownHosts string `json:"known_hosts"`
	Type       string `json:"type"`
	Location   string `json:"location"`
	Expires    int64  `json:"expires"`
	ExpiresAt  string `json:"expires_at"`
}

func (a *app) runDir(name string) string { return filepath.Join(a.stateDir, name) }

func (a *app) up(ctx context.Context, o upOptions) error {
	if !runName.MatchString(o.name) {
		return fmt.Errorf("--name %q must be 1-30 lower-case letters, digits or hyphens, starting with a letter or digit", o.name)
	}
	limit := maxTTL
	if o.soak {
		limit = maxSoakTTL
	}
	if o.ttl < minTTL || o.ttl > limit {
		return fmt.Errorf("the TTL must be between %s and %s", minTTL, limit)
	}
	if o.maxServers < 1 || o.maxServers > ceilingMax {
		return fmt.Errorf("--max-servers must be between 1 and %d", ceilingMax)
	}

	if err := a.api.Validate(ctx, o.serverType, o.location); err != nil {
		return err
	}
	servers, err := a.drillServers(ctx)
	if err != nil {
		return err
	}
	for _, s := range servers {
		if s.Labels[labelRun] == o.name {
			return fmt.Errorf("a drill server for the run %q already exists (%s, id %s); run drillbox down --name %s first", o.name, s.Name, s.ID, o.name)
		}
	}
	if len(servers) >= o.maxServers {
		return fmt.Errorf("%d drill servers already exist, and the limit is %d; run drillbox reap, or drillbox down for one of: %s",
			len(servers), o.maxServers, runNames(servers))
	}

	if err := a.budgetCheck(ctx, servers, o); err != nil {
		return err
	}

	expires := a.now().Add(o.ttl)
	labels := map[string]string{
		labelDrill:   "1",
		labelRun:     o.name,
		labelExpires: strconv.FormatInt(expires.Unix(), 10),
	}
	if o.soak {
		labels["soak"] = "1"
	}

	dir := a.runDir(o.name)
	if err := os.MkdirAll(a.stateDir, 0o700); err != nil {
		return err
	}
	if err := os.RemoveAll(dir); err != nil {
		return err
	}
	if err := os.Mkdir(dir, 0o700); err != nil {
		return err
	}
	keyPath := filepath.Join(dir, "id_ed25519")
	if err := a.keygen(keyPath, "backbar-drill-"+o.name); err != nil {
		return fmt.Errorf("could not make the run's SSH key: %w", err)
	}
	pub, err := os.ReadFile(keyPath + ".pub")
	if err != nil {
		return err
	}

	// A key left by an earlier up of the same run that failed part-way has
	// the same name; it is a drill key, so it is replaced.
	keyName := "backbar-drill-" + o.name
	if old, err := a.api.ListKeys(ctx, runSel(o.name)); err == nil {
		for _, k := range old {
			if isDrill(k.Labels) && k.Labels[labelRun] == o.name {
				if err := a.api.DeleteKey(ctx, k.ID); err != nil {
					return err
				}
			}
		}
	} else {
		return err
	}
	key, err := a.api.CreateKey(ctx, keyName, strings.TrimSpace(string(pub)), labels)
	if err != nil {
		os.RemoveAll(dir)
		return fmt.Errorf("could not upload the run's SSH key: %w", err)
	}
	a.logf("uploaded the run's SSH key %s (id %s)", keyName, key.ID)

	srv, err := a.api.CreateServer(ctx, serverSpec{
		Name: "drill-" + o.name, Type: o.serverType, Location: o.location, KeyID: key.ID,
		Labels: labels, UserData: expiryUserData(expires, o.ttl),
	})
	if err != nil {
		if derr := a.api.DeleteKey(ctx, key.ID); derr != nil {
			a.logf("could not delete the run's SSH key after the failure: %v", derr)
		}
		os.RemoveAll(dir)
		return fmt.Errorf("could not create the server: %w", err)
	}
	a.logf("created the server %s (id %s, %s in %s), expiring at %s", srv.Name, srv.ID, o.serverType, o.location, expires.UTC().Format(time.RFC3339))

	if err := a.ledgerAppend(a.upEvent(srv, "up")); err != nil {
		a.logf("could not write the spend ledger %s: %v (a later up or drillbox spend adopts the box)", a.ledgerPath(), err)
	}

	// From here a failure leaves a labelled server that down or reap removes.
	deadline := a.now().Add(a.maxWait)
	for srv.Status != "running" || srv.IPv4 == "" {
		if a.now().After(deadline) {
			return fmt.Errorf("the server %s was not running after %s; run drillbox down --name %s", srv.ID, a.maxWait, o.name)
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(a.poll):
		}
		if srv, err = a.api.GetServer(ctx, srv.ID); err != nil {
			return err
		}
	}

	b := box{
		Run: o.name, Provider: a.api.Name(), ServerID: srv.ID, ServerName: srv.Name, IPv4: srv.IPv4, IPv6: srv.IPv6, SSHPort: 22, SSHUser: "root",
		SSHHost: "drill-" + o.name, SSHConfig: filepath.Join(dir, "ssh_config"), KeyPath: keyPath,
		KnownHosts: filepath.Join(dir, "known_hosts"), Type: o.serverType, Location: o.location,
		Expires: expires.Unix(), ExpiresAt: expires.UTC().Format(time.RFC3339),
	}
	if err := writeSSHConfig(b); err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(dir, "box.json"), b); err != nil {
		return err
	}
	if o.wait {
		a.logf("waiting for SSH on %s", b.IPv4)
		if err := a.waitSSH(ctx, b.SSHConfig, b.SSHHost, a.maxWait); err != nil {
			return fmt.Errorf("SSH did not answer on %s: %w; run drillbox down --name %s", b.IPv4, err, o.name)
		}
	}
	return a.printJSON(b)
}

// writeSSHConfig writes the run's own ssh_config, so that every drill script
// reaches the box with `ssh -F <ssh_config> <ssh_host>`, with the run's key
// and known_hosts file only. HostKeyAlias keeps the pinned host key under the
// run's name, whatever address and port the box has. The file does not say that
// a new host key is accepted: sshWait does that once, so that a tool under test
// which relies on such a setting fails here as it would for an operator.
func writeSSHConfig(b box) error {
	cfg := fmt.Sprintf(`# Written by drillbox up for the run %s; deleted by drillbox down.
Host %s
  HostName %s
  Port %d
  User %s
  IdentityFile %s
  IdentitiesOnly yes
  UserKnownHostsFile %s
  HostKeyAlias %s
  BatchMode yes
  ConnectTimeout 15
  ServerAliveInterval 15
  ServerAliveCountMax 8
  LogLevel ERROR
`, b.Run, b.SSHHost, b.IPv4, b.SSHPort, b.SSHUser, b.KeyPath, b.KnownHosts, b.SSHHost)
	return os.WriteFile(b.SSHConfig, []byte(cfg), 0o600)
}

func writeJSON(path string, v any) error {
	data, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(data, '\n'), 0o600)
}

// drillServers lists the servers that carry the drill label, and drops any
// the API returned without it.
func (a *app) drillServers(ctx context.Context) ([]cloudServer, error) {
	all, err := a.api.ListServers(ctx, drillSel)
	if err != nil {
		return nil, err
	}
	var out []cloudServer
	for _, s := range all {
		if isDrill(s.Labels) {
			out = append(out, s)
		}
	}
	return out, nil
}

func (a *app) drillKeys(ctx context.Context) ([]cloudKey, error) {
	all, err := a.api.ListKeys(ctx, drillSel)
	if err != nil {
		return nil, err
	}
	var out []cloudKey
	for _, k := range all {
		if isDrill(k.Labels) {
			out = append(out, k)
		}
	}
	return out, nil
}

type downResult struct {
	Run            string   `json:"run"`
	DeletedServers []string `json:"deleted_servers"`
	DeletedKeys    []string `json:"deleted_ssh_keys"`
}

// down deletes the run's server and SSH key, and its local directory. It
// succeeds when there is nothing left to delete.
func (a *app) down(ctx context.Context, name string) error {
	if !runName.MatchString(name) {
		return fmt.Errorf("--name %q is not a run name", name)
	}
	res := downResult{Run: name, DeletedServers: []string{}, DeletedKeys: []string{}}
	servers, err := a.drillServers(ctx)
	if err != nil {
		return err
	}
	if err := a.reconcile(servers); err != nil {
		a.logf("could not update the spend ledger: %v", err)
	}
	for _, s := range servers {
		if s.Labels[labelRun] != name {
			continue
		}
		if err := a.api.DeleteServer(ctx, s.ID); err != nil {
			return fmt.Errorf("could not delete the server %s: %w", s.ID, err)
		}
		a.logf("deleted the server %s (id %s)", s.Name, s.ID)
		res.DeletedServers = append(res.DeletedServers, s.ID)
		a.ledgerEnd([]string{s.ID}, "down")
	}
	ks, err := a.drillKeys(ctx)
	if err != nil {
		return err
	}
	for _, k := range ks {
		if k.Labels[labelRun] != name {
			continue
		}
		if err := a.api.DeleteKey(ctx, k.ID); err != nil {
			return fmt.Errorf("could not delete the SSH key %s: %w", k.ID, err)
		}
		a.logf("deleted the SSH key %s (id %s)", k.Name, k.ID)
		res.DeletedKeys = append(res.DeletedKeys, k.ID)
	}
	if err := os.RemoveAll(a.runDir(name)); err != nil {
		return err
	}
	if len(res.DeletedServers)+len(res.DeletedKeys) == 0 {
		a.logf("nothing to delete for the run %s", name)
	}
	return a.printJSON(res)
}

type reapEntry struct {
	Kind   string `json:"kind"`
	ID     string `json:"id"`
	Name   string `json:"name"`
	Run    string `json:"run"`
	Reason string `json:"reason"`
}

type reapResult struct {
	DryRun  bool        `json:"dry_run"`
	Reaped  []reapEntry `json:"reaped"`
	Kept    []reapEntry `json:"kept"`
	Errors  []string    `json:"errors"`
	Checked string      `json:"checked_at"`
}

// reap deletes every drill server past its expiry, or with no readable
// expiry, and every drill SSH key with no live server of its run. It never
// looks at a resource without the drill label.
func (a *app) reap(ctx context.Context, dryRun bool) error {
	now := a.now()
	res := reapResult{DryRun: dryRun, Reaped: []reapEntry{}, Kept: []reapEntry{}, Errors: []string{}, Checked: now.UTC().Format(time.RFC3339)}
	servers, err := a.drillServers(ctx)
	if err != nil {
		return err
	}
	if !dryRun {
		if err := a.reconcile(servers); err != nil {
			a.logf("could not update the spend ledger: %v", err)
		}
	}
	live := map[string]bool{}
	for _, s := range servers {
		e := reapEntry{Kind: "server", ID: s.ID, Name: s.Name, Run: s.Labels[labelRun]}
		exp, ok := expiry(s.Labels)
		switch {
		case !ok:
			e.Reason = "no readable expires label"
		case !now.Before(exp):
			e.Reason = "expired at " + exp.UTC().Format(time.RFC3339)
		default:
			e.Reason = "expires at " + exp.UTC().Format(time.RFC3339)
			res.Kept = append(res.Kept, e)
			live[e.Run] = true
			continue
		}
		if !dryRun {
			if err := a.api.DeleteServer(ctx, s.ID); err != nil {
				res.Errors = append(res.Errors, fmt.Sprintf("server %s: %v", s.ID, err))
				live[e.Run] = true
				continue
			}
		}
		res.Reaped = append(res.Reaped, e)
		if !dryRun {
			a.ledgerEnd([]string{e.ID}, "reap")
		}
	}
	ks, err := a.drillKeys(ctx)
	if err != nil {
		return err
	}
	for _, k := range ks {
		e := reapEntry{Kind: "ssh_key", ID: k.ID, Name: k.Name, Run: k.Labels[labelRun]}
		if live[e.Run] && e.Run != "" {
			e.Reason = "its run's server is live"
			res.Kept = append(res.Kept, e)
			continue
		}
		exp, ok := expiry(k.Labels)
		if ok && now.Before(exp) && now.Sub(k.Created) < orphanGrace {
			e.Reason = "no server yet, but made under " + orphanGrace.String() + " ago"
			res.Kept = append(res.Kept, e)
			continue
		}
		e.Reason = "no live server for its run"
		if !dryRun {
			if err := a.api.DeleteKey(ctx, k.ID); err != nil {
				res.Errors = append(res.Errors, fmt.Sprintf("ssh_key %s: %v", k.ID, err))
				continue
			}
		}
		res.Reaped = append(res.Reaped, e)
	}
	// The local directory of a run that has nothing left at Hetzner holds
	// only a key that opens nothing; it goes too.
	if !dryRun {
		if entries, err := os.ReadDir(a.stateDir); err == nil {
			for _, d := range entries {
				if !d.IsDir() || live[d.Name()] || !runName.MatchString(d.Name()) {
					continue
				}
				if info, err := d.Info(); err == nil && now.Sub(info.ModTime()) > orphanGrace {
					os.RemoveAll(filepath.Join(a.stateDir, d.Name()))
				}
			}
		}
	}
	for _, e := range res.Reaped {
		verb := "deleted"
		if dryRun {
			verb = "would delete"
		}
		a.logf("%s the %s %s (id %s): %s", verb, e.Kind, e.Name, e.ID, e.Reason)
	}
	if err := a.printJSON(res); err != nil {
		return err
	}
	if len(res.Errors) > 0 {
		return errors.New(strings.Join(res.Errors, "; "))
	}
	return nil
}

type listEntry struct {
	Run       string `json:"run"`
	ID        string `json:"id"`
	Name      string `json:"name"`
	Status    string `json:"status"`
	Type      string `json:"type"`
	Location  string `json:"location"`
	IPv4      string `json:"ipv4"`
	ExpiresAt string `json:"expires_at"`
	Expired   bool   `json:"expired"`
}

func (a *app) list(ctx context.Context, asJSON bool) error {
	servers, err := a.drillServers(ctx)
	if err != nil {
		return err
	}
	sort.Slice(servers, func(i, j int) bool { return servers[i].Name < servers[j].Name })
	entries := []listEntry{}
	for _, s := range servers {
		e := listEntry{Run: s.Labels[labelRun], ID: s.ID, Name: s.Name, Status: s.Status, Type: s.Type,
			Location: s.Location, IPv4: s.IPv4, Expired: true, ExpiresAt: "none"}
		if exp, ok := expiry(s.Labels); ok {
			e.ExpiresAt = exp.UTC().Format(time.RFC3339)
			e.Expired = !a.now().Before(exp)
		}
		entries = append(entries, e)
	}
	if asJSON {
		return a.printJSON(entries)
	}
	if len(entries) == 0 {
		fmt.Fprintln(a.out, "No drill servers.")
		return nil
	}
	fmt.Fprintf(a.out, "%-20s %-10s %-9s %-6s %-6s %-16s %s\n", "RUN", "ID", "STATUS", "TYPE", "WHERE", "IPV4", "EXPIRES")
	for _, e := range entries {
		exp := e.ExpiresAt
		if e.Expired {
			exp += " (reap deletes it)"
		}
		fmt.Fprintf(a.out, "%-20s %-10s %-9s %-6s %-6s %-16s %s\n", e.Run, e.ID, e.Status, e.Type, e.Location, e.IPv4, exp)
	}
	return nil
}

func runNames(ss []cloudServer) string {
	var ns []string
	for _, s := range ss {
		ns = append(ns, s.Labels[labelRun])
	}
	sort.Strings(ns)
	return strings.Join(ns, ", ")
}

// sshKeygen makes the run's ed25519 key with ssh-keygen, with no passphrase:
// the key lives only as long as the run, in a 0700 directory.
func sshKeygen(path, comment string) error {
	cmd := exec.Command("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", path)
	cmd.Stdout, cmd.Stderr = io.Discard, os.Stderr
	return cmd.Run()
}

// sshWait tries `ssh -F cfg host true` until it succeeds or the time is up.
func sshWait(ctx context.Context, cfg, host string, timeout time.Duration) error {
	deadline := time.Now().Add(timeout)
	var last error
	for time.Now().Before(deadline) {
		cmd := exec.CommandContext(ctx, "ssh", "-F", cfg, "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=5", host, "true")
		out, err := cmd.CombinedOutput()
		if err == nil {
			return nil
		}
		last = fmt.Errorf("%v: %s", err, strings.TrimSpace(string(out)))
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(5 * time.Second):
		}
	}
	return last
}
