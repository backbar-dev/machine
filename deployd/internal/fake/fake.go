// Package fake is an in-memory host for the engine's tests: releases, a
// compose project, containers, Caddy's upstreams and the probes. Every
// change is written to a JSON file at once, so a test process killed at any
// point leaves the host exactly as far as it got, as a real one would.
package fake

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

// Release is one prepared release.
type Release struct {
	Commit   string            `json:"commit"`
	Scaffold string            `json:"scaffold"`
	Files    map[string]string `json:"files"`
	// Links maps a symbolic link to its target.
	Links map[string]string `json:"links,omitempty"`
	// Services maps a service to its image and labels.
	Services map[string]Svc `json:"services"`
	// Hooks names the apps with an executable deploy hook.
	Hooks []string `json:"hooks,omitempty"`
	// BaseCaddy is the Caddy service as Machine ships it with this release.
	BaseCaddy *Svc `json:"base_caddy,omitempty"`
	BaseInit  *Svc `json:"base_init,omitempty"` // the same for caddy-init
	// VolumeOpts gives a named volume an option of its driver.
	VolumeOpts map[string]string `json:"volume_opts,omitempty"`
}

// Svc is a service in a release.
type Svc struct {
	Image  string            `json:"image"`
	Labels map[string]string `json:"labels,omitempty"`
	Env    map[string]string `json:"env,omitempty"`
	// Mounts are bind sources, repo-relative or a folder of the server. The
	// first kind is read-only unless it ends in /data.
	Mounts []string `json:"mounts,omitempty"`
	Ports  []string `json:"ports,omitempty"`
	// Volumes maps a path in the container to a named volume.
	Volumes  map[string]string `json:"volumes,omitempty"`
	User     string            `json:"user,omitempty"`
	Networks []string          `json:"networks,omitempty"`
	// Awaits names the one-shot services that must end well before this one
	// starts. Command stands for a changed definition.
	Awaits  []string `json:"awaits,omitempty"`
	Command []string `json:"command,omitempty"`
	// Entrypoint is the service's own, and Alone gives it no network at all.
	Entrypoint []string `json:"entrypoint,omitempty"`
	Alone      bool     `json:"alone,omitempty"`
	// More are further Compose settings of the service, as Compose prints them.
	More map[string]any `json:"more,omitempty"`
}

// Ctr is a container.
type Ctr struct {
	Name        string `json:"name"`
	Service     string `json:"service"`
	Image       string `json:"image"`
	Running     bool   `json:"running"`
	Ready       bool   `json:"ready"`
	CandidateOf string `json:"candidate_of,omitempty"`
	DeployID    string `json:"deploy_id,omitempty"`
	IP          string `json:"ip,omitempty"`
	Restart     string `json:"restart,omitempty"`
	StartedSec  int64  `json:"started_sec,omitempty"`
	Private     bool   `json:"private,omitempty"`
	ExitCode    int    `json:"exit_code,omitempty"`
	NeverRan    bool   `json:"never_ran,omitempty"`
	// Binds maps a path in the container to the folder of the host that it can
	// write to there.
	Binds    map[string]string `json:"binds,omitempty"`
	HealthOn bool              `json:"health_on,omitempty"` // it runs its own health check
	// Volumes are the named volumes it mounts.
	Volumes map[string]string `json:"volumes,omitempty"`
	// From is the release directory its mounts were opened in.
	From string `json:"from,omitempty"`
}

// State is the whole host.
type State struct {
	Link          string              `json:"link"`
	Releases      map[string]*Release `json:"releases"`
	Tip           string              `json:"tip"`
	History       []string            `json:"history"`
	Hold          string              `json:"hold"`
	HoldMigration bool                `json:"hold_migration,omitempty"`
	LastDeployed  string              `json:"last_deployed"`
	MountsUnread  bool                `json:"mounts_unread"`
	Containers    map[string]*Ctr     `json:"containers"`
	Dials         []string            `json:"dials"`
	ImageRelease  map[string]string   `json:"image_release"` // image -> X-Release
	// Answer is the status a service gives for a path (name+path), when set.
	Answer   map[string]int    `json:"answer,omitempty"`
	ImageIDs map[string]string `json:"image_ids"`
	// KitImages are the images that carry the kit's declaration label.
	KitImages     map[string]bool     `json:"kit_images,omitempty"`
	Pulled        map[string]bool     `json:"pulled"`
	Hosts         map[string]string   `json:"hosts"` // host -> service
	Gated         map[string]bool     `json:"gated"`
	Ancestors     map[string][]string `json:"ancestors"`
	Notifications []string            `json:"notifications"`
	// Bodies are the notifications' bodies, in the same order.
	Bodies        []string        `json:"bodies,omitempty"`
	Violations    []string        `json:"violations"`
	Log           []string        `json:"log"`
	Fail          map[string]bool `json:"fail"`
	MemAvailable  int64           `json:"mem_available"`
	DiskFree      uint64          `json:"disk_free"`
	Inodes        uint64          `json:"inodes"`
	HooksRun      int             `json:"hooks_run"`
	ClockSec      int64           `json:"clock"`
	Slept         int64           `json:"slept"`
	CandidateRuns int             `json:"candidate_runs"`
	NextIP        int             `json:"next_ip"`
	HooksSkipped  []string        `json:"hooks_skipped,omitempty"`
	LogSaves      int             `json:"log_saves"`
	// DeclHolds are the holds the declaration check reports; PrecheckHeld the
	// services the pre-deploy check holds back.
	DeclHolds []engine.Hold `json:"decl_holds,omitempty"`
	// DeclHoldsPrev are the holds the check reports against the release a
	// rollback restores (A).
	DeclHoldsPrev []engine.Hold `json:"decl_holds_prev,omitempty"`
	PrecheckHeld  []string      `json:"precheck_held,omitempty"`
	PrecheckArgs  []string      `json:"precheck_args,omitempty"`
	// DemoClosed: vps-demo-reset's record says that the demonstration is
	// closed. Its --hold, which the pre-deploy check asks, then stops what runs.
	DemoClosed bool `json:"demo_closed,omitempty"`
	// ChangedNets maps a release directory to the networks whose live
	// definition differs from it.
	ChangedNets map[string][]string `json:"changed_nets,omitempty"`
	DataState
}

