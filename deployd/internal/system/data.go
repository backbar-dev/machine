//go:build linux

package system

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// Data is Docker, the mount table and the backup lock, as an update that
// changes an app's data uses them.
type Data struct {
	Stack *Stack
	Lock  string // backup.sh's lock file
	// Outputs is the folder of KeepOutput's files.
	Outputs string
}

// privateLabel names the service a private container runs for. It is not the
// blue/green candidate's label: nothing may ever send traffic here.
const privateLabel = "vps-scaffold.private-check-of"

func (d *Data) quiet(timeout time.Duration, args ...string) ([]byte, error) {
	return (&Runner{}).Output(timeout, "/", nil, d.Stack.Docker, args...)
}

func (d *Data) Running(service string) (engine.Running, bool, error) {
	c, found, err := d.Stack.ServiceContainer(service)
	if err != nil || !found {
		return engine.Running{}, false, err
	}
	out, err := d.quiet(time.Minute, "inspect", "--type", "container", "--", c.Name)
	if err != nil {
		return engine.Running{}, false, err
	}
	var v []struct {
		Image string
		State struct {
			Running  bool
			Status   string
			ExitCode int
		}
		Config struct{ Image string }
		Mounts []struct {
			Type, Name, Source, Destination, Driver string
			RW                                      bool
		}
		HostConfig struct {
			RestartPolicy struct {
				Name              string
				MaximumRetryCount int
			}
		}
	}
	if err := json.Unmarshal(out, &v); err != nil || len(v) != 1 {
		return engine.Running{}, false, fmt.Errorf("docker inspect %s: unexpected answer", c.Name)
	}
	r := engine.Running{Container: c.Name, Image: v[0].Config.Image, ImageID: v[0].Image, Running: v[0].State.Running, ExitCode: v[0].State.ExitCode, NeverRan: v[0].State.Status == "created",
		Restart: v[0].HostConfig.RestartPolicy.Name}
	if r.Restart == "" {
		r.Restart = "no"
	}
	if n := v[0].HostConfig.RestartPolicy.MaximumRetryCount; r.Restart == "on-failure" && n > 0 {
		r.Restart += ":" + strconv.Itoa(n)
	}
	// By ID, so that a tag moved since cannot answer for the running image.
	if r.Labels, err = d.Stack.ImageLabels(r.ImageID); err != nil {
		return engine.Running{}, false, fmt.Errorf("the image of %s could not be read: %w", c.Name, err)
	}
	for _, m := range v[0].Mounts {
		x := engine.Mounted{Type: m.Type, Name: m.Name, Source: m.Source, Target: m.Destination, ReadOnly: !m.RW}
		if m.Type == "volume" {
			x.Plain = d.plain(m.Name, m.Source)
		}
		r.Mounts = append(r.Mounts, x)
	}
	return r, true, nil
}

// plain reports whether a volume is Docker's own local driver with no
// options (one with options is a mount), kept where Docker says it is.
func (d *Data) plain(name, source string) bool {
	if !nameRe.MatchString(name) {
		return false
	}
	out, err := d.quiet(time.Minute, "volume", "inspect", "--", name)
	if err != nil {
		return false
	}
	var v []struct {
		Driver, Mountpoint, Scope string
		Options                   map[string]string
	}
	return json.Unmarshal(out, &v) == nil && len(v) == 1 && v[0].Driver == "local" && v[0].Scope == "local" &&
		len(v[0].Options) == 0 && v[0].Mountpoint == source && strings.HasPrefix(source, "/")
}

func (d *Data) Place(typ, source string) (engine.Mounted, bool, error) {
	m := engine.Mounted{Type: typ, Source: source}
	if typ != "volume" {
		fi, err := os.Stat(source)
		switch {
		case errors.Is(err, fs.ErrNotExist):
			return m, false, nil
		case err != nil:
			return m, true, nil
		case fi.IsDir():
			return m, !emptyDir(source), nil
		}
		return m, fi.Mode().IsRegular() && fi.Size() > 0, nil // not a socket or a device
	}
	m.Name, m.Source = source, ""
	if !nameRe.MatchString(source) {
		return m, false, fmt.Errorf("%q is not a volume name", source)
	}
	out, err := d.quiet(time.Minute, "volume", "ls", "--format", "{{.Name}}")
	if err != nil {
		return m, false, err
	}
	if !slices.Contains(strings.Fields(string(out)), source) {
		return m, false, nil
	}
	if out, err = d.quiet(time.Minute, "volume", "inspect", "--format", "{{.Mountpoint}}", "--", source); err != nil {
		return m, false, err
	}
	m.Source = strings.TrimSpace(string(out))
	m.Plain = d.plain(source, m.Source)
	return m, !m.Plain || !emptyDir(m.Source), nil
}

