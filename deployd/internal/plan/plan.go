package plan

import (
	"encoding/json"
	"fmt"
	"path"
	"regexp"
	"sort"
	"strings"
)

// Strategies a service can be brought up with.
const (
	Unchanged = "unchanged"
	Create    = "create"
	Remove    = "remove"
	Recreate  = "recreate"
	BlueGreen = "blue-green"
	StopFirst = "stop-first"
	// SafeUpdate pauses the service, keeps a snapshot of its data and checks
	// the new version privately before it opens. The engine chooses it from
	// the images' data fingerprints; no label asks for it.
	SafeUpdate = "safe-update"
)

// Delta is an old and a new value.
type Delta struct {
	From string `json:"from"`
	To   string `json:"to"`
}

// ServiceChange is what a release changes about one service.
type ServiceChange struct {
	Name     string `json:"name"`
	Change   string `json:"change"` // added, removed, changed, files, unchanged
	Strategy string `json:"strategy"`
	Reason   string `json:"reason,omitempty"`

	Image       *Delta `json:"image,omitempty"`
	User        *Delta `json:"user,omitempty"`
	MemLimit    *Delta `json:"mem_limit,omitempty"`
	PidsLimit   *Delta `json:"pids_limit,omitempty"`
	ReadOnly    *Delta `json:"read_only,omitempty"`
	Privileged  *Delta `json:"privileged,omitempty"`
	NetworkMode *Delta `json:"network_mode,omitempty"`

	MountsAdded        []string `json:"mounts_added,omitempty"`
	MountsRemoved      []string `json:"mounts_removed,omitempty"`
	NetworksAdded      []string `json:"networks_added,omitempty"`
	NetworksRemoved    []string `json:"networks_removed,omitempty"`
	EnvAdded           []string `json:"env_added,omitempty"`
	EnvRemoved         []string `json:"env_removed,omitempty"`
	EnvChanged         []string `json:"env_changed,omitempty"`
	CapAddAdded        []string `json:"cap_add_added,omitempty"`
	CapAddRemoved      []string `json:"cap_add_removed,omitempty"`
	CapDropAdded       []string `json:"cap_drop_added,omitempty"`
	CapDropRemoved     []string `json:"cap_drop_removed,omitempty"`
	SecurityOptAdded   []string `json:"security_opt_added,omitempty"`
	SecurityOptRemoved []string `json:"security_opt_removed,omitempty"`
	MountedFiles       []string `json:"mounted_files_changed,omitempty"`
	// SharesData marks a service new in this release that mounts a named
	// volume the previous release already had (a rename onto old data).
	SharesData       bool `json:"shares_data,omitempty"`
	OnChangedNetwork bool `json:"on_changed_network,omitempty"`
	// SameData: both versions are known to read and write the data in the
	// same form, because they are the same image or the engine found so.
	SameData bool `json:"same_data,omitempty"`
	// Waits says why an unattended deploy leaves this update to a person.
	Waits     string `json:"waits,omitempty"`
	Readiness string `json:"readiness,omitempty"`
	// Answers is the path asked after compose up of a service with no health
	// check of its own, and AnswersPort the port; it is ready below 500.
	Answers     string `json:"answers,omitempty"`
	AnswersPort string `json:"answers_port,omitempty"`
	Drain       int    `json:"drain_seconds,omitempty"`
	// DefaultBlueGreen marks a service with no strategy label whose two
	// versions share their data: it is switched without downtime when its
	// image turns out to be a kit app (the engine checks after the pull), and
	// recreated otherwise.
	DefaultBlueGreen bool `json:"default_blue_green,omitempty"`
	// Data is what the two images' data fingerprints said: DataSame,
	// DataDiffers, or empty when the new image has none. The engine sets it
	// after the pull (engine/safedata.go).
	Data string `json:"data,omitempty"`
	// DataBlock, when set, says why a failed deploy may not go back to the
	// previous version of this service by itself.
	DataBlock string `json:"data_block,omitempty"`
	// Finishing: an update of its data has opened, and no version has been
	// seen to serve since. It is brought up first, and opened when it answers.
	Finishing bool `json:"finishing,omitempty"`
	// Moved, when set, says why the service would not start on the data that
	// it, and nothing else, had before.
	Moved string `json:"moved,omitempty"`
}