// Host is the fake, backed by a file.
type Host struct {
	Path string
	S    *State
}

// New creates a host with one live release (old) and the branch tip at new.
func New(path string) *Host {
	h := &Host{Path: path, S: &State{
		DataState: DataState{VolumeRoot: filepath.Join(filepath.Dir(path), "docker", "volumes"), Closed: map[string]bool{}},
		Releases:  map[string]*Release{}, Containers: map[string]*Ctr{}, ImageRelease: map[string]string{},
		ImageIDs: map[string]string{}, Pulled: map[string]bool{}, Hosts: map[string]string{}, Gated: map[string]bool{},
		Ancestors: map[string][]string{}, Fail: map[string]bool{},
		MemAvailable: 1 << 30, DiskFree: 10 << 30, Inodes: 1 << 20, ClockSec: 1_800_000_000,
	}}
	return h
}

// Load reads a host from its file.
func Load(path string) (*Host, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var s State
	if err := json.Unmarshal(b, &s); err != nil {
		return nil, err
	}
	return &Host{Path: path, S: &s}, nil
}

// Save writes the host atomically.
func (h *Host) Save() {
	b, err := json.MarshalIndent(h.S, "", " ")
	if err != nil {
		panic(err)
	}
	tmp := h.Path + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		panic(err)
	}
	if err := os.Rename(tmp, h.Path); err != nil {
		panic(err)
	}
}

func (h *Host) logf(format string, a ...any) {
	h.S.Log = append(h.S.Log, fmt.Sprintf(format, a...))
}

func (h *Host) violate(format string, a ...any) {
	h.S.Violations = append(h.S.Violations, fmt.Sprintf(format, a...))
}

// World returns the engine's view of this host.
func (h *Host) World() engine.World {
	return engine.World{Releases: (*rel)(h), Stack: (*stack)(h), Router: (*router)(h), Prober: (*prober)(h), Host: (*host)(h), Gates: (*gates)(h), Data: (*data)(h), Backups: (*backups)(h)}
}

// Dir is the release directory of a commit.
func Dir(commit string) string { return "/opt/deploy-releases/" + commit }

// AddRelease registers a release that Prepare may return.
func (h *Host) AddRelease(r *Release) string {
	d := Dir(r.Commit)
	h.S.Releases[d] = r
	for _, s := range r.Services {
		if _, ok := h.S.ImageIDs[s.Image]; !ok {
			sum := sha256.Sum256([]byte(s.Image))
			h.S.ImageIDs[s.Image] = fmt.Sprintf("sha256:%x", sum[:8])
		}
	}
	return d
}

// ---- releases --------------------------------------------------------------

type rel Host

func (r *rel) h() *Host { return (*Host)(r) }

func (r *rel) Current() (string, error) {
	if r.S.Link == "" {
		return "none", nil
	}
	return r.S.Releases[r.S.Link].Commit, nil
}
func (r *rel) LiveDir() (string, error) { return r.S.Link, nil }

// lockTimeout is vps-release's exit 75: another release run held its lock.
type lockTimeout struct{}

func (lockTimeout) Error() string {
	return "vps-release: another release run holds the lock: exit status 75"
}
func (lockTimeout) ExitCode() int { return 75 }

// noContact is vps-release's exit 69: a repository could not be read.
type noContact struct{}

func (noContact) Error() string {
	return "vps-release: the server repository could not be read in two tries: exit status 69"
}
func (noContact) ExitCode() int { return 69 }

// held is vps-release's exit 3: the change waits for an administrator's signature.
type held struct{}

func (held) Error() string { return "vps-release: the change waits for approval: exit status 3" }
func (held) ExitCode() int { return 3 }

