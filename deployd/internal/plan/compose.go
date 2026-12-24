// Package plan turns two resolved Compose configurations into the structured
// diff a deploy prints and stores before it changes anything: per service,
// the image, mounts, networks, environment keys (never values), capabilities,
// limits and routes, and the strategy each service will be brought up with.
package plan

import (
	"cmp"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"path"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Labels a server repo sets on a service to choose how it is deployed. The
// server repo is reviewed and signed; the image's own labels are not, so
// nothing here is read from an image.
const (
	LabelStrategy  = "vps-scaffold.deploy.strategy"  // blue-green | stop-first (absent: recreate)
	LabelReadiness = "vps-scaffold.deploy.readiness" // path, default /readyz
	LabelPort      = "vps-scaffold.deploy.port"      // the port Caddy dials, when the routes do not say
	LabelDrain     = "vps-scaffold.deploy.drain"     // seconds to keep a replaced container, 30-60
	LabelRelease   = "vps-scaffold.deploy.release-path"
	// LabelAnswers names a path the deploy asks, from Caddy's container
	// with GET, after compose up: a service with no health check of its own
	// is ready once it answers below 500 (backbar.yaml, A2.1).
	LabelAnswers = "vps-scaffold.deploy.answers"
)

// Service is the part of a resolved Compose service the plan compares.
type Service struct {
	Name        string
	Image       string
	User        string
	ReadOnly    bool
	Privileged  bool
	NetworkMode string
	CapAdd      []string
	CapDrop     []string
	SecurityOpt []string
	MemLimit    string
	PidsLimit   string
	Ports       []string
	Mounts      []Mount
	Networks    []string
	// Aliases maps each network to the service's aliases on it.
	Aliases       map[string][]string
	ContainerName string
	Hostname      string
	Pid           string
	Ipc           string
	VolumesFrom   []string
	// Health is what the service sets of its health check, and HealthOff
	// turns off the image's own.
	Health    Health
	HealthOff bool
	// AwaitedBy names the services that start only once this one has run to
	// its end without an error.
	AwaitedBy           []string
	Entrypoint, Command []string
	Env                 map[string]string // values are used for comparison only, never stored
	Labels              map[string]string
	Raw                 json.RawMessage
}

// Health is a health check: whether it has a command, and its timing, in which
// zero means not set.
type Health struct {
	Test                           bool
	Interval, Timeout, StartPeriod time.Duration
	Retries                        int
}

// Over is this health check with what it leaves out taken from the image's, and
// then from Docker's defaults.
func (h Health) Over(image Health) Health {
	return Health{Test: h.Test || image.Test,
		Interval:    cmp.Or(h.Interval, image.Interval, 30*time.Second),
		Timeout:     cmp.Or(h.Timeout, image.Timeout, 30*time.Second),
		StartPeriod: cmp.Or(h.StartPeriod, image.StartPeriod),
		Retries:     cmp.Or(h.Retries, image.Retries, 3)}
}

// Mount is one volume entry.
type Mount struct {
	Type     string `json:"type"`
	Source   string `json:"source"`
	Target   string `json:"target"`
	ReadOnly bool   `json:"read_only"`
}

func (m Mount) String() string {
	ro := ""
	if m.ReadOnly {
		ro = ":ro"
	}
	return fmt.Sprintf("%s %s:%s%s", m.Type, m.Source, m.Target, ro)
}

// Project is a resolved Compose configuration.
type Project struct {
	Services map[string]*Service
	Networks map[string]json.RawMessage
	// Volumes maps each volume's key to the name Docker knows it by, and
	// VolumeDefs to its definition.
	Volumes    map[string]string
	VolumeDefs map[string]json.RawMessage
	// Digest is a hash of the whole resolved configuration, values included.
	// It is compared between the plan and the activation and never stored
	// beside anything that could reveal what it covers.
	Digest string
}

// Parse reads `docker compose config --format json`.
func Parse(b []byte, root string) (*Project, error) {
	var raw struct {
		Services map[string]json.RawMessage `json:"services"`
		Networks map[string]json.RawMessage `json:"networks"`
		Volumes  map[string]json.RawMessage `json:"volumes"`
	}
	if err := json.Unmarshal(b, &raw); err != nil {
		return nil, fmt.Errorf("compose config: %w", err)
	}
	sum := sha256.Sum256(b)
	p := &Project{Services: map[string]*Service{}, Networks: raw.Networks, Volumes: map[string]string{}, VolumeDefs: raw.Volumes, Digest: fmt.Sprintf("%x", sum)}
	for key, v := range raw.Volumes {
		var def struct {
			Name string `json:"name"`
		}
		if err := json.Unmarshal(v, &def); err != nil {
			return nil, fmt.Errorf("compose config: volume %s: %w", key, err)
		}
		p.Volumes[key] = cmp.Or(def.Name, key)
	}
	for name, rs := range raw.Services {
		s, err := parseService(name, rs, root)
		if err != nil {
			return nil, err
		}
		p.Services[name] = s
	}
	for name, rs := range raw.Services {
		var r struct {
			DependsOn map[string]struct {
				Condition string `json:"condition"`
			} `json:"depends_on"`
		}
		if err := json.Unmarshal(rs, &r); err != nil {
			return nil, fmt.Errorf("compose config: service %s: %w", name, err)
		}
		for dep, on := range r.DependsOn {
			if d := p.Services[dep]; d != nil && on.Condition == "service_completed_successfully" {
				d.AwaitedBy = append(d.AwaitedBy, name)
			}
		}
	}
	return p, nil
}

func parseService(name string, b json.RawMessage, root string) (*Service, error) {
	var r struct {
		Image         string                     `json:"image"`
		User          string                     `json:"user"`
		ReadOnly      bool                       `json:"read_only"`
		Privileged    bool                       `json:"privileged"`
		NetworkMode   string                     `json:"network_mode"`
		CapAdd        []string                   `json:"cap_add"`
		CapDrop       []string                   `json:"cap_drop"`
		SecurityOpt   []string                   `json:"security_opt"`
		MemLimit      json.RawMessage            `json:"mem_limit"`
		PidsLimit     json.RawMessage            `json:"pids_limit"`
		Ports         []json.RawMessage          `json:"ports"`
		Volumes       []Mount                    `json:"volumes"`
		Networks      map[string]json.RawMessage `json:"networks"`
		Environment   map[string]*string         `json:"environment"`
		Labels        map[string]string          `json:"labels"`
		ContainerName string                     `json:"container_name"`
		Hostname      string                     `json:"hostname"`
		Pid           string                     `json:"pid"`
		Ipc           string                     `json:"ipc"`
		VolumesFrom   []string                   `json:"volumes_from"`
		Entrypoint    []string                   `json:"entrypoint"`
		Command       []string                   `json:"command"`
		Healthcheck   *struct {
			Test        []string `json:"test"`
			Disable     bool     `json:"disable"`
			Interval    string   `json:"interval"`
			Timeout     string   `json:"timeout"`
			StartPeriod string   `json:"start_period"`
			Retries     int      `json:"retries"`
		} `json:"healthcheck"`
	}
	if err := json.Unmarshal(b, &r); err != nil {
		return nil, fmt.Errorf("compose config: service %s: %w", name, err)
	}
	s := &Service{
		Name: name, Image: r.Image, User: r.User, ReadOnly: r.ReadOnly, Privileged: r.Privileged,
		NetworkMode: r.NetworkMode, CapAdd: sorted(r.CapAdd), CapDrop: sorted(r.CapDrop),
		SecurityOpt: sorted(r.SecurityOpt), MemLimit: scalar(r.MemLimit), PidsLimit: scalar(r.PidsLimit),
		Env: map[string]string{}, Labels: r.Labels, Raw: b,
		Aliases: map[string][]string{}, ContainerName: r.ContainerName, Hostname: r.Hostname,
		Pid: r.Pid, Ipc: r.Ipc, VolumesFrom: r.VolumesFrom, Entrypoint: r.Entrypoint, Command: r.Command,
	}
	if h := r.Healthcheck; h != nil {
		s.HealthOff = h.Disable || len(h.Test) > 0 && h.Test[0] == "NONE"
		s.Health = Health{Test: !s.HealthOff && len(h.Test) > 0, Retries: h.Retries}
		for d, v := range map[*time.Duration]string{&s.Health.Interval: h.Interval, &s.Health.Timeout: h.Timeout, &s.Health.StartPeriod: h.StartPeriod} {
			if v == "" {
				continue
			}
			t, err := time.ParseDuration(v)
			if err != nil {
				return nil, fmt.Errorf("compose config: service %s: health check: %w", name, err)
			}
			*d = t
		}
	}
	if s.Labels == nil {
		s.Labels = map[string]string{}
	}
	for _, p := range r.Ports {
		s.Ports = append(s.Ports, string(p))
	}
	for _, v := range r.Volumes {
		if v.Type == "bind" && root != "" {
			v.Source = relTo(v.Source, root)
		}
		s.Mounts = append(s.Mounts, v)
	}
	sort.Slice(s.Mounts, func(i, j int) bool { return s.Mounts[i].String() < s.Mounts[j].String() })
	for n, raw := range r.Networks {
		s.Networks = append(s.Networks, n)
		var net struct {
			Aliases []string `json:"aliases"`
		}
		if len(raw) > 0 && string(raw) != "null" && json.Unmarshal(raw, &net) == nil && len(net.Aliases) > 0 {
			s.Aliases[n] = net.Aliases
		}
	}
	sort.Strings(s.Networks)
	for k, v := range r.Environment {
		if v == nil {
			s.Env[k] = "\x00unset"
		} else {
			s.Env[k] = *v
		}
	}
	return s, nil
}

// relTo reports a bind source under a release as a path relative to it, so
// two releases' mounts compare equal when they mount the same repo file. The
// whole release is "./".
func relTo(src, root string) string {
	at := path.Clean(src) + "/"
	for _, r := range strings.Split(root, "\x00") {
		r = strings.TrimSuffix(r, "/") + "/"
		if r != "/" && strings.HasPrefix(at, r) {
			return "./" + strings.TrimSuffix(strings.TrimPrefix(at, r), "/")
		}
	}
	return src
}

func scalar(b json.RawMessage) string {
	if len(b) == 0 || string(b) == "null" {
		return ""
	}
	var s string
	if json.Unmarshal(b, &s) == nil {
		return s
	}
	var n json.Number
	if json.Unmarshal(b, &n) == nil {
		if i, err := strconv.ParseInt(n.String(), 10, 64); err == nil {
			return strconv.FormatInt(i, 10)
		}
		return n.String()
	}
	return string(b)
}

func sorted(in []string) []string {
	out := append([]string(nil), in...)
	sort.Strings(out)
	return out
}
