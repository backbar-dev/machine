package main

// The server commands: production servers for commissioning
// (docs/maintainers/commissioning.md), on the same provider interface as the
// drill boxes. They differ from the drill commands in four ways: a server
// carries backbar-server=1 and backbar-alias=<alias> rather than the drill
// labels, it has no expiry and no reaper ever sees it, no command deletes
// it, and its cloud firewall is set (EnsureFirewall).
//
//	server create   --alias A --ssh-key FILE.pub [--region syd] [--size std-min] [--ssh-port 22] [--adopt] [--dry-run] [--json]
//	server show     --alias A [--json]
//	server list     [--json]
//	server firewall --alias A [--ssh-port 22] [--dry-run]
//	server check-token
//
// The token comes from BINARYLANE_TOKEN only (scripts/cloud-server reads it
// from secrets/recovery.sops). It is never an argument and is never printed.

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	labelServer = "backbar-server"
	labelAlias  = "backbar-alias"
)

var aliasPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,62}$`)

// firewaller is the production addition to the provider interface.
type firewaller interface {
	provider
	EnsureFirewall(ctx context.Context, id string, sshPort int, dryRun bool) (changed bool, err error)
}

// productionProvider returns the adapter for production servers.
func productionProvider(name, endpoint, token string, poll time.Duration) (*binarylane, error) {
	switch name {
	case "", "binarylane":
		return newBinaryLane(endpoint, token, poll)
	case "hetzner":
		return nil, fmt.Errorf("Hetzner is used for drill boxes only; production servers run at BinaryLane")
	default:
		return nil, fmt.Errorf("unknown provider %q for a production server (only binarylane is built)", name)
	}
}

type serverJSON struct {
	Provider string `json:"provider"`
	ID       string `json:"id"`
	Alias    string `json:"alias"`
	Name     string `json:"name"`
	Region   string `json:"region"`
	Size     string `json:"size"`
	IPv4     string `json:"ipv4"`
	IPv6     string `json:"ipv6"`
	Status   string `json:"status"`
	Adopted  bool   `json:"adopted,omitempty"`
}

func toJSON(p provider, alias string, s cloudServer) serverJSON {
	status := s.Status
	if status == "running" {
		status = "active"
	}
	return serverJSON{Provider: p.Name(), ID: s.ID, Alias: alias, Name: s.Name, Region: s.Location,
		Size: s.Type, IPv4: s.IPv4, IPv6: s.IPv6, Status: status, Adopted: s.Labels[labelAlias] != alias}
}

type serverCmd struct {
	p      *binarylane
	out    io.Writer
	errOut io.Writer
	poll   time.Duration
	wait   time.Duration
}

func (c *serverCmd) logf(format string, a ...any) {
	fmt.Fprintf(c.errOut, "cloud-server: "+format+"\n", a...)
}

func (c *serverCmd) print(asJSON bool, v serverJSON) error {
	if asJSON {
		b, err := json.MarshalIndent(v, "", "  ")
		if err != nil {
			return err
		}
		fmt.Fprintln(c.out, string(b))
		return nil
	}
	fmt.Fprintf(c.out, "%s: server %s (%s) in %s, %s, %s, IPv4 %s, IPv6 %s\n",
		v.Alias, v.ID, v.Name, v.Region, v.Size, v.Status, orNone(v.IPv4), orNone(v.IPv6))
	return nil
}

func orNone(s string) string {
	if s == "" {
		return "none"
	}
	return s
}

// find returns the server labelled for alias, or nil. Two labelled servers
// for one alias is an error that a person must resolve.
func (c *serverCmd) find(ctx context.Context, alias string) (*cloudServer, error) {
	ss, err := c.p.ListServers(ctx, map[string]string{labelServer: "1", labelAlias: alias})
	if err != nil {
		return nil, err
	}
	switch len(ss) {
	case 0:
		return nil, nil
	case 1:
		return &ss[0], nil
	default:
		var ids []string
		for _, s := range ss {
			ids = append(ids, s.ID)
		}
		return nil, fmt.Errorf("%d servers carry the alias %s (%s); keep one and cancel the others in mPanel", len(ss), alias, strings.Join(ids, ", "))
	}
}

// resolve returns the server for alias: the labelled one, or with adopt an
// unlabelled server whose hostname is the alias.
func (c *serverCmd) resolve(ctx context.Context, alias string, adopt bool) (*cloudServer, error) {
	s, err := c.find(ctx, alias)
	if err != nil || s != nil {
		return s, err
	}
	other, err := c.p.serverByHostname(ctx, alias)
	if err != nil || other == nil {
		return nil, err
	}
	if !adopt {
		return nil, fmt.Errorf("a server named %s (id %s) exists but Backbar did not create it; "+
			"re-run with --adopt to use it as %s, or choose another alias", alias, other.ID, alias)
	}
	return other, nil
}

func (c *serverCmd) waitActive(ctx context.Context, id string) (cloudServer, error) {
	deadline := time.Now().Add(c.wait)
	for {
		s, err := c.p.GetServer(ctx, id)
		if err == nil && s.Status == "running" && s.IPv4 != "" {
			return s, nil
		}
		if time.Now().After(deadline) {
			return s, fmt.Errorf("server %s was not active with an IPv4 address after %s; check it in mPanel and re-run, which carries on with it", id, c.wait)
		}
		select {
		case <-ctx.Done():
			return s, ctx.Err()
		case <-time.After(c.poll):
		}
	}
}

type createOptions struct {
	alias, keyFile, region, size string
	sshPort                      int
	adopt, dryRun, asJSON        bool
}

func (c *serverCmd) create(ctx context.Context, o createOptions) error {
	if err := c.p.Validate(ctx, o.size, o.region); err != nil {
		return usageError{err.Error()}
	}
	pub, err := readPublicKey(o.keyFile)
	if err != nil {
		return err
	}
	s, err := c.resolve(ctx, o.alias, o.adopt)
	if err != nil {
		return err
	}
	if s != nil {
		if s.Labels[labelAlias] == o.alias {
			c.logf("server %s already exists for %s; nothing created", s.ID, o.alias)
		} else {
			if s.Location != o.region {
				return fmt.Errorf("server %s (%s) is in %s, not %s; adopt it with --region %s, or choose another alias",
					s.ID, s.Name, orNone(s.Location), o.region, orNone(s.Location))
			}
			c.logf("adopting server %s (%s) as %s; it keeps its own settings and gets Backbar's firewall", s.ID, s.Name, o.alias)
		}
	} else {
		if o.dryRun {
			c.logf("would create a %s server in %s named %s, with IPv6, the key in %s and the firewall", o.size, o.region, o.alias, o.keyFile)
			return nil
		}
		key, err := c.p.CreateKey(ctx, "backbar-"+o.alias, pub, nil)
		if err != nil {
			return err
		}
		created, err := c.p.CreateServer(ctx, serverSpec{Name: o.alias, Type: o.size, Location: o.region, KeyID: key.ID,
			Labels: map[string]string{labelServer: "1", labelAlias: o.alias}})
		if err != nil {
			return err
		}
		c.logf("created server %s; waiting for it to start", created.ID)
		s = &created
	}
	if o.dryRun {
		changed, err := c.p.EnsureFirewall(ctx, s.ID, o.sshPort, true)
		if err == nil && changed {
			c.logf("would set the cloud firewall on server %s", s.ID)
		}
		return c.print(o.asJSON, toJSON(c.p, o.alias, *s))
	}
	ready, err := c.waitActive(ctx, s.ID)
	if err != nil {
		return err
	}
	changed, err := c.p.EnsureFirewall(ctx, ready.ID, o.sshPort, false)
	if err != nil {
		return fmt.Errorf("server %s is running but its firewall was not set: %w; re-run the same command", ready.ID, err)
	}
	if changed {
		c.logf("set the cloud firewall on server %s (IPv4; the server's own firewall covers IPv6)", ready.ID)
	}
	return c.print(o.asJSON, toJSON(c.p, o.alias, ready))
}

func readPublicKey(path string) (string, error) {
	if path == "" {
		return "", usageError{"--ssh-key is required (the admin key's .pub file)"}
	}
	if !strings.HasSuffix(path, ".pub") {
		return "", usageError{"--ssh-key must name a public key file (.pub), never a private key"}
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("cannot read %s", path)
	}
	pub := strings.TrimSpace(string(b))
	f := strings.Fields(pub)
	keyType := len(f) >= 2 && (strings.HasPrefix(f[0], "ssh-") || strings.HasPrefix(f[0], "ecdsa-") ||
		strings.HasPrefix(f[0], "sk-ssh-") || strings.HasPrefix(f[0], "sk-ecdsa-"))
	if !keyType || strings.Contains(pub, "PRIVATE KEY") {
		return "", fmt.Errorf("%s is not an OpenSSH public key", path)
	}
	return pub, nil
}

func runServer(ctx context.Context, args []string, out, errOut io.Writer) error {
	if len(args) == 0 {
		return usageError{"server needs a command: create, show, list, firewall or check-token"}
	}
	sub, args := args[0], args[1:]
	fs := flag.NewFlagSet("server "+sub, flag.ContinueOnError)
	fs.SetOutput(errOut)
	var (
		alias, keyFile, region, size *string
		sshPort                      *int
		adopt, dryRun, asJSON        *bool
	)
	switch sub {
	case "create":
		alias = fs.String("alias", "", "the server's alias, as in the inventory (a-z, 0-9 and -)")
		keyFile = fs.String("ssh-key", "", "the admin SSH public key (.pub)")
		region = fs.String("region", "syd", "the region: syd, mel, bne, per or adl")
		size = fs.String("size", "std-min", "the size: std-min (1 GB), std-1vcpu (2 GB) or std-2vcpu (4 GB)")
		sshPort = fs.Int("ssh-port", 22, "the SSH port the firewall allows")
		adopt = fs.Bool("adopt", false, "use an existing server of this name that Backbar did not create")
		dryRun = fs.Bool("dry-run", false, "say what would change, and change nothing")
		asJSON = fs.Bool("json", false, "print JSON")
	case "show":
		alias = fs.String("alias", "", "the server's alias")
		adopt = fs.Bool("adopt", false, "also accept an unlabelled server of this name")
		asJSON = fs.Bool("json", false, "print JSON")
	case "list":
		asJSON = fs.Bool("json", false, "print JSON")
	case "firewall":
		alias = fs.String("alias", "", "the server's alias")
		sshPort = fs.Int("ssh-port", 22, "the SSH port the firewall allows")
		adopt = fs.Bool("adopt", false, "also accept an unlabelled server of this name")
		dryRun = fs.Bool("dry-run", false, "say what would change, and change nothing")
	case "check-token":
	default:
		return usageError{"unknown server command " + sub}
	}
	if err := fs.Parse(args); err != nil {
		return usageError{err.Error()}
	}
	if fs.NArg() > 0 {
		return usageError{"unexpected argument (the token is never an argument; it is read from BINARYLANE_TOKEN)"}
	}
	if alias != nil && !aliasPattern.MatchString(*alias) {
		return usageError{"--alias is required: 1 to 63 of a-z, 0-9 and -, starting with a letter or digit"}
	}
	if sshPort != nil && (*sshPort < 1 || *sshPort > 65535) {
		return usageError{"--ssh-port must be between 1 and 65535"}
	}
	poll := 3 * time.Second
	if ms, err := strconv.Atoi(os.Getenv("BACKBAR_SERVER_POLL_MS")); err == nil && ms > 0 {
		poll = time.Duration(ms) * time.Millisecond
	}
	p, err := productionProvider(os.Getenv("BACKBAR_SERVER_PROVIDER"), os.Getenv("BACKBAR_SERVER_API_ENDPOINT"),
		os.Getenv("BINARYLANE_TOKEN"), poll)
	if err != nil {
		return err
	}
	var _ firewaller = p
	c := &serverCmd{p: p, out: out, errOut: errOut, poll: poll, wait: 10 * time.Minute}
	if poll < time.Second {
		c.wait = 200 * poll
	}

	switch sub {
	case "check-token":
		if err := p.checkToken(ctx); err != nil {
			return fmt.Errorf("BinaryLane did not accept the token (%v)", err)
		}
		fmt.Fprintln(out, "BinaryLane accepted the token.")
		return nil
	case "create":
		return c.create(ctx, createOptions{alias: *alias, keyFile: *keyFile, region: *region, size: *size,
			sshPort: *sshPort, adopt: *adopt, dryRun: *dryRun, asJSON: *asJSON})
	case "show":
		s, err := c.resolve(ctx, *alias, *adopt)
		if err != nil {
			return err
		}
		if s == nil {
			return fmt.Errorf("no server exists for %s", *alias)
		}
		return c.print(*asJSON, toJSON(p, *alias, *s))
	case "firewall":
		s, err := c.resolve(ctx, *alias, *adopt)
		if err != nil {
			return err
		}
		if s == nil {
			return fmt.Errorf("no server exists for %s", *alias)
		}
		changed, err := p.EnsureFirewall(ctx, s.ID, *sshPort, *dryRun)
		if err != nil {
			return err
		}
		switch {
		case changed && *dryRun:
			fmt.Fprintf(out, "The cloud firewall on server %s would be set.\n", s.ID)
		case changed:
			fmt.Fprintf(out, "The cloud firewall on server %s has been set.\n", s.ID)
		default:
			fmt.Fprintf(out, "The cloud firewall on server %s already holds Backbar's rules.\n", s.ID)
		}
		return nil
	default: // list
		ss, err := p.ListServers(ctx, map[string]string{labelServer: "1"})
		if err != nil {
			return err
		}
		var rows []serverJSON
		for _, s := range ss {
			rows = append(rows, toJSON(p, s.Labels[labelAlias], s))
		}
		if *asJSON {
			if rows == nil {
				rows = []serverJSON{}
			}
			b, err := json.MarshalIndent(rows, "", "  ")
			if err != nil {
				return err
			}
			fmt.Fprintln(out, string(b))
			return nil
		}
		if len(rows) == 0 {
			fmt.Fprintln(out, "No Backbar servers exist in this BinaryLane account.")
		}
		for _, r := range rows {
			if err := c.print(false, r); err != nil {
				return err
			}
		}
		return nil
	}
}