func (r *rel) Prepare() (string, error) {
	if r.S.Fail["release-held"] {
		return "", fmt.Errorf("vps-release prepare: %w", held{})
	}
	if r.S.Fail["release-lock"] {
		return "", fmt.Errorf("vps-release prepare: %w", lockTimeout{})
	}
	if r.S.Fail["release-offline"] {
		return "", fmt.Errorf("vps-release prepare: %w", noContact{})
	}
	if r.S.Fail["prepare"] {
		return "", fmt.Errorf("signature check failed")
	}
	return Dir(r.S.Tip), nil
}
func (r *rel) Previous() (string, error) {
	for i := len(r.S.History) - 1; i >= 0; i-- {
		if r.S.History[i] != r.S.Link {
			return r.S.History[i], nil
		}
	}
	return "", nil
}
func (r *rel) Recheck(dir string) error {
	if r.S.Fail["recheck"] {
		return fmt.Errorf("no longer signed")
	}
	return nil
}
func (r *rel) Switch(dir string) error {
	if r.S.Fail["switch"] {
		return fmt.Errorf("switch failed")
	}
	r.S.Link = dir
	r.S.History = append(r.S.History, dir)
	r.h().logf("switch %s", dir)
	r.h().Save()
	return nil
}
func (r *rel) BackupSet(dir string, held []string) error {
	if r.S.Fail["backup-set"] {
		return fmt.Errorf("the backup set could not be installed")
	}
	r.h().logf("backup-set %s %s", dir, strings.Join(held, " "))
	return nil
}
func (r *rel) Hold(c string) error {
	if r.S.Fail["hold"] {
		return fmt.Errorf("the hold could not be written")
	}
	r.S.Hold, r.S.HoldMigration = c, false
	r.h().Save()
	return nil
}
func (r *rel) HoldMigration(c string) error {
	err := r.Hold(c)
	r.S.HoldMigration = err == nil
	r.h().Save()
	return err
}
func (r *rel) Held() (string, error)  { return r.S.Hold, nil }
func (r *rel) HeldForMigration() bool { return r.S.HoldMigration }
func (r *rel) Unhold() error          { r.S.Hold, r.S.HoldMigration = "", false; r.h().Save(); return nil }
func (r *rel) Prune() error           { return nil }
func (r *rel) Field(dir, key string) string {
	x := r.S.Releases[dir]
	if x == nil {
		return ""
	}
	switch key {
	case "commit":
		return x.Commit
	case "scaffold":
		return x.Scaffold
	}
	return ""
}
func (r *rel) Fingerprint(dir string) (string, error) {
	x := r.S.Releases[dir]
	if x == nil {
		return "", fmt.Errorf("no release %s", dir)
	}
	b, _ := json.Marshal(x)
	return fmt.Sprintf("%x", sha256.Sum256(b)), nil
}
func (r *rel) DemoClosed() bool { return r.S.DemoClosed }

func (r *rel) ReadFile(dir, name string) ([]byte, error) {
	if dir == "/opt/deploy" {
		dir = r.S.Link
	}
	x := r.S.Releases[dir]
	if x == nil {
		return nil, os.ErrNotExist
	}
	if name == ".manifest" && !r.S.Fail["manifest:"+x.Commit] {
		var out []string
		for p, v := range x.Files {
			out = append(out, fmt.Sprintf("F\t644\t%x\t./%s\n", sha256.Sum256([]byte(v)), p))
		}
		for p, to := range x.Links {
			out = append(out, "L\t-\t"+to+"\t./"+p+"\n")
		}
		sort.Strings(out)
		return []byte(strings.Join(out, "")), nil
	}
	v, ok := x.Files[name]
	if !ok {
		return nil, os.ErrNotExist
	}
	return []byte(v), nil
}
func (r *rel) IsAncestor(a, b string) bool {
	for _, x := range r.S.Ancestors[b] {
		if x == a {
			return true
		}
	}
	return false
}
func (r *rel) ChangedPaths(a, b string) ([]string, error) {
	if r.S.Fail["diff"] {
		return nil, fmt.Errorf("git diff failed")
	}
	ra, rb := r.S.Releases[Dir(a)], r.S.Releases[Dir(b)]
	if ra == nil || rb == nil {
		return nil, nil
	}
	var out []string
	for k, v := range rb.Files {
		// git knows a rendered secret only by its encrypted file.
		if ra.Files[k] != v && k != "apps/notes/.env" {
			out = append(out, k)
		}
	}
	for k := range ra.Files {
		if _, ok := rb.Files[k]; !ok {
			out = append(out, k)
		}
	}
	sort.Strings(out)
	return out, nil
}
func (r *rel) LastDeployed() string { return r.S.LastDeployed }
func (r *rel) MountsRead(ok bool) bool {
	first := !ok && !r.S.MountsUnread
	r.S.MountsUnread = !ok
	r.h().Save()
	return first
}
func (r *rel) ExecutableHooks(dir string) []string {
	if x := r.S.Releases[dir]; x != nil {
		return append([]string(nil), x.Hooks...)
	}
	return nil
}
func (r *rel) RecordDeployed(c string) error {
	if r.S.Fail["record"] || r.S.Fail["record:"+c] {
		return fmt.Errorf("last-deployed could not be written")
	}
	r.S.LastDeployed = c
	r.h().Save()
	return nil
}