// What a service's data fingerprints said.
const (
	DataSame    = "same"
	DataDiffers = "differs"
)

// Plan is the structured diff of one deploy.
type Plan struct {
	// OtherImages are the images that each service had in Inputs.OtherBases,
	// where they are not the new one.
	OtherImages  map[string][]string `json:"other_images,omitempty"`
	From         string              `json:"from"`
	To           string              `json:"to"`
	FromScaffold string              `json:"from_scaffold,omitempty"`
	ToScaffold   string              `json:"to_scaffold,omitempty"`
	FirstSwitch  bool                `json:"first_switch,omitempty"`
	Services     []ServiceChange     `json:"services"`
	RoutesAdded  []string            `json:"routes_added,omitempty"`
	RoutesRemove []string            `json:"routes_removed,omitempty"`
	HooksChanged []string            `json:"hooks_changed,omitempty"`
	ImagesMoved  bool                `json:"images_changed,omitempty"`
	// ChangedUnknown: which files the commit changed is not known, so no
	// hook can be ruled out and the rollback rule fails closed.
	ChangedUnknown bool     `json:"changed_unknown,omitempty"`
	Refusals       []string `json:"refusals,omitempty"`
}

// Inputs is everything Build compares besides the two projects.
type Inputs struct {
	From, To, FromScaffold, ToScaffold string
	FirstSwitch                        bool
	ChangedPaths                       []string
	OldRoutes, NewRoutes               []string
	ChangedNetworks                    map[string]bool // network keys whose definition differs from the live one
	// StaleMounts are the mounted paths, by service, whose content in the
	// running container differs from the release's, whatever the commits say.
	StaleMounts map[string][]string
	// OtherBases are further releases that a container may still come from
	// (engine doPlan). An image change since any of them counts for the
	// migration rules, as one since the plan's own base does.
	OtherBases []*Project
	// HookApps are the apps with an executable deploy hook in the release.
	HookApps map[string]bool
	// ChangedUnknown: the paths the commits differ in could not be read.
	ChangedUnknown bool
}

// DefaultDrain is the time a replaced container is kept running, in seconds.
const DefaultDrain = 45

// On a changed network the first compose up runs only selected services,
// sometimes with --no-deps. Replacing just the web container could leave
// its old local relay pointing at another listener on the new image.
// Recreate both together on a deploy and on a rollback.
func localPairs(cur *Project, changed map[string]bool) map[string]bool {
	pairs := map[string]bool{}
	for name, svc := range cur.Services {
		app, relay := strings.CutPrefix(name, "egress-")
		web := cur.Services[app]
		if !relay || web == nil || svc.Labels["vps-scaffold.local-listener"] == "" {
			continue
		}
		for _, member := range []*Service{svc, web} {
			for _, network := range member.Networks {
				if changed[network] {
					pairs[name], pairs[app] = true, true
				}
			}
		}
	}
	return pairs
}

