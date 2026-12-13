// drillbox makes and destroys disposable drill servers for developing
// Backbar itself: the platform's own rebuild drills, the containment suite
// and the security lab (docs/maintainers/drill-boxes.md). Each drill gets
// a fresh Ubuntu 24.04 server and an SSH key made for that run only; down
// deletes both, and reap deletes every drill server past its expiry. The
// cloud is behind a small interface (provider.go); drills run at Hetzner
// Cloud.
//
// The same tool also creates production servers for commissioning, through
// its server commands (server.go) and the BinaryLane adapter
// (binarylane.go), which scripts/server/cloud-server runs. Those commands
// share none of the drill commands' token, labels or state, and never
// delete a server (docs/maintainers/commissioning.md).
//
//	drillbox up --name RUN [--type cpx12] [--location hel1] [--ttl 3h] [--max-servers 3] [--no-wait]
//	drillbox down --name RUN
//	drillbox reap [--dry-run]
//	drillbox list [--json]
//	drillbox spend [--json]
//	drillbox store-token [--sops AGE_RECIPIENT] [--file PATH]
//
// The token comes from HCLOUD_TOKEN, from ~/.config/backbar/hcloud-token
// (mode 0600; DRILLBOX_TOKEN_FILE names another), or from a SOPS file
// (~/.config/backbar/hcloud-token.sops.json; DRILLBOX_TOKEN_SOPS names
// another). It is never an argument and is never printed.
//
// drillbox touches only servers and SSH keys labelled backbar-drill=1. The
// hard limits: at most 3 drill servers at once (--max-servers lowers it, or
// raises it to 5 at most), a TTL of 12 hours at most (14 days with --soak,
// for drill-rebuild's soak stage only), and the provider's
// allow-list of small server types (at Hetzner: cpx12, cpx22, cx23, cax11
// and cpx11, each only where Hetzner offers it at the time). Every box also
// powers itself off at its expiry (cloud-init), behind reap.
//
// A spend ledger (ledger.jsonl in the state directory) records each box's
// start and end. Billing is per started hour at the price of the type plus its
// IPv4 address, and up refuses a box that would take the month's spend (UTC),
// counting running boxes to their expiry, past the budget in
// scripts/drillbox/budget.conf (10 US dollars). drillbox spend shows it.
//
// Each run keeps its key, ssh_config, known_hosts and box.json under
// ~/.local/state/backbar/drillbox/RUN (DRILLBOX_STATE_DIR names another
// parent). up prints box.json, which the drill scripts read.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"time"
)

func usage(w io.Writer) {
	fmt.Fprint(w, `usage:
  drillbox up --name RUN [--type cpx12] [--location hel1] [--ttl 3h] [--soak] [--max-servers 3] [--no-wait]
  drillbox down --name RUN
  drillbox reap [--dry-run]
  drillbox list [--json]
  drillbox spend [--json]
  drillbox store-token [--sops AGE_RECIPIENT] [--file PATH]
See docs/maintainers/drill-boxes.md.
`)
}