// ---- stack -----------------------------------------------------------------

type stack Host

func (s *stack) h() *Host { return (*Host)(s) }

func (s *stack) release(dir string) *Release {
	if dir == "/opt/deploy" {
		dir = s.S.Link
	}
	return s.S.Releases[dir]
}

func (s *stack) Config(dir string) ([]byte, error) {
	r := s.release(dir)
	if r == nil {
		return nil, fmt.Errorf("no release at %s", dir)
	}
	root := dir
	if dir == "/opt/deploy" {
		root = s.S.Link
	}
	svcs, named := map[string]any{}, map[string]any{}
	for n, x := range r.Services {
		env := map[string]any{}
		for k, v := range x.Env {
			env[k] = v
		}
		var vols []map[string]any
		for _, m := range x.Mounts {
			src, abs := root+"/"+m, strings.HasPrefix(m, "/")
			if abs {
				src = m
			}
			vols = append(vols, map[string]any{"type": "bind", "source": src, "target": "/m/" + m, "read_only": !abs && !strings.HasSuffix(m, "/data")})
		}
		targets := make([]string, 0, len(x.Volumes))
		for target := range x.Volumes {
			targets = append(targets, target)
		}
		sort.Strings(targets) // Compose prints the same release the same way twice
		for _, target := range targets {
			v := x.Volumes[target]
			vols = append(vols, map[string]any{"type": "volume", "source": v, "target": target})
			def := map[string]any{"name": "deploy_" + v}
			if o := r.VolumeOpts[v]; o != "" {
				def["driver_opts"] = map[string]any{"device": o}
			}
			named[v] = def
		}
		nets := map[string]any{n + "_proxy": nil}
		for _, net := range x.Networks {
			nets[net] = nil
		}
		labels := x.Labels
		if labels == nil {
			labels = map[string]string{}
		}
		svcs[n] = map[string]any{"image": x.Image, "environment": env, "volumes": vols, "labels": labels,
			"networks": nets, "mem_limit": "134217728", "ports": x.Ports, "user": x.User, "command": x.Command, "entrypoint": x.Entrypoint, "depends_on": awaits(x)}
		if x.Alone {
			svcs[n].(map[string]any)["networks"], svcs[n].(map[string]any)["network_mode"] = nil, "none"
			// As Machine writes its inits, which alone have no network here.
			svcs[n].(map[string]any)["restart"], svcs[n].(map[string]any)["cap_add"] = "no", []string{"CHOWN", "DAC_OVERRIDE"}
		}
		for k, v := range x.More {
			svcs[n].(map[string]any)[k] = v
		}
	}
	return json.Marshal(map[string]any{"services": svcs, "volumes": named})
}
func awaits(x Svc) map[string]any {
	out := map[string]any{}
	for _, n := range x.Awaits {
		out[n] = map[string]any{"condition": "service_completed_successfully"}
	}
	return out
}

// BaseCaddy is Machine's own Caddy service in a release: BaseCaddy, or the
// release's own when that is not set.
func (s *stack) BaseCaddy(dir string) ([]byte, error) {
	r := s.release(dir)
	if r == nil {
		return nil, fmt.Errorf("no release at %s", dir)
	}
	c := r.Services["caddy"]
	if r.BaseCaddy != nil {
		c = *r.BaseCaddy
	}
	x := *s.h()
	st := *x.S
	base := map[string]Svc{"caddy": c}
	if r.BaseInit != nil {
		base["caddy-init"] = *r.BaseInit
	} else if i, ok := r.Services["caddy-init"]; ok {
		base["caddy-init"] = i
	}
	st.Releases = map[string]*Release{"/base": {Services: base}}
	x.S = &st
	return (*stack)(&x).Config("/base")
}

func (s *stack) Pull(dir string) error {
	if s.S.Fail["pull"] {
		return fmt.Errorf("registry unreachable")
	}
	for _, x := range s.release(dir).Services {
		s.S.Pulled[x.Image] = true
	}
	s.h().Save()
	return nil
}
func (s *stack) Images(dir string) ([]string, error) {
	var out []string
	for _, x := range s.release(dir).Services {
		out = append(out, x.Image)
	}
	sort.Strings(out)
	return out, nil
}
func (s *stack) ImageIDs(refs []string) (map[string]string, error) {
	out := map[string]string{}
	for _, r := range refs {
		out[r] = s.S.ImageIDs[r]
	}
	return out, nil
}

// ChangedNetworks reports the networks ChangedNets names for a release, as
// though Docker's live network differed from that release's definition.
func (s *stack) ChangedNetworks(dir string) (map[string]bool, error) {
	if dir == "/opt/deploy" {
		dir = s.S.Link
	}
	out := map[string]bool{}
	for _, n := range s.S.ChangedNets[dir] {
		out[n] = true
	}
	return out, nil
}