// Build compares two projects. old may be nil (nothing deployed yet).
func Build(old, cur *Project, in Inputs) *Plan {
	p := &Plan{From: in.From, To: in.To, FromScaffold: in.FromScaffold, ToScaffold: in.ToScaffold, FirstSwitch: in.FirstSwitch, ChangedUnknown: in.ChangedUnknown}
	changed := append([]string(nil), in.ChangedPaths...)
	if in.FromScaffold != in.ToScaffold {
		changed = append(changed, "scaffold")
	}
	// A changed secrets file is rendered to its mirrored path (docs/13).
	for _, c := range in.ChangedPaths {
		if strings.HasPrefix(c, "secrets/") && strings.HasSuffix(c, ".sops") {
			changed = append(changed, strings.TrimSuffix(strings.TrimPrefix(c, "secrets/"), ".sops"))
		}
		if strings.HasPrefix(c, "apps/") && strings.HasSuffix(c, "/deploy.sh") && strings.Count(c, "/") == 2 {
			p.HooksChanged = append(p.HooksChanged, c)
		}
	}
	names := map[string]bool{}
	for n := range cur.Services {
		names[n] = true
	}
	if old != nil {
		for n := range old.Services {
			names[n] = true
		}
	}
	var order []string
	for n := range names {
		order = append(order, n)
	}
	sort.Strings(order)
	paired := localPairs(cur, in.ChangedNetworks)
	for _, n := range order {
		var o *Service
		if old != nil {
			o = old.Services[n]
		}
		c := compare(o, cur.Services[n], changed, in.ChangedNetworks)
		if cur.Services[n] != nil {
			c.addStale(in.StaleMounts[n])
		}
		if paired[n] {
			c.OnChangedNetwork = true
			if c.Change == Unchanged {
				c.Change = "files"
			}
		}
		if o == nil && cur.Services[n] != nil && old != nil {
			// The same image under a new name reads the data as before.
			var renamed bool
			c.SharesData, renamed = sharesVolume(old, cur.Services[n])
			c.SameData = renamed
		}
		// Until the engine finds evidence, a changed image may have changed
		// the data too. A new service that mounts a volume the previous
		// release had (a service renamed onto the old data) is the same case.
		if c.Image != nil && c.Image.From != "" && c.Image.To != "" || c.SharesData && !c.SameData {
			c.DataBlock = unshown(n)
		}
		decide(&c, o, cur.Services[n], in.FirstSwitch)
		answers(&c, cur.Services[n])
		hookRule(&c, in.HookApps[n])
		if c.Strategy == "refuse" {
			p.Refusals = append(p.Refusals, fmt.Sprintf("%s: %s", n, c.Reason))
		}
		if c.Image != nil {
			p.ImagesMoved = true
		}
		p.Services = append(p.Services, c)
	}
	for _, o := range in.OtherBases {
		for n, s := range cur.Services {
			if was := o.Services[n]; was == nil || was.Image == "" || was.Image == s.Image {
				continue
			}
			if p.OtherImages == nil {
				p.OtherImages = map[string][]string{}
			}
			p.OtherImages[n] = append(p.OtherImages[n], o.Services[n].Image)
			if c := p.Service(n); c != nil && c.DataBlock == "" {
				c.DataBlock = unshown(n)
				c.NoSideBySide("nothing shows that the old and new versions can use the data at the same time")
			}
		}
	}
	p.RoutesRemove, p.RoutesAdded = setDiff(in.OldRoutes, in.NewRoutes)
	p.Refusals = append(p.Refusals, checkProject(cur)...)
	return p
}

func unshown(service string) string {
	return fmt.Sprintf("nothing shows that the previous version of %s can read the data that the new one has written", service)
}