func stateDir() (string, error) {
	if d := os.Getenv("DRILLBOX_STATE_DIR"); d != "" {
		return d, nil
	}
	if d := os.Getenv("XDG_STATE_HOME"); d != "" {
		return filepath.Join(d, "backbar", "drillbox"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".local", "state", "backbar", "drillbox"), nil
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	if err := run(ctx, os.Args[1:], os.Stdout, os.Stderr); err != nil {
		fmt.Fprintf(os.Stderr, "drillbox: %v\n", err)
		var ue usageError
		if errors.As(err, &ue) {
			os.Exit(2)
		}
		os.Exit(1)
	}
}

type usageError struct{ msg string }

func (e usageError) Error() string { return e.msg }

func run(ctx context.Context, args []string, out, errOut io.Writer) error {
	if len(args) == 0 {
		usage(errOut)
		return usageError{"no command"}
	}
	cmd, args := args[0], args[1:]
	if cmd == "server" {
		// Production servers for commissioning (server.go): their own token,
		// provider and labels, and none of the drill commands' state.
		return runServer(ctx, args, out, errOut)
	}
	fs := flag.NewFlagSet("drillbox "+cmd, flag.ContinueOnError)
	fs.SetOutput(errOut)
	endpoint := os.Getenv("DRILLBOX_API_ENDPOINT")
	logf := func(format string, a ...any) { fmt.Fprintf(errOut, "drillbox: "+format+"\n", a...) }

	if cmd == "store-token" {
		recipient := fs.String("sops", "", "encrypt the token with sops to this age recipient")
		path := fs.String("file", "", "where to save the token (default ~/.config/backbar/hcloud-token)")
		if err := fs.Parse(args); err != nil {
			return usageError{err.Error()}
		}
		return storeToken(ctx, endpoint, storeOptions{sopsRecipient: *recipient, path: *path}, readSecret, logf)
	}

	var (
		name, serverType, location, ttl *string
		maxServers                      *int
		noWait, dryRun, asJSON, soak    *bool
	)
	switch cmd {
	case "up":
		name = fs.String("name", "", "the run's name (1-30 of a-z, 0-9 and -)")
		serverType = fs.String("type", "", "the server type (default: the provider's, cpx12 at Hetzner)")
		location = fs.String("location", "", "the location (default: the provider's, hel1 at Hetzner)")
		ttl = fs.String("ttl", defaultTTL.String(), "how long the server may live before reap deletes it (at most 12h)")
		maxServers = fs.Int("max-servers", defaultMax, "refuse when this many drill servers exist (at most 5)")
		noWait = fs.Bool("no-wait", false, "do not wait for SSH")
		soak = fs.Bool("soak", false, "a soak box: allow a TTL of up to 14 days (7d, 336h)")
	case "down":
		name = fs.String("name", "", "the run's name")
	case "reap":
		dryRun = fs.Bool("dry-run", false, "say what would be deleted, and delete nothing")
	case "list", "spend":
		asJSON = fs.Bool("json", false, "print JSON")
	case "-h", "--help", "help":
		usage(out)
		return nil
	default:
		usage(errOut)
		return usageError{"unknown command " + cmd}
	}
	if err := fs.Parse(args); err != nil {
		return usageError{err.Error()}
	}
	if fs.NArg() > 0 {
		return usageError{"unexpected argument " + fs.Arg(0) + " (the token is never an argument)"}
	}
	if name != nil && *name == "" {
		return usageError{"--name is required"}
	}

	token, err := loadToken()
	if err != nil {
		return err
	}
	api, err := newProvider(os.Getenv("DRILLBOX_PROVIDER"), endpoint, token)
	if err != nil {
		return err
	}
	sd, err := stateDir()
	if err != nil {
		return err
	}
	budget, err := readBudget()
	if err != nil {
		return err
	}
	a := &app{budgetUSD: budget, api: api, stateDir: sd, now: time.Now, out: out, errOut: errOut, keygen: sshKeygen,
		waitSSH: sshWait, poll: 3 * time.Second, maxWait: 6 * time.Minute}

	switch cmd {
	case "up":
		limit := maxTTL
		if *soak {
			limit = maxSoakTTL
		}
		d, err := parseTTL(*ttl, limit)
		if err != nil {
			return usageError{err.Error()}
		}
		typ, loc := strings.TrimSpace(*serverType), strings.TrimSpace(*location)
		if typ == "" {
			typ = api.DefaultType()
		}
		if loc == "" {
			loc = api.DefaultLocation()
		}
		return a.up(ctx, upOptions{name: *name, serverType: typ, location: loc,
			ttl: d, maxServers: *maxServers, wait: !*noWait, soak: *soak})
	case "down":
		return a.down(ctx, *name)
	case "reap":
		return a.reap(ctx, *dryRun)
	case "spend":
		return a.spend(ctx, *asJSON)
	default:
		return a.list(ctx, *asJSON)
	}
}