// StaleMounts compares each running container's mounts with a release. A
// container that a test put in place without From is taken as matching.
func (s *stack) StaleMounts(dir string) (map[string][]string, error) {
	if dir == "/opt/deploy" {
		dir = s.S.Link
	}
	out := map[string][]string{}
	if s.S.Fail["stale-mounts"] {
		return out, fmt.Errorf("the mounts could not be read")
	}
	r := s.release(dir)
	for _, c := range s.S.Containers {
		x, ok := r.Services[c.Service]
		from := s.S.Releases[c.From]
		if !ok || !c.Running || c.CandidateOf != "" || from == nil {
			continue
		}
		for _, m := range x.Mounts {
			if from.Files[m] != r.Files[m] || from.Files["secrets/"+m+".sops"] != r.Files["secrets/"+m+".sops"] {
				out[c.Service] = append(out[c.Service], m)
			}
		}
	}
	if s.S.Fail["stale-partial"] {
		return out, fmt.Errorf("one container could not be examined")
	}
	return out, nil
}

// Reboot starts every container again, which opens its mounts through the link.
func (h *Host) Reboot() {
	for _, c := range h.S.Containers {
		c.From = h.S.Link
	}
	h.Save()
}

func ctrName(svc string) string { return "deploy-" + svc + "-1" }

func (h *Host) ip() string {
	h.S.NextIP++
	return fmt.Sprintf("172.18.0.%d", h.S.NextIP+1)
}

// byHost finds the container a dial host names: a service name or an IP.
func (h *Host) byHost(host string) *Ctr {
	for _, c := range h.S.Containers {
		if c.IP == host {
			return c
		}
	}
	if c, ok := h.S.Containers[host]; ok {
		return c
	}
	return h.S.Containers[ctrName(host)]
}

func (s *stack) Up(dir string, o engine.UpOptions) error {
	r := s.release(dir)
	if r == nil {
		return fmt.Errorf("no release at %s", dir)
	}
	want := o.Services
	if len(want) == 0 {
		for n := range r.Services {
			want = append(want, n)
		}
		sort.Strings(want)
		// --remove-orphans
		for name, c := range s.S.Containers {
			if c.CandidateOf != "" {
				continue
			}
			if _, ok := r.Services[c.Service]; !ok {
				delete(s.S.Containers, name)
			}
		}
	}
	awaited, ended := map[string]bool{}, ""
	for n, x := range r.Services {
		for _, a := range x.Awaits {
			awaited[a] = awaited[a] || slices.Contains(want, n)
		}
	}
	for _, svc := range want {
		x := r.Services[svc]
		c := s.S.Containers[ctrName(svc)]
		// Compose starts a one-shot service again on every up. With --wait it
		// takes a normal end for a failure, unless a service that waits for
		// this one comes up in the same call.
		if waited, ok := awaited[svc]; ok && !s.S.Fail["up:"+svc] && !s.S.Fail["up:"+svc+"@"+s.S.Link] {
			s.S.Containers[ctrName(svc)] = &Ctr{Name: ctrName(svc), Service: svc, Image: x.Image, Volumes: x.volumes(), Binds: x.binds(s.S.Link), From: s.S.Link}
			s.h().logf("up %s %s", svc, x.Image)
			s.h().Save()
			if !waited {
				ended = ctrName(svc)
			}
			continue
		}
		// up:<svc> fails every up of the service; up:<svc>@<release dir> only
		// while the link points at that release (a health wait that never
		// passes on one release, so a rollback can come up).
		if s.S.Fail["up:"+svc] || s.S.Fail["up:"+svc+"@"+s.S.Link] {
			s.h().logf("up %s failed", svc)
			// Compose replaced the container, and the new one never became healthy.
			s.S.Containers[ctrName(svc)] = &Ctr{Name: ctrName(svc), Service: svc, Image: x.Image, Running: true, IP: s.h().ip(), Restart: "unless-stopped", Volumes: x.volumes(), Binds: x.binds(s.S.Link), From: s.S.Link}
			s.h().startApp(s.S.Containers[ctrName(svc)])
			s.S.Containers[ctrName(svc)].Ready = false
			s.h().Save()
			return fmt.Errorf("container %s is unhealthy", ctrName(svc))
		}
		if c != nil && c.Image == x.Image && !o.ForceRecreate {
			if !c.Running {
				c.Running = true
				s.h().startApp(c)
			}
			if !c.Ready && s.S.Apps[c.Image] != nil {
				return fmt.Errorf("container %s is unhealthy", c.Name)
			}
			continue
		}
		if x.Labels["vps-scaffold.deploy.strategy"] == "blue-green" && s.routed(svc) && c != nil {
			s.h().violate("compose recreated blue-green %s while Caddy routed to it", svc)
		}
		s.S.Containers[ctrName(svc)] = &Ctr{Name: ctrName(svc), Service: svc, Image: x.Image, Running: true, Ready: !s.S.Fail["ready:"+svc], IP: s.h().ip(), Restart: "unless-stopped", Volumes: x.volumes(), Binds: x.binds(s.S.Link), From: s.S.Link}
		if !s.h().startApp(s.S.Containers[ctrName(svc)]) {
			s.h().Save()
			return fmt.Errorf("container %s is unhealthy", ctrName(svc))
		}
		s.h().logf("up %s %s", svc, x.Image)
		s.h().Save()
	}
	if ended != "" {
		return fmt.Errorf("container %s exited (0)", ended)
	}
	return nil
}