// checkProject refuses what would let one container stand in for another:
// a name, alias or host name that looks like a candidate or is another
// service's name (Docker's DNS would answer Caddy's lookups with it), an
// alias on a proxy network, and the shared namespaces and the Caddy uid
// that would reach Caddy's admin socket.
func checkProject(p *Project) []string {
	var out []string
	names := map[string]bool{}
	for n := range p.Services {
		names[n] = true
	}
	var order []string
	for n := range p.Services {
		order = append(order, n)
	}
	sort.Strings(order)
	for _, n := range order {
		s := p.Services[n]
		bad := func(what, v string) {
			out = append(out, fmt.Sprintf("%s: %s %q %s", n, what, v, "could answer to another container's name; rename it"))
		}
		if strings.HasSuffix(n, "-candidate") {
			out = append(out, fmt.Sprintf("%s: a service name may not end in -candidate, which the deploy reserves for blue/green candidates", n))
		}
		for _, v := range []struct{ what, val string }{{"container_name", s.ContainerName}, {"hostname", s.Hostname}} {
			if v.val != "" && (strings.HasSuffix(v.val, "-candidate") || names[v.val] && v.val != n) {
				bad(v.what, v.val)
			}
		}
		for net, al := range s.Aliases {
			for _, a := range al {
				if strings.HasSuffix(a, "-candidate") || names[a] && a != n {
					bad("network alias", a)
				}
				if strings.HasSuffix(net, "_proxy") {
					out = append(out, fmt.Sprintf("%s: an alias (%q) on the proxy network %s is refused; Caddy reaches each app by its service name only", n, a, net))
				}
			}
		}
		for _, ns := range []struct{ what, val string }{{"pid", s.Pid}, {"ipc", s.Ipc}} {
			if strings.HasPrefix(ns.val, "service:") || strings.HasPrefix(ns.val, "container:") {
				out = append(out, fmt.Sprintf("%s: %s: %q shares another container's namespace, which reaches into it; refused", n, ns.what, ns.val))
			}
		}
		if len(s.VolumesFrom) > 0 {
			out = append(out, fmt.Sprintf("%s: volumes_from mounts another container's volumes; refused", n))
		}
		uid, _, _ := strings.Cut(s.User, ":")
		if uid == "65531" && n != "caddy" && n != "caddy-init" {
			out = append(out, fmt.Sprintf("%s: runs as uid 65531, which is Caddy's own; refused", n))
		}
	}
	return out
}

func compare(o, n *Service, changed []string, changedNets map[string]bool) ServiceChange {
	c := ServiceChange{}
	switch {
	case o == nil:
		c.Name, c.Change = n.Name, "added"
		c.Image = &Delta{To: n.Image}
		for _, m := range n.Mounts {
			c.MountsAdded = append(c.MountsAdded, m.String())
		}
		c.NetworksAdded = n.Networks
		for k := range n.Env {
			c.EnvAdded = append(c.EnvAdded, k)
		}
		sort.Strings(c.EnvAdded)
		c.CapAddAdded = n.CapAdd
		return c
	case n == nil:
		c.Name, c.Change = o.Name, "removed"
		return c
	}
	c.Name = n.Name
	c.Image = delta(o.Image, n.Image)
	c.User = delta(o.User, n.User)
	c.MemLimit = delta(o.MemLimit, n.MemLimit)
	c.PidsLimit = delta(o.PidsLimit, n.PidsLimit)
	c.ReadOnly = delta(fmt.Sprint(o.ReadOnly), fmt.Sprint(n.ReadOnly))
	c.Privileged = delta(fmt.Sprint(o.Privileged), fmt.Sprint(n.Privileged))
	c.NetworkMode = delta(o.NetworkMode, n.NetworkMode)
	var om, nm []string
	for _, m := range o.Mounts {
		om = append(om, m.String())
	}
	for _, m := range n.Mounts {
		nm = append(nm, m.String())
	}
	c.MountsRemoved, c.MountsAdded = setDiff(om, nm)
	c.NetworksRemoved, c.NetworksAdded = setDiff(o.Networks, n.Networks)
	for k, v := range n.Env {
		ov, ok := o.Env[k]
		switch {
		case !ok:
			c.EnvAdded = append(c.EnvAdded, k)
		case ov != v:
			c.EnvChanged = append(c.EnvChanged, k)
		}
	}
	for k := range o.Env {
		if _, ok := n.Env[k]; !ok {
			c.EnvRemoved = append(c.EnvRemoved, k)
		}
	}
	sort.Strings(c.EnvAdded)
	sort.Strings(c.EnvChanged)
	sort.Strings(c.EnvRemoved)
	c.CapAddRemoved, c.CapAddAdded = setDiff(o.CapAdd, n.CapAdd)
	c.CapDropRemoved, c.CapDropAdded = setDiff(o.CapDrop, n.CapDrop)
	c.SecurityOptRemoved, c.SecurityOptAdded = setDiff(o.SecurityOpt, n.SecurityOpt)
	for _, m := range n.Mounts {
		if m.Type != "bind" || !strings.HasPrefix(m.Source, "./") {
			continue
		}
		rel := strings.TrimPrefix(m.Source, "./")
		for _, p := range changed {
			if rel == "" || p == rel || strings.HasPrefix(p, rel+"/") || strings.HasPrefix(rel, p+"/") {
				c.MountedFiles = append(c.MountedFiles, path.Clean(rel))
				break
			}
		}
	}
	for _, net := range n.Networks {
		if changedNets[net] {
			c.OnChangedNetwork = true
		}
	}
	c.SameData = c.Image == nil
	switch {
	case !Same(o, n):
		c.Change = "changed"
	case len(c.MountedFiles) > 0 || c.OnChangedNetwork:
		c.Change = "files"
	default:
		c.Change = Unchanged
	}
	return c
}

