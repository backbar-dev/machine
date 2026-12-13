package main

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"time"
)

// provider is everything drillbox asks of a cloud: SSH keys and servers,
// each carrying labels, listed by label. Everything after up (the build,
// the checks, the suites) needs only the box's address and SSH, so a second
// cloud is one more adapter of this interface (docs/maintainers/drill-boxes.md,
// "Adding a provider"). Hetzner Cloud (hetzner.go) is the only one so far.
//
// Each adapter keeps to three rules, which the tests check for Hetzner:
// a list returns only what carries every label in the selector, a delete of
// something already gone succeeds, and Validate refuses any server type
// outside the adapter's allow-list of small types.
type provider interface {
	Name() string
	DefaultType() string
	DefaultLocation() string
	// Validate refuses a type or location outside the allow-lists, or one
	// the cloud does not offer now, before anything is created.
	Validate(ctx context.Context, serverType, location string) error
	CreateKey(ctx context.Context, name, publicKey string, labels map[string]string) (cloudKey, error)
	DeleteKey(ctx context.Context, id string) error
	ListKeys(ctx context.Context, selector map[string]string) ([]cloudKey, error)
	CreateServer(ctx context.Context, spec serverSpec) (cloudServer, error)
	GetServer(ctx context.Context, id string) (cloudServer, error)
	DeleteServer(ctx context.Context, id string) error
	ListServers(ctx context.Context, selector map[string]string) ([]cloudServer, error)
}

type cloudServer struct {
	ID       string
	Name     string
	Status   string // "running" once it has booted
	Type     string
	Location string
	IPv4     string
	IPv6     string
	Labels   map[string]string
	Created  time.Time
}

type cloudKey struct {
	ID      string
	Name    string
	Labels  map[string]string
	Created time.Time
}

// serverSpec is a new drill server: Ubuntu 24.04, the run's key for root,
// the drill labels and a cloud-init user-data document.
type serverSpec struct {
	Name, Type, Location, KeyID, UserData string
	Labels                                map[string]string
}

// newProvider returns the adapter for a provider's name.
func newProvider(name, endpoint, token string) (provider, error) {
	switch name {
	case "", "hetzner":
		return newHetzner(endpoint, token)
	case "binarylane":
		return nil, fmt.Errorf("drill boxes run at Hetzner only; BinaryLane is for production servers (drillbox server)")
	default:
		return nil, fmt.Errorf("unknown provider %q (only hetzner is built; docs/maintainers/drill-boxes.md says how to add one)", name)
	}
}

func allowList(m map[string]bool) string {
	var ks []string
	for k := range m {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return strings.Join(ks, ", ")
}

// expiryUserData is the cloud-init document every drill box boots with: it
// powers the box off at its expiry, as defence in depth behind reap. A
// systemd timer survives the build's reboots, which a plain `shutdown -P`
// would not; the shutdown is scheduled too, for the first boot. A stopped
// server is still billed until it is deleted, so this stops the box doing
// anything, not the cost.
func expiryUserData(expires time.Time, ttl time.Duration) string {
	at := expires.UTC().Format("2006-01-02 15:04:05")
	minutes := int(ttl.Minutes())
	return fmt.Sprintf(`#cloud-config
# A Backbar drill box (drillbox): powered off at its expiry, %s UTC.
write_files:
  - path: /etc/systemd/system/backbar-drill-expiry.service
    permissions: "0644"
    content: |
      [Unit]
      Description=Power off this Backbar drill box: it has expired

      [Service]
      Type=oneshot
      ExecStart=/usr/bin/systemctl poweroff
  - path: /etc/systemd/system/backbar-drill-expiry.timer
    permissions: "0644"
    content: |
      [Unit]
      Description=Power off this Backbar drill box at %s UTC

      [Timer]
      OnCalendar=%s UTC
      Persistent=true

      [Install]
      WantedBy=timers.target
runcmd:
  - [systemctl, daemon-reload]
  - [systemctl, enable, --now, backbar-drill-expiry.timer]
  - [shutdown, -P, "+%d", "Backbar drill box expired"]
`, at, at, at, minutes)
}
