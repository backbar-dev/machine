//go:build linux

package system

import (
	"encoding/json"
	"fmt"
	"net"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// Stack is the docker CLI for project "deploy".
type Stack struct {
	R      *Runner
	Docker string
	// RetryWait is the pause before compose up is tried a second time.
	RetryWait time.Duration
	// StaleMountsBin is /usr/local/sbin/vps-deploy-stale-mounts.
	StaleMountsBin string
}

// NewStack returns the production docker.
func NewStack(r *Runner) *Stack {
	return &Stack{R: r, Docker: "/usr/bin/docker", RetryWait: 30 * time.Second}
}

var nameRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`)

func (s *Stack) docker(timeout time.Duration, dir string, args ...string) ([]byte, error) {
	if dir == "" {
		dir = "/"
	}
	return s.R.Output(timeout, dir, nil, s.Docker, args...)
}

func (s *Stack) Config(dir string) ([]byte, error) {
	return s.docker(2*time.Minute, dir, "compose", "config", "--format", "json")
}

func (s *Stack) Pull(dir string) error {
	return s.R.Stream(60*time.Minute, dir, nil, nil, s.Docker, "compose", "pull", "--policy", "always")
}

func (s *Stack) Images(dir string) ([]string, error) {
	out, err := s.docker(2*time.Minute, dir, "compose", "config", "--images")
	if err != nil {
		return nil, err
	}
	seen := map[string]bool{}
	var refs []string
	for _, l := range strings.Split(string(out), "\n") {
		if l = strings.TrimSpace(l); l != "" && !seen[l] {
			seen[l] = true
			refs = append(refs, l)
		}
	}
	sort.Strings(refs)
	return refs, nil
}

func (s *Stack) ImageIDs(refs []string) (map[string]string, error) {
	out := map[string]string{}
	for _, r := range refs {
		b, err := s.docker(time.Minute, "", "image", "inspect", "--format", "{{.Id}}", "--", r)
		if err != nil {
			return nil, err
		}
		out[r] = strings.TrimSpace(string(b))
	}
	return out, nil
}

// ChangedNetworks returns the network keys whose definition (internal,
// driver, IPv6) differs from the live network of the same name. Compose
// would remove and recreate such a network and reconnect its containers
// without their service aliases (seen on a server, 2026-11-04), so the services on it
// are recreated in a compose up of their own.
func (s *Stack) ChangedNetworks(dir string) (map[string]bool, error) {
	b, err := s.Config(dir)
	if err != nil {
		return nil, err
	}
	var cfg struct {
		Networks map[string]*struct {
			Name       string `json:"name"`
			External   bool   `json:"external"`
			Internal   bool   `json:"internal"`
			Driver     string `json:"driver"`
			EnableIPv6 bool   `json:"enable_ipv6"`
		} `json:"networks"`
	}
	if err := json.Unmarshal(b, &cfg); err != nil {
		return nil, err
	}
	out := map[string]bool{}
	for key, n := range cfg.Networks {
		if n == nil || n.External {
			continue
		}
		name := n.Name
		if name == "" {
			name = key
		}
		raw, err := s.docker(time.Minute, "", "network", "inspect", "--format", "{{json .}}", "--", name)
		if err != nil {
			continue // not created yet: compose creates it, with aliases
		}
		var live struct {
			Internal   bool   `json:"Internal"`
			Driver     string `json:"Driver"`
			EnableIPv6 bool   `json:"EnableIPv6"`
		}
		if json.Unmarshal(raw, &live) != nil {
			continue
		}
		want := n.Driver
		if want == "" {
			want = "bridge"
		}
		have := live.Driver
		if have == "" {
			have = "bridge"
		}
		if n.Internal != live.Internal || want != have || n.EnableIPv6 != live.EnableIPv6 {
			out[key] = true
		}
	}
	return out, nil
}

// StaleMounts runs vps-deploy-stale-mounts, as the shell does.
func (s *Stack) StaleMounts(dir string) (map[string][]string, error) {
	b, err := s.R.Output(5*time.Minute, "/", nil, s.StaleMountsBin, dir)
	if err == nil && !strings.HasSuffix("\n"+string(b), "\nend\n") {
		err = fmt.Errorf("%s gave no complete answer", s.StaleMountsBin)
	}
	out := map[string][]string{}
	for _, l := range strings.Split(string(b), "\n") {
		if svc, path, ok := strings.Cut(l, "\t"); ok && nameRe.MatchString(svc) {
			out[svc] = append(out[svc], path)
		}
	}
	return out, err
}

// Up runs compose up --wait, with one retry for a transient engine hiccup,
// and names the containers that are not up when it fails twice.
func (s *Stack) Up(dir string, o engine.UpOptions) error {
	args := []string{"compose", "up", "-d", "--remove-orphans", "--wait"}
	if o.ForceRecreate {
		args = append(args, "--force-recreate")
	}
	if o.NoDeps {
		args = append(args, "--no-deps")
	}
	for _, svc := range o.Services {
		if !nameRe.MatchString(svc) {
			return fmt.Errorf("%q is not a service name", svc)
		}
	}
	args = append(args, o.Services...)
	if err := s.R.Stream(30*time.Minute, dir, nil, nil, s.Docker, args...); err == nil {
		return nil
	}
	fmt.Fprintf(s.R.Out, "vps-deployd: compose up --wait failed; retrying once in %s.\n", s.RetryWait)
	time.Sleep(s.RetryWait)
	err := s.R.Stream(30*time.Minute, dir, nil, nil, s.Docker, args...)
	if err == nil {
		return nil
	}
	if lines, e2 := s.NotUp(); e2 == nil {
		fmt.Fprintln(s.R.Out, "vps-deployd: containers not up:")
		for _, l := range lines {
			fmt.Fprintln(s.R.Out, "  "+l)
		}
	}
	return err
}

// NotUp lists every container that is not up, as the shell's health-wait
// alert does (docker ps -a, less "Up " and "Exited (0)").
func (s *Stack) NotUp() ([]string, error) {
	out, err := s.docker(time.Minute, "", "ps", "-a", "--format", "{{.Names}}: {{.Status}}")
	if err != nil {
		return nil, err
	}
	var lines []string
	for _, l := range strings.Split(string(out), "\n") {
		if l != "" && !strings.Contains(l, ": Up ") && !strings.Contains(l, ": Exited (0)") {
			lines = append(lines, l)
		}
	}
	return lines, nil
}

// RunCandidate starts one copy of a service from a release with docker
// compose run: the same image, user, capabilities, limits, mounts, volumes
// and networks as the service, but no network alias (Caddy reaches it only
// by its own name), no published ports, no restart policy, and labels that
// say it is a candidate.
func (s *Stack) RunCandidate(dir, service, name, deployID string) error {
	if !nameRe.MatchString(service) || !nameRe.MatchString(name) || !nameRe.MatchString(deployID) {
		return fmt.Errorf("bad candidate name")
	}
	_, err := s.docker(5*time.Minute, dir, "compose", "run", "-d", "--no-deps", "--quiet-pull",
		"--name", name,
		"--label", "vps-scaffold.candidate-of="+service,
		"--label", "vps-scaffold.deploy-id="+deployID,
		service)
	return err
}

func (s *Stack) Remove(name string, stopTimeout time.Duration) error {
	if !nameRe.MatchString(name) {
		return fmt.Errorf("%q is not a container name", name)
	}
	secs := strconv.Itoa(int(stopTimeout / time.Second))
	if _, err := s.docker(stopTimeout+time.Minute, "", "stop", "-t", secs, "--", name); err != nil {
		if _, found, _ := s.Container(name); !found {
			return nil
		}
	}
	_, err := s.docker(time.Minute, "", "rm", "-f", "--", name)
	return err
}

type inspect struct {
	Name  string `json:"Name"`
	State struct {
		Running    bool      `json:"Running"`
		StartedAt  time.Time `json:"StartedAt"`
		Restarting bool      `json:"Restarting"`
		Health     *struct {
			Status string `json:"Status"`
		} `json:"Health"`
		Pid int `json:"Pid"`
	} `json:"State"`
	Config struct {
		Image  string            `json:"Image"`
		Labels map[string]string `json:"Labels"`
	} `json:"Config"`
}

func (s *Stack) inspect(name string) (*inspect, bool, error) {
	// Quiet: a missing container is an answer here, not news for the log.
	out, err := (&Runner{}).Output(time.Minute, "/", nil, s.Docker, "inspect", "--type", "container", "--", name)
	if err != nil {
		if strings.Contains(err.Error(), "No such") {
			return nil, false, nil
		}
		return nil, false, err
	}
	var v []inspect
	if err := json.Unmarshal(out, &v); err != nil || len(v) != 1 {
		return nil, false, fmt.Errorf("docker inspect %s: unexpected answer", name)
	}
	return &v[0], true, nil
}

// Container reports a container. Healthy means running and not reported
// unhealthy by its own healthcheck: readiness itself is asked of /readyz.
func (s *Stack) Container(name string) (engine.Container, bool, error) {
	if !nameRe.MatchString(name) {
		return engine.Container{}, false, fmt.Errorf("%q is not a container name", name)
	}
	v, found, err := s.inspect(name)
	if err != nil || !found {
		return engine.Container{}, found, err
	}
	healthy := v.State.Running && (v.State.Health == nil || v.State.Health.Status != "unhealthy")
	health := ""
	if v.State.Health != nil && v.State.Health.Status != "none" {
		health = v.State.Health.Status
	}
	return engine.Container{
		Health: health, Started: v.State.StartedAt, Restarting: v.State.Restarting,
		Name: strings.TrimPrefix(v.Name, "/"), Service: v.Config.Labels["com.docker.compose.service"],
		Running: v.State.Running, Healthy: healthy, Image: v.Config.Image,
		CandidateOf: v.Config.Labels["vps-scaffold.candidate-of"], DeployID: v.Config.Labels["vps-scaffold.deploy-id"],
	}, true, nil
}

func (s *Stack) ServiceContainer(service string) (engine.Container, bool, error) {
	if !nameRe.MatchString(service) {
		return engine.Container{}, false, fmt.Errorf("%q is not a service name", service)
	}
	out, err := s.docker(time.Minute, "", "ps", "-a",
		"--filter", "label=com.docker.compose.project=deploy",
		"--filter", "label=com.docker.compose.service="+service,
		"--filter", "label=com.docker.compose.oneoff=False",
		"--format", "{{.Names}}")
	if err != nil {
		return engine.Container{}, false, err
	}
	names := strings.Fields(string(out))
	if len(names) == 0 {
		return engine.Container{}, false, nil
	}
	sort.Strings(names)
	return s.Container(names[0])
}

// Candidates lists the blue/green candidates this engine could have made:
// compose one-off containers of project deploy, named <service>-candidate
// for a service that is not shared, whose candidate label is set on the
// container and not baked into its image. A container that only carries the
// label is not one, and nothing acts on it. The engine also requires the
// deploy ID to name a run in its journal.
func (s *Stack) Candidates() ([]engine.Container, error) {
	out, err := s.docker(time.Minute, "", "ps", "-a",
		"--filter", "label=vps-scaffold.candidate-of",
		"--filter", "label=com.docker.compose.project=deploy",
		"--filter", "label=com.docker.compose.oneoff=True",
		"--format", "{{.Names}}")
	if err != nil {
		return nil, err
	}
	var cs []engine.Container
	for _, n := range strings.Fields(string(out)) {
		c, found, err := s.Container(n)
		if err != nil || !found {
			continue
		}
		if c.CandidateOf == "" || plan.IsShared(c.CandidateOf) || c.Name != c.CandidateOf+"-candidate" {
			fmt.Fprintf(s.R.Out, "vps-deployd: %s carries the candidate label but is not a candidate of a non-shared service by name; it is left alone.\n", n)
			continue
		}
		if s.imageHasLabel(n, "vps-scaffold.candidate-of") {
			fmt.Fprintf(s.R.Out, "vps-deployd: %s's image carries the candidate label itself; it is left alone.\n", n)
			continue
		}
		cs = append(cs, c)
	}
	return cs, nil
}

func (s *Stack) imageHasLabel(container, label string) bool {
	img, err := (&Runner{}).Output(time.Minute, "/", nil, s.Docker, "inspect", "--type", "container", "--format", "{{.Image}}", "--", container)
	if err != nil {
		return true // unknown counts as baked in: leave it alone
	}
	out, err := (&Runner{}).Output(time.Minute, "/", nil, s.Docker, "image", "inspect", "--format", "{{json .Config.Labels}}", "--", strings.TrimSpace(string(img)))
	if err != nil {
		return true
	}
	var labels map[string]string
	if json.Unmarshal(out, &labels) != nil {
		return true
	}
	_, ok := labels[label]
	return ok
}

// BaseCaddy resolves scaffold/docker/caddy.base.yml by itself, with the
// release's own settings.
func (s *Stack) BaseCaddy(dir string) ([]byte, error) {
	return s.docker(2*time.Minute, dir, "compose", "--project-directory", dir, "-f", filepath.Join(dir, "scaffold", "docker", "caddy.base.yml"), "config", "--format", "json")
}

// ImageLabels reads a pulled image's labels.
func (s *Stack) ImageLabels(ref string) (map[string]string, error) {
	out, err := (&Runner{}).Output(time.Minute, "/", nil, s.Docker, "image", "inspect", "--format", "{{json .Config.Labels}}", "--", ref)
	if err != nil {
		return nil, err
	}
	var labels map[string]string
	if err := json.Unmarshal(out, &labels); err != nil {
		return nil, err
	}
	return labels, nil
}

// CandidateIP is a container's IP on a network it shares with Caddy.
func (s *Stack) CandidateIP(name string) (string, error) {
	nets := func(n string) (map[string]string, error) {
		out, err := (&Runner{}).Output(time.Minute, "/", nil, s.Docker, "inspect", "--type", "container", "--format", "{{json .NetworkSettings.Networks}}", "--", n)
		if err != nil {
			return nil, err
		}
		var v map[string]struct {
			IPAddress string `json:"IPAddress"`
		}
		if err := json.Unmarshal(out, &v); err != nil {
			return nil, err
		}
		m := map[string]string{}
		for k, x := range v {
			m[k] = x.IPAddress
		}
		return m, nil
	}
	if !nameRe.MatchString(name) {
		return "", fmt.Errorf("%q is not a container name", name)
	}
	mine, err := nets(name)
	if err != nil {
		return "", err
	}
	caddy, found, err := s.ServiceContainer("caddy")
	if err != nil || !found {
		return "", fmt.Errorf("no caddy container")
	}
	theirs, err := nets(caddy.Name)
	if err != nil {
		return "", err
	}
	var shared []string
	for k := range mine {
		if _, ok := theirs[k]; ok && net.ParseIP(mine[k]) != nil {
			shared = append(shared, k)
		}
	}
	if len(shared) == 0 {
		return "", fmt.Errorf("%s shares no network with Caddy", name)
	}
	sort.Strings(shared)
	return mine[shared[0]], nil
}

var memRe = regexp.MustCompile(`^([0-9.]+)\s*([KMGT]?i?B)`)

// MemoryUsage reads the container's current use from docker stats.
func (s *Stack) MemoryUsage(name string) (int64, error) {
	out, err := s.docker(time.Minute, "", "stats", "--no-stream", "--format", "{{.MemUsage}}", "--", name)
	if err != nil {
		return 0, err
	}
	m := memRe.FindStringSubmatch(strings.TrimSpace(string(out)))
	if m == nil {
		return 0, fmt.Errorf("docker stats: %q", out)
	}
	v, _ := strconv.ParseFloat(m[1], 64)
	mult := map[string]float64{"B": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30, "TiB": 1 << 40, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9}[m[2]]
	if mult == 0 {
		mult = 1
	}
	return int64(v * mult), nil
}

func (s *Stack) PruneImages() error {
	_, err := s.docker(30*time.Minute, "", "image", "prune", "-af")
	return err
}

func (s *Stack) DockerRoot() (string, error) {
	out, err := s.docker(time.Minute, "", "info", "--format", "{{.DockerRootDir}}")
	return strings.TrimSpace(string(out)), err
}

// Pid returns a running container's process ID on the host.
func (s *Stack) Pid(name string) (int, error) {
	v, found, err := s.inspect(name)
	if err != nil {
		return 0, err
	}
	if !found || !v.State.Running || v.State.Pid <= 0 {
		return 0, fmt.Errorf("%s is not running", name)
	}
	return v.State.Pid, nil
}