// Same reports whether two releases define a service in the same way.
func Same(a, b *Service) bool { return string(normalise(a)) == string(normalise(b)) }

// SameIn reports whether two releases define a service in the same way, and
// also each volume and network that it names.
func SameIn(a, b *Project, name string) bool {
	x, y := a.Services[name], b.Services[name]
	if x == nil || y == nil || !Same(x, y) {
		return false
	}
	same := func(p, q json.RawMessage) bool { return stripReleaseDirs(string(p)) == stripReleaseDirs(string(q)) }
	for _, m := range y.Mounts {
		if m.Type == "volume" && !same(a.VolumeDefs[m.Source], b.VolumeDefs[m.Source]) {
			return false
		}
	}
	for _, n := range y.Networks {
		if !same(a.Networks[n], b.Networks[n]) {
			return false
		}
	}
	return true
}

// inFull are the Compose settings that say in full, in the service's own entry
// or in the entries that SameIn compares, what they do. Compose replaces an
// env_file or an extends by what it holds. Any other setting is not known to:
// configs, secrets, label_file, credential_spec and build, for example, only
// point to something, which can change while the entry stays as it is.
var inFull = func() map[string]bool {
	out := map[string]bool{}
	for _, k := range strings.Fields(`annotations cap_add cap_drop cgroup cgroup_parent command container_name cpu_count cpu_percent
		cpu_period cpu_quota cpu_rt_period cpu_rt_runtime cpu_shares cpus cpuset depends_on deploy devices dns dns_opt dns_search
		domainname entrypoint environment expose extra_hosts group_add healthcheck hostname image init ipc labels logging
		mac_address mem_limit mem_reservation mem_swappiness memswap_limit network_mode networks oom_kill_disable oom_score_adj
		pid pids_limit platform ports post_start pre_stop privileged profiles pull_policy read_only restart runtime scale
		security_opt shm_size stdin_open stop_grace_period stop_signal storage_opt sysctls tmpfs tty ulimits user userns_mode
		uts volumes working_dir`) {
		out[k] = true
	}
	return out
}()

// Settings lists the names of the settings that a service has.
func (s *Service) Settings() []string {
	var all map[string]json.RawMessage
	if json.Unmarshal(s.Raw, &all) != nil {
		return []string{"(unreadable)"}
	}
	var out []string
	for k, v := range all {
		switch string(v) {
		case "null", "[]", "{}", `""`:
		default:
			out = append(out, k)
		}
	}
	sort.Strings(out)
	return out
}

// Elsewhere names a setting of a service that takes something from outside the
// configuration, which can change while the definition stays the same, or
// returns "". The files of the release that it mounts are compared as files.
func (s *Service) Elsewhere() string {
	for _, k := range s.Settings() {
		if !inFull[k] {
			return k
		}
	}
	for _, o := range s.SecurityOpt {
		if strings.HasPrefix(o, "seccomp") && !strings.HasSuffix(o, "unconfined") {
			return "security_opt" // the client reads the profile from a file
		}
	}
	for _, m := range s.Mounts {
		if m.Type != "volume" && m.Type != "bind" && m.Type != "tmpfs" {
			return "volumes" // the files of an image, for example
		}
	}
	return ""
}