func emptyDir(dir string) bool {
	ents, err := os.ReadDir(dir)
	return err == nil && len(ents) == 0
}

func (d *Data) Users(volume string) ([]engine.Container, error) {
	if !nameRe.MatchString(volume) {
		return nil, fmt.Errorf("%q is not a volume name", volume)
	}
	out, err := d.quiet(time.Minute, "ps", "-a", "--no-trunc", "--filter", "volume="+volume, "--format", "{{.Names}}")
	if err != nil {
		return nil, err
	}
	var cs []engine.Container
	for _, n := range strings.Fields(string(out)) {
		c, found, err := d.Stack.Container(n)
		if err != nil {
			return nil, err
		}
		if found {
			cs = append(cs, c)
		}
	}
	return cs, nil
}

func (d *Data) MountPoints() ([]string, error) {
	b, err := os.ReadFile("/proc/self/mountinfo")
	if err != nil {
		return nil, err
	}
	return parseMountinfo(string(b)), nil
}

func parseMountinfo(s string) []string {
	var out []string
	unescape := strings.NewReplacer(`\040`, " ", `\011`, "\t", `\012`, "\n", `\134`, `\`)
	for _, l := range strings.Split(s, "\n") {
		if f := strings.Fields(l); len(f) > 4 {
			out = append(out, unescape.Replace(f[4]))
		}
	}
	return out
}

func (d *Data) Halt(container string, timeout time.Duration) error {
	if !nameRe.MatchString(container) {
		return fmt.Errorf("%q is not a container name", container)
	}
	// The policy goes first: a reboot from here on leaves it stopped.
	if _, err := d.Stack.docker(time.Minute, "", "update", "--restart=no", "--", container); err != nil {
		return err
	}
	if _, err := d.Stack.docker(timeout+time.Minute, "", "stop", "-t", strconv.Itoa(int(timeout/time.Second)), "--", container); err != nil {
		return err
	}
	c, found, err := d.Stack.Container(container)
	if err != nil {
		return err
	}
	if !found || c.Running {
		return fmt.Errorf("%s did not stop", container)
	}
	return nil
}

var restartRe = regexp.MustCompile(`^(no|always|unless-stopped|on-failure(:[0-9]{1,6})?)$`)

func (d *Data) Resume(container, restart string) error {
	if !nameRe.MatchString(container) || !restartRe.MatchString(restart) {
		return fmt.Errorf("%q cannot be started again with the restart policy %q", container, restart)
	}
	if _, err := d.Stack.docker(5*time.Minute, "", "start", "--", container); err != nil {
		return err
	}
	_, err := d.Stack.docker(time.Minute, "", "update", "--restart="+restart, "--", container)
	return err
}

// StartPrivate runs one service of the release's resolved configuration,
// less everything that would let it be reached, reach out, or outlive the
// check.
func (d *Data) StartPrivate(p engine.PrivateRun) error {
	if !nameRe.MatchString(p.Service) || !nameRe.MatchString(p.Name) || !nameRe.MatchString(p.Deploy) {
		return fmt.Errorf("bad private container name")
	}
	b, err := d.Stack.Config(p.Dir)
	if err != nil {
		return err
	}
	cfg, err := privateConfig(b, p)
	if err != nil {
		return err
	}
	// From /, so that Compose reads this configuration and no other. The rest
	// of the stack is not in it, which Compose would report as orphans.
	_, err = d.Stack.R.input(10*time.Minute, "/", []string{"COMPOSE_IGNORE_ORPHANS=1"}, cfg, d.Stack.Docker, "compose", "--project-name", "deploy", "--project-directory", p.Dir, "-f", "-",
		"run", "-d", "--no-deps", "--name", p.Name,
		"--label", privateLabel+"="+p.Service, "--label", "vps-scaffold.deploy-id="+p.Deploy, p.Service)
	return err
}

// privateConfig reduces a resolved configuration to one service with no
// network. What it keeps is listed by what it removes: a hardening setting
// this engine does not know still applies.
func privateConfig(b []byte, p engine.PrivateRun) ([]byte, error) {
	var cfg struct {
		Services map[string]map[string]any `json:"services"`
		Volumes  map[string]map[string]any `json:"volumes"`
		Secrets  map[string]any            `json:"secrets"`
		Configs  map[string]any            `json:"configs"`
	}
	if err := json.Unmarshal(b, &cfg); err != nil {
		return nil, fmt.Errorf("compose config: %w", err)
	}
	s := cfg.Services[p.Service]
	if s == nil {
		return nil, fmt.Errorf("the release has no service %s", p.Service)
	}
	for _, k := range []string{"networks", "ports", "expose", "depends_on", "links", "external_links", "extra_hosts", "dns", "dns_search", "dns_opt",
		"container_name", "deploy", "scale", "build", "pull_policy", "profiles", "mac_address", "post_start", "pre_stop", "volumes_from"} {
		delete(s, k)
	}
	s["network_mode"], s["restart"], s["pull_policy"] = "none", "no", "never"
	if !p.Health {
		s["healthcheck"] = map[string]any{"disable": true}
	} else {
		// Docker starts a check only once the last one has ended. The command
		// and the timeout stay the app's own.
		h, _ := s["healthcheck"].(map[string]any)
		if h == nil {
			h = map[string]any{}
		}
		h["interval"], h["start_interval"], h["retries"] = engine.HealthEvery.String(), engine.HealthEvery.String(), p.Retries
		s["healthcheck"] = h
	}
	env, _ := s["environment"].(map[string]any)
	if env == nil {
		env = map[string]any{}
	}
	for k, v := range p.Env {
		env[k] = v
	}
	s["environment"] = env
	vols := map[string]any{}
	mounts, _ := s["volumes"].([]any)
	replaced := map[string]bool{}
	for _, m := range mounts {
		v, _ := m.(map[string]any)
		if v == nil || v["type"] != "volume" {
			continue
		}
		key, _ := v["source"].(string)
		if key == "" {
			return nil, fmt.Errorf("%s has a volume with no name", p.Service)
		}
		name := key
		if n, _ := cfg.Volumes[key]["name"].(string); n != "" {
			name = n
		}
		if dir, ok := p.Replace[name]; ok {
			v["type"], v["source"] = "bind", dir
			delete(v, "volume")
			replaced[name] = true
			continue
		}
		if p.Replace != nil && v["read_only"] != true {
			return nil, fmt.Errorf("the volume %s has no copy to run on", name)
		}
		// It exists already, and this run may not make one.
		vols[key] = map[string]any{"external": true, "name": name}
	}
	for name := range p.Replace {
		if !replaced[name] {
			return nil, fmt.Errorf("%s does not mount the volume %s", p.Service, name)
		}
	}
	out := map[string]any{"services": map[string]any{p.Service: s}, "volumes": vols}
	// Compose refuses an empty value for either.
	if cfg.Secrets != nil {
		out["secrets"] = cfg.Secrets
	}
	if cfg.Configs != nil {
		out["configs"] = cfg.Configs
	}
	return json.Marshal(out)
}

// AskPrivate asks from inside the container's network namespace, which holds
// a loopback device and nothing else.
func (d *Data) AskPrivate(name, port, path string) engine.Probe {
	if !nameRe.MatchString(name) || !regexp.MustCompile(`^[0-9]{1,5}$`).MatchString(port) || !pathRe.MatchString(path) {
		return engine.Probe{Err: fmt.Errorf("bad readiness target")}
	}
	pid, err := d.Stack.Pid(name)
	if err != nil {
		return engine.Probe{Err: err}
	}
	out, err := (&Runner{}).Output(15*time.Second, "/", nil, "/usr/bin/nsenter", "--target", strconv.Itoa(pid), "--net", "--",
		"/usr/bin/curl", "-q", "-sS", "--noproxy", "*", "-m", "5", "-o", "/dev/null", "-D", "-", "-w", "\n%{http_code}", "http://127.0.0.1:"+port+path)
	if err != nil {
		return engine.Probe{Err: err}
	}
	// A PID used again since would have answered for something else.
	if again, err := d.Stack.Pid(name); err != nil || again != pid {
		return engine.Probe{Err: fmt.Errorf("%s changed while it was asked", name)}
	}
	return parseCurl(string(out))
}

// ImageHealth reads the health check built into an image.
func (d *Data) ImageHealth(image string) (plan.Health, error) {
	out, err := d.quiet(time.Minute, "image", "inspect", "--format", "{{json .Config.Healthcheck}}", "--", image)
	if err != nil {
		return plan.Health{}, err
	}
	var h *struct {
		Test                           []string
		Interval, Timeout, StartPeriod time.Duration
		Retries                        int
	}
	if err := json.Unmarshal(out, &h); err != nil {
		return plan.Health{}, fmt.Errorf("docker image inspect %s: unexpected answer", image)
	}
	if h == nil || len(h.Test) == 0 || h.Test[0] == "NONE" {
		return plan.Health{}, nil
	}
	return plan.Health{Test: true, Interval: h.Interval, Timeout: h.Timeout, StartPeriod: h.StartPeriod, Retries: h.Retries}, nil
}

// The most of a private container's output that is kept.
const outputKept = 64 << 10

func (d *Data) KeepOutput(name, service string) (string, error) {
	if !nameRe.MatchString(name) || !nameRe.MatchString(service) {
		return "", fmt.Errorf("bad container name")
	}
	if err := os.MkdirAll(d.Outputs, 0o700); err != nil {
		return "", err
	}
	// The app's stderr is on this stderr.
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	cmd := (&Runner{}).command(ctx, "/", nil, d.Stack.Docker, "logs", "--tail", "200", "--", name)
	b, _ := cmd.CombinedOutput()
	if len(b) > outputKept {
		b = b[len(b)-outputKept:]
	}
	path := filepath.Join(d.Outputs, service+".log")
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return "", err
	}
	return path, os.WriteFile(path, printable(b), 0o600)
}

// printable takes out what could move a terminal's cursor or hide text.
func printable(b []byte) []byte {
	return []byte(strings.Map(func(r rune) rune {
		if r == '\n' || r == '\t' || unicode.IsPrint(r) && r != utf8.RuneError {
			return r
		}
		return -1
	}, string(b)))
}

func (d *Data) ExpireOutput(maxAge time.Duration) error {
	ents, err := os.ReadDir(d.Outputs)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	for _, e := range ents {
		if fi, ierr := e.Info(); ierr == nil && time.Since(fi.ModTime()) >= maxAge {
			if rerr := os.Remove(filepath.Join(d.Outputs, e.Name())); rerr != nil && err == nil {
				err = rerr
			}
		}
	}
	return err
}

// Privates lists the private containers, by the label this engine sets and
// the name it gives.
func (d *Data) Privates() ([]string, error) {
	out, err := d.quiet(time.Minute, "ps", "-a", "--filter", "label="+privateLabel,
		"--filter", "label=com.docker.compose.project=deploy", "--filter", "label=com.docker.compose.oneoff=True",
		"--format", `{{.Names}} {{.Label "`+privateLabel+`"}}`)
	if err != nil {
		return nil, err
	}
	var names []string
	for _, l := range strings.Split(string(out), "\n") {
		if f := strings.Fields(l); len(f) == 2 && f[0] == "deploy-"+f[1]+"-private-check" {
			names = append(names, f[0])
		}
	}
	sort.Strings(names)
	return names, nil
}

// BackupLock takes the lock backup.sh and restore.sh take. The kernel lets it
// go when this process ends, however it ends.
func (d *Data) BackupLock(wait time.Duration) (func(), error) {
	f, err := os.OpenFile(d.Lock, os.O_CREATE|os.O_RDWR|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, err
	}
	deadline := time.Now().Add(wait)
	for {
		err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			return func() { f.Close() }, nil
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) || time.Now().After(deadline) {
			f.Close()
			return nil, fmt.Errorf("the backup lock was not free within %s", wait)
		}
		time.Sleep(2 * time.Second)
	}
}