// routed reports whether Caddy dials a container, by its service name (for
// a service container) or its IP.
func (s *stack) routed(name string) bool {
	c := s.S.Containers[name]
	if c == nil {
		c = s.S.Containers[ctrName(name)]
	}
	if c != nil && c.Private {
		return false // it is on no network
	}
	for _, d := range s.S.Dials {
		h, _, _ := strings.Cut(d, ":")
		if h == name || c != nil && (h == c.IP || c.CandidateOf == "" && h == c.Service) {
			return true
		}
	}
	return false
}

func (s *stack) RunCandidate(dir, svc, name, id string) error {
	r := s.release(dir)
	if _, ok := s.S.Containers[name]; ok {
		return fmt.Errorf("container name %s is already in use", name)
	}
	s.S.CandidateRuns++
	s.S.Containers[name] = &Ctr{Name: name, Service: svc, Image: r.Services[svc].Image, Running: !s.S.Fail["start:"+name], Ready: !s.S.Fail["ready:"+name], CandidateOf: svc, DeployID: id, IP: s.h().ip()}
	s.h().logf("candidate %s %s", name, r.Services[svc].Image)
	s.h().Save()
	return nil
}
func (s *stack) Remove(name string, _ time.Duration) error {
	if c := s.S.Containers[name]; s.routed(name) && c != nil && c.Running {
		s.h().violate("removed %s while Caddy routed to it", name)
	}
	delete(s.S.Containers, name)
	s.h().logf("remove %s", name)
	s.h().Save()
	return nil
}
func (s *stack) conv(c *Ctr) engine.Container {
	if c.Private && c.Running && s.S.Fail["private-gone"] {
		c.Running = false
	}
	restarting := false
	health := map[bool]string{true: "healthy", false: "unhealthy"}[c.Ready]
	a := s.S.Apps[c.Image]
	switch {
	case c.Private && !c.HealthOn:
		health = ""
	case c.Private && !c.Ready:
		health = "starting"
	case a != nil && a.ExitsAfterSec > 0:
		// It has no healthcheck, and it stops by itself.
		health = ""
		restarting = c.Running && s.S.ClockSec >= c.StartedSec+a.ExitsAfterSec
	case a != nil && !c.Private && a.NoHealth:
		health = ""
	case a != nil && !c.Private && s.S.ClockSec < c.StartedSec+a.HealthAfterSec:
		health = "starting"
	}
	return engine.Container{Name: c.Name, Service: c.Service, Running: c.Running, Healthy: c.Running && c.Ready, Health: health, Started: time.Unix(c.StartedSec, 0), Restarting: restarting, Image: c.Image, CandidateOf: c.CandidateOf, DeployID: c.DeployID}
}
func (s *stack) Container(name string) (engine.Container, bool, error) {
	c, ok := s.S.Containers[name]
	if !ok {
		return engine.Container{}, false, nil
	}
	return s.conv(c), true, nil
}
func (s *stack) ServiceContainer(svc string) (engine.Container, bool, error) {
	return s.Container(ctrName(svc))
}
func (s *stack) Candidates() ([]engine.Container, error) {
	var out []engine.Container
	for _, c := range s.S.Containers {
		if c.CandidateOf != "" {
			out = append(out, s.conv(c))
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}
func (s *stack) MemoryUsage(string) (int64, error) { return 40 << 20, nil }
func (s *stack) ImageLabels(ref string) (map[string]string, error) {
	if s.S.KitImages[ref] {
		return map[string]string{"org.vps-app-kit.declaration": "{}"}, nil
	}
	if a := s.S.Apps[ref]; a != nil {
		if s.S.Fail["labels:"+ref] {
			return nil, fmt.Errorf("no such image")
		}
		return a.Labels, nil
	}
	return map[string]string{}, nil
}
func (s *stack) CandidateIP(name string) (string, error) {
	if c, ok := s.S.Containers[name]; ok && c.IP != "" {
		return c.IP, nil
	}
	return "", fmt.Errorf("no address for %s", name)
}
func (s *stack) PruneImages() error { s.h().logf("prune images"); return nil }

// NotUp lists the containers that are not running or not ready.
func (s *stack) NotUp() ([]string, error) {
	var out []string
	for _, c := range s.S.Containers {
		if c.CandidateOf == "" && (!c.Running || !c.Ready) {
			out = append(out, c.Name+": Restarting")
		}
	}
	sort.Strings(out)
	return out, nil
}
func (s *stack) DockerRoot() (string, error) { return "/var/lib/docker", nil }

// binds are the folders of the host that the service can write to.
func (x Svc) binds(root string) map[string]string {
	out := map[string]string{}
	for _, m := range x.Mounts {
		if strings.HasPrefix(m, "/") {
			out["/m/"+m] = m
		} else if strings.HasSuffix(m, "/data") {
			out["/m/"+m] = root + "/" + m
		}
	}
	return out
}

func (x Svc) volumes() map[string]string {
	out := map[string]string{}
	for t, v := range x.Volumes {
		out[t] = "deploy_" + v
	}
	return out
}

// ---- router ----------------------------------------------------------------

type router Host

func (r *router) Dials() ([]string, error) {
	if r.S.Fail["caddy"] {
		return nil, fmt.Errorf("admin socket refused")
	}
	return append([]string(nil), r.S.Dials...), nil
}
func (r *router) Retarget(from, to string) error {
	if c := (*Host)(r).byHost(to); c != nil && r.S.Fail["retarget:"+c.Name] || r.S.Fail["retarget:"+to] {
		return fmt.Errorf("caddy refused the configuration")
	}
	for i, d := range r.S.Dials {
		h, p, _ := strings.Cut(d, ":")
		if h == from {
			r.S.Dials[i] = to + ":" + p
		}
	}
	if c := (*Host)(r).byHost(to); c == nil || !c.Running {
		(*Host)(r).violate("Caddy sent %s to %s, which is not running", from, to)
	}
	(*Host)(r).logf("retarget %s -> %s", from, to)
	(*Host)(r).Save()
	return nil
}

// ---- prober ----------------------------------------------------------------

type prober Host

func (p *prober) find(name string) *Ctr { return (*Host)(p).byHost(name) }
func (p *prober) Ready(name, port, path string) engine.Probe {
	c := p.find(name)
	if c == nil || !c.Running {
		return engine.Probe{Err: fmt.Errorf("no such host")}
	}
	if !c.Ready {
		return engine.Probe{Status: 503, Release: p.S.ImageRelease[c.Image]}
	}
	if st, ok := p.S.Answer[name+path]; ok {
		return engine.Probe{Status: st, Release: p.S.ImageRelease[c.Image]}
	}
	return engine.Probe{Status: 200, Release: p.S.ImageRelease[c.Image]}
}
func (p *prober) ThroughCaddy(host, path string, headers map[string]string) engine.Probe {
	svc, ok := p.S.Hosts[host]
	if !ok {
		return engine.Probe{Err: fmt.Errorf("tls: no certificate for %s", host)}
	}
	if p.S.Gated[host] && path != "/healthz" {
		return engine.Probe{Status: 302}
	}
	for _, d := range p.S.Dials {
		h, _, _ := strings.Cut(d, ":")
		c := p.find(h)
		if h == svc || c != nil && c.Service == svc {
			if c == nil || !c.Running {
				return engine.Probe{Status: 502}
			}
			if c != nil && p.S.Fail["release:"+c.Name] {
				return engine.Probe{Status: 200, Release: "stale"}
			}
			return engine.Probe{Status: 200, Release: p.S.ImageRelease[c.Image]}
		}
	}
	return engine.Probe{Status: 502}
}
func (p *prober) External(host, path string) (engine.Probe, bool) {
	if p.S.Fail["external"] {
		return engine.Probe{Status: 502}, true
	}
	return engine.Probe{}, false
}
func (p *prober) LocalProbes(dir string) ([]string, error) {
	if p.S.Fail["probes"] || p.S.Fail["probes:"+p.S.Link] {
		if p.S.Fail["probes-forged"] {
			return []string{"app.example.org", "app.example.org (forged identity header)"}, nil
		}
		return []string{"app.example.org"}, nil
	}
	return nil, nil
}
func (p *prober) Smoke(input []byte) (bool, error) {
	if p.S.Fail["smoke"] {
		return true, fmt.Errorf("the synthetic user could not open the notes page")
	}
	return false, nil
}

// ---- host ------------------------------------------------------------------

type host Host

func (h *host) Disk(string) (uint64, uint64, error) { return h.S.DiskFree, h.S.Inodes, nil }
func (h *host) MemAvailable() (int64, error)        { return h.S.MemAvailable, nil }
func (h *host) SaveContainerLogs() error            { h.S.LogSaves++; (*Host)(h).Save(); return nil }
func (h *host) RunHooks(dir string, skip map[string]bool) error {
	for a := range skip {
		h.S.HooksSkipped = append(h.S.HooksSkipped, a)
	}
	h.S.HooksRun++
	(*Host)(h).logf("hooks")
	(*Host)(h).Save()
	if h.S.Fail["hooks"] {
		return fmt.Errorf("apps/x/deploy.sh exited 1")
	}
	return nil
}
func (h *host) Notify(title, body, prio, tags string) bool {
	h.S.Notifications = append(h.S.Notifications, title)
	h.S.Bodies = append(h.S.Bodies, body)
	(*Host)(h).Save()
	return !h.S.Fail["notify"]
}
func (h *host) HeavyLockHeld() (bool, bool) { return false, false }
func (h *host) HostPlayNotice(o, n string) (string, string) {
	return "", ""
}
func (h *host) Sleep(d time.Duration) {
	h.S.ClockSec += int64(d / time.Second)
	h.S.Slept += int64(d / time.Second)
}
func (h *host) Now() time.Time { return time.Unix(h.S.ClockSec, 0) }

// ---- gates -----------------------------------------------------------------

type gates Host

// Stack is the stack gate: Fail["stack:<title>"] refuses with that title,
// Fail["stack-cannot-run"] means the gate could not run.
func (g *gates) Stack(dir string) (*engine.StackRefusal, error) {
	if g.S.Fail["stack-missing"] {
		return nil, fmt.Errorf("%w: /usr/local/sbin/vps-deploy-stack-gate", engine.ErrStackGateMissing)
	}
	if g.S.Fail["stack-cannot-run"] {
		return nil, fmt.Errorf("vps-deploy-stack-gate: exit 2")
	}
	for _, t := range []string{"rendered files", "outbound access", "volume owners", "compose config", "Caddy configuration"} {
		if g.S.Fail["stack:"+t] {
			return &engine.StackRefusal{Title: t, Why: "the stack gate refused " + t, Detail: "detail for " + t}, nil
		}
	}
	return nil, nil
}

func (g *gates) Declarations(checkerRoot, dir string) ([]engine.Hold, bool, error) {
	if g.S.Fail["no-checker:"+checkerRoot] {
		return nil, false, nil
	}
	if g.S.Fail["declarations"] || g.S.Fail["declarations:"+dir] {
		return nil, true, fmt.Errorf("check-app-declarations.py: exit 2")
	}
	if dir == Dir(strings.Repeat("a", 40)) {
		return g.S.DeclHoldsPrev, true, nil
	}
	return g.S.DeclHolds, true, nil
}
func (g *gates) Precheck(dir string, a engine.PrecheckArgs) ([]string, bool, error) {
	if g.S.Fail["precheck"] {
		return nil, true, fmt.Errorf("vps-deploy-precheck: exit 1")
	}
	g.S.PrecheckArgs = append([]string{"--commit", a.Commit}, a.Force...)
	for _, n := range a.NetworkChanged {
		g.S.PrecheckArgs = append(g.S.PrecheckArgs, "--network-changed", n)
	}
	for _, sk := range a.Skip {
		g.S.PrecheckArgs = append(g.S.PrecheckArgs, "--skip", sk)
	}
	(*Host)(g).logf("precheck %s", strings.Join(g.S.PrecheckArgs, " "))
	for _, c := range g.S.Containers {
		if g.S.DemoClosed && slices.Contains(g.S.PrecheckHeld, c.Service) {
			c.Running = false
		}
	}
	(*Host)(g).Save()
	return g.S.PrecheckHeld, true, nil
}

// Scenario builds the standard test host: a live release A with a
// blue-green service "web" and a plain service "api", and a tip B that
// changes both images.
func Scenario(dir string) *Host {
	h := New(filepath.Join(dir, "host.json"))
	bg := map[string]string{"vps-scaffold.deploy.strategy": "blue-green"}
	files := func(v string) map[string]string {
		return map[string]string{
			".env":                              "DOMAIN=example.org\n",
			".generated/caddy/route-access.tsv": "web.{$DOMAIN}\tpublic\t/\napi.{$DOMAIN}\tgroups\tstaff\n",
			".generated/caddy/apps.caddy":       "web.{$DOMAIN} {\n\treverse_proxy web:8080\n}\napi.{$DOMAIN} {\n\treverse_proxy api:9000\n}\n",
			"apps/web/docker-compose.yml":       "v" + v,
		}
	}
	a := &Release{Commit: strings.Repeat("a", 40), Scaffold: strings.Repeat("5", 40), Files: files("1"),
		Services: map[string]Svc{"web": {Image: "web@sha256:01", Labels: bg, Env: map[string]string{"KEY": "one"}}, "api": {Image: "api@sha256:01"}}}
	b := &Release{Commit: strings.Repeat("b", 40), Scaffold: strings.Repeat("5", 40), Files: files("2"),
		Services: map[string]Svc{"web": {Image: "web@sha256:02", Labels: bg, Env: map[string]string{"KEY": "two"}}, "api": {Image: "api@sha256:02"}}}
	h.AddRelease(a)
	h.AddRelease(b)
	h.S.ImageRelease = map[string]string{"web@sha256:01": "web-r1", "web@sha256:02": "web-r2", "api@sha256:01": "api-r1", "api@sha256:02": "api-r2"}
	h.S.Ancestors[b.Commit] = []string{a.Commit}
	h.S.Link = Dir(a.Commit)
	h.S.History = []string{Dir(a.Commit)}
	h.S.LastDeployed = a.Commit
	h.S.Tip = b.Commit
	h.S.Dials = []string{"web:8080", "api:9000", "auth:9091"}
	h.S.Hosts = map[string]string{"web.example.org": "web", "api.example.org": "api"}
	h.S.Gated = map[string]bool{"api.example.org": true}
	h.S.Containers[ctrName("web")] = &Ctr{Name: ctrName("web"), Service: "web", Image: "web@sha256:01", Running: true, Ready: true, IP: h.ip(), From: h.S.Link}
	h.S.Containers[ctrName("api")] = &Ctr{Name: ctrName("api"), Service: "api", Image: "api@sha256:01", Running: true, Ready: true, IP: h.ip(), From: h.S.Link}
	h.Save()
	return h
}