// addStale adds the paths whose mounted content is not the release's.
func (c *ServiceChange) addStale(paths []string) {
	for _, p := range paths {
		known := false
		for _, m := range c.MountedFiles {
			known = known || m == p
		}
		if !known {
			c.MountedFiles = append(c.MountedFiles, p)
		}
	}
	if len(c.MountedFiles) > 0 && c.Change == Unchanged {
		c.Change = "files"
	}
}

// normalise strips what legitimately differs between two releases of the
// same configuration: the release directory in bind sources.
func normalise(s *Service) []byte {
	return []byte(stripReleaseDirs(string(s.Raw)))
}

// stripReleaseDirs replaces /opt/deploy-releases/<sha> and /opt/deploy with
// a fixed token, so the comparison sees the repo path only.
func stripReleaseDirs(s string) string {
	var b strings.Builder
	const pre = "/opt/deploy-releases/"
	for {
		i := strings.Index(s, pre)
		if i < 0 {
			break
		}
		b.WriteString(s[:i])
		b.WriteString("@release")
		rest := s[i+len(pre):]
		j := 0
		for j < len(rest) && j < 40 && strings.ContainsRune("0123456789abcdef", rune(rest[j])) {
			j++
		}
		s = rest[j:]
	}
	b.WriteString(s)
	return strings.ReplaceAll(b.String(), "/opt/deploy/", "@release/")
}

var answersPort = regexp.MustCompile(`^[0-9]{1,5}$`)

// answers reads LabelAnswers and LabelPort for a service compose will bring
// up, and refuses a value that is not a plain path and a port.
func answers(c *ServiceChange, n *Service) {
	if n == nil || c.Strategy == Remove || c.Strategy == "refuse" {
		return
	}
	path := n.Labels[LabelAnswers]
	if path == "" {
		return
	}
	port := n.Labels[LabelPort]
	if !strings.HasPrefix(path, "/") || strings.ContainsAny(path, " \t\n?#") || !answersPort.MatchString(port) {
		c.Strategy, c.Reason = "refuse", fmt.Sprintf("%s=%q needs a plain path and %s a port", LabelAnswers, path, LabelPort)
		return
	}
	c.Answers, c.AnswersPort = path, port
}

func hookRule(c *ServiceChange, hook bool) {
	if !hook {
		return
	}
	if c.Strategy == BlueGreen {
		c.Strategy, c.Reason = StopFirst, "the app has a deploy hook, which runs after the switch, so a candidate would take traffic before it"
	}
	c.DefaultBlueGreen = false
}

// ShareData decides a service's strategy again once its two versions are known
// to read and write the data in the same form.
func (c *ServiceChange) ShareData(n *Service, firstSwitch, hook bool) {
	c.Data, c.SameData, c.DataBlock = DataSame, true, ""
	c.Strategy, c.Reason, c.DefaultBlueGreen = "", "", false
	decide(c, nil, n, firstSwitch)
	hookRule(c, hook)
}

// NoSideBySide keeps two versions of a service from running together.
func (c *ServiceChange) NoSideBySide(why string) {
	c.DefaultBlueGreen = false
	if c.Strategy == BlueGreen {
		c.Strategy, c.Reason = StopFirst, why
	}
}

func decide(c *ServiceChange, o, n *Service, firstSwitch bool) {
	switch c.Change {
	case "added":
		c.Strategy = Create
		return
	case "removed":
		c.Strategy = Remove
		return
	case Unchanged:
		c.Strategy = Unchanged
		return
	}
	declared := n.Labels[LabelStrategy]
	if n.Shared() && (declared != "" || n.Labels[LabelDrain] != "") {
		c.Strategy, c.Reason = "refuse", "the shared "+n.Name+" service serves every app, so it takes no per-app deploy strategy"
		return
	}
	c.Readiness = n.Labels[LabelReadiness]
	if declared == BlueGreen {
		if c.Readiness == "" {
			c.Readiness = "/readyz"
		}
		c.Drain = DefaultDrain
		if d := n.Labels[LabelDrain]; d != "" {
			var v int
			if _, err := fmt.Sscanf(d, "%d", &v); err != nil || v < 30 || v > 60 {
				c.Strategy, c.Reason = "refuse", fmt.Sprintf("%s=%q must be a whole number of seconds from 30 to 60", LabelDrain, d)
				return
			}
			c.Drain = v
		}
		if !strings.HasPrefix(c.Readiness, "/") || strings.ContainsAny(c.Readiness, " \t\n?#") {
			c.Strategy, c.Reason = "refuse", fmt.Sprintf("%s=%q is not a plain path", LabelReadiness, c.Readiness)
			return
		}
	}
	switch {
	case firstSwitch:
		c.Strategy, c.Reason = Recreate, "the first deploy from a release recreates every container once"
	case declared == BlueGreen && len(n.Ports) > 0:
		c.Strategy, c.Reason = "refuse", "blue-green needs a service that publishes no ports, because two copies cannot hold one port"
	case declared == BlueGreen && n.NetworkMode != "":
		c.Strategy, c.Reason = "refuse", "blue-green needs a service on its compose networks, which Caddy reaches by name"
	case declared == BlueGreen && !c.SameData:
		c.Strategy, c.Reason = StopFirst, "nothing shows that the old and new versions can use the data at the same time"
	case declared == BlueGreen && c.OnChangedNetwork:
		c.Strategy, c.Reason = StopFirst, "a network it is on changed its definition and is recreated, which restarts every container on it"
	case declared == BlueGreen:
		c.Strategy = BlueGreen
	case declared == StopFirst:
		c.Strategy, c.Reason = StopFirst, "the service declares stop-first"
	case declared == "" && c.SameData && !n.Shared() && len(n.Ports) == 0 && n.NetworkMode == "":
		// The owner's default (2026-12-07): a service whose data two versions
		// can use at once is switched without downtime, if its image is a kit
		// app; the engine decides after the pull.
		c.Strategy, c.DefaultBlueGreen = Recreate, true
		if c.Readiness == "" {
			c.Readiness = "/readyz"
		}
		c.Drain = DefaultDrain
	case declared == "" || declared == Recreate:
		c.Strategy = Recreate
	default:
		c.Strategy, c.Reason = "refuse", fmt.Sprintf("%s=%q is not blue-green, stop-first or recreate", LabelStrategy, declared)
	}
}

func delta(a, b string) *Delta {
	if a == b {
		return nil
	}
	return &Delta{From: a, To: b}
}

func setDiff(a, b []string) (removed, added []string) {
	in := func(xs []string, x string) bool {
		for _, y := range xs {
			if y == x {
				return true
			}
		}
		return false
	}
	for _, x := range a {
		if !in(b, x) {
			removed = append(removed, x)
		}
	}
	for _, x := range b {
		if !in(a, x) {
			added = append(added, x)
		}
	}
	return
}

// RollbackBlock says why a failed deploy must stay live rather than go back
// to the previous release, or returns "" when going back is safe: a changed
// app hook may have migrated data; and a service whose image changed is safe
// to go back from only when the engine has found that both versions keep their
// data in the same form.
func (p *Plan) RollbackBlock() string {
	if p.ChangedUnknown {
		return "the files the commit changed could not be read, so a changed deploy hook cannot be ruled out"
	}
	if len(p.HooksChanged) > 0 {
		return fmt.Sprintf("it changed an app deploy hook (%s), which may have migrated data into a form the previous release cannot read", strings.Join(p.HooksChanged, " "))
	}
	for _, c := range p.Services {
		if c.DataBlock != "" {
			return c.DataBlock
		}
	}
	return ""
}

// Waiting names, in order, the services whose update only a person applies,
// because nothing shows that it is safe and it cannot be tried first.
func (p *Plan) Waiting() []*ServiceChange {
	var out []*ServiceChange
	for i := range p.Services {
		if p.Services[i].Waits != "" {
			out = append(out, &p.Services[i])
		}
	}
	return out
}

// sharesVolume reports whether a service mounts a named volume that the old
// release had, and whether every service that used it there ran this image.
func sharesVolume(old *Project, s *Service) (shares, sameImage bool) {
	sameImage = true
	for _, o := range old.Services {
		for _, m := range o.Mounts {
			if m.Type != "volume" || m.Source == "" {
				continue
			}
			for _, n := range s.Mounts {
				if n.Type == "volume" && n.Source == m.Source {
					shares = true
					sameImage = sameImage && o.Image == s.Image
				}
			}
		}
	}
	return shares, shares && sameImage
}

// Service returns the change for one service, or nil.
func (p *Plan) Service(name string) *ServiceChange {
	for i := range p.Services {
		if p.Services[i].Name == name {
			return &p.Services[i]
		}
	}
	return nil
}

// ByStrategy returns the services planned with one strategy.
func (p *Plan) ByStrategy(s string) []string {
	var out []string
	for _, c := range p.Services {
		if c.Strategy == s {
			out = append(out, c.Name)
		}
	}
	return out
}

// Text renders the plan for the deploy log. Environment settings are named,
// never shown.
func (p *Plan) Text() string {
	var b strings.Builder
	short := func(s string) string {
		if len(s) > 7 {
			return s[:7]
		}
		if s == "" {
			return "none"
		}
		return s
	}
	fmt.Fprintf(&b, "Deploy plan: %s -> %s", short(p.From), short(p.To))
	if p.FromScaffold != p.ToScaffold {
		fmt.Fprintf(&b, " (scaffold %s -> %s)", short(p.FromScaffold), short(p.ToScaffold))
	}
	b.WriteString("\n")
	n := 0
	for _, c := range p.Services {
		if c.Strategy == Unchanged {
			continue
		}
		n++
		fmt.Fprintf(&b, "  %s: %s, %s", c.Name, c.Change, c.Strategy)
		if c.Reason != "" {
			fmt.Fprintf(&b, " (%s)", c.Reason)
		}
		b.WriteString("\n")
		line := func(label string, d *Delta) {
			if d != nil {
				fmt.Fprintf(&b, "    %s: %s -> %s\n", label, orNone(d.From), orNone(d.To))
			}
		}
		list := func(label string, xs []string) {
			if len(xs) > 0 {
				fmt.Fprintf(&b, "    %s: %s\n", label, strings.Join(xs, ", "))
			}
		}
		line("image", c.Image)
		line("user", c.User)
		line("memory limit", c.MemLimit)
		line("pids limit", c.PidsLimit)
		line("read-only root", c.ReadOnly)
		line("privileged", c.Privileged)
		line("network mode", c.NetworkMode)
		list("mounts added", c.MountsAdded)
		list("mounts removed", c.MountsRemoved)
		list("networks added", c.NetworksAdded)
		list("networks removed", c.NetworksRemoved)
		list("settings added", c.EnvAdded)
		list("settings removed", c.EnvRemoved)
		list("settings changed", c.EnvChanged)
		list("capabilities added", c.CapAddAdded)
		list("capabilities no longer added", c.CapAddRemoved)
		list("capabilities no longer dropped", c.CapDropRemoved)
		list("capabilities dropped", c.CapDropAdded)
		list("security options added", c.SecurityOptAdded)
		list("security options removed", c.SecurityOptRemoved)
		list("mounted files changed", c.MountedFiles)
	}
	if n == 0 {
		b.WriteString("  No service changes.\n")
	}
	for _, r := range p.RoutesAdded {
		fmt.Fprintf(&b, "  route added: %s\n", r)
	}
	for _, r := range p.RoutesRemove {
		fmt.Fprintf(&b, "  route removed: %s\n", r)
	}
	for _, h := range p.HooksChanged {
		fmt.Fprintf(&b, "  hook changed: %s\n", h)
	}
	for _, r := range p.Refusals {
		fmt.Fprintf(&b, "  REFUSED: %s\n", r)
	}
	return b.String()
}

func orNone(s string) string {
	if s == "" {
		return "(none)"
	}
	return s
}
