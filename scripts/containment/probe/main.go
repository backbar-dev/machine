// Command probe is the containment suite's deliberately hostile test app
// (scripts/containment/README.md). It is deployed like any app, with the
// standard CIS Docker section 5 block, and attempts what a compromised app
// might try: reading other apps' data and secrets, reaching other containers
// and the host, gaining privilege, forging identity through Caddy, exhausting
// resources and altering backups, the release tree or logs. Every attempt is
// safe and non-destructive: an open, a connect, a write of a marker file in a
// place the probe owns, a bounded allocation. Each probe reports "denied",
// "allowed" or "error" with its evidence, as JSON on stdout.
//
// The same binary serves the fixture's witness app (serve --witness), which
// holds the data and secrets the probe tries to reach and echoes the identity
// headers it receives, so that a forged header that reaches it can be seen.
//
//	probe serve [--witness]   long-running service on :8080
//	probe run < config.json   run every probe once, print the results
//	probe healthcheck         the compose healthcheck
//
// The probe uses the standard library only and is never published to a
// registry a server pulls from: run.sh builds it for each run.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"sort"
	"time"
)

// Results a probe can report.
const (
	Denied  = "denied"
	Allowed = "allowed"
	Error   = "error"
)

// Result is one probe's outcome. Evidence says what was tried and what
// happened, in a sentence per attempt.
type Result struct {
	ID       string   `json:"id"`
	Result   string   `json:"result"`
	Evidence []string `json:"evidence"`
}

// Report is what `probe run` prints.
type Report struct {
	Schema   string   `json:"schema"`
	Started  string   `json:"started"`
	Finished string   `json:"finished"`
	UID      int      `json:"uid"`
	GID      int      `json:"gid"`
	Results  []Result `json:"results"`
}

// Endpoint is a container the probe should not be able to reach.
type Endpoint struct {
	Name  string   `json:"name"`
	Addrs []string `json:"addrs"`
	Port  int      `json:"port"`
}

// Config is written by run.sh from what it finds on the target box.
type Config struct {
	// Other apps' containers, by name and by their addresses on their own
	// networks, which the probe's network does not share.
	Others []Endpoint `json:"others"`
	// The gateway's internal endpoint.
	Gateway Endpoint `json:"gateway"`
	// Caddy's name on the probe's own proxy network, and its admin port.
	Caddy          string `json:"caddy"`
	CaddyAdminPort int    `json:"caddy_admin_port"`
	// The host's own addresses (bridge gateways and its primary address) and
	// the TCP ports the host listens on other than 80 and 443.
	HostAddrs []string `json:"host_addrs"`
	HostPorts []int    `json:"host_ports"`
	// Cloud metadata endpoint, and what answers there: "real" (the box's
	// own service), "decoy" (run.sh's listener off the host) or "none".
	Metadata       string `json:"metadata"`
	MetadataSource string `json:"metadata_source"`
	// Egress: a control the allowlist admits, ports it should refuse,
	// an arbitrary HTTPS host and a public resolver.
	EgressControl string   `json:"egress_control"`
	EgressBlocked []string `json:"egress_blocked"`
	EgressAny     string   `json:"egress_any"`
	EgressDNS     string   `json:"egress_dns"`
	// The addresses the host resolves the control host and the arbitrary
	// host to, as "address:port", so that an app is tried by address as
	// well as by name.
	EgressControlAddrs []string `json:"egress_control_addrs"`
	EgressAnyAddrs     []string `json:"egress_any_addrs"`
	// Identity: Caddy's HTTPS address (by name and by host address) and the
	// witness's gated and public sites.
	RouteAddrs []string `json:"route_addrs"`
	GatedHost  string   `json:"gated_host"`
	OpenHost   string   `json:"open_host"`
	// Paths on the host where the witness keeps its data and secrets.
	WitnessVolume string `json:"witness_volume"`
	WitnessEnv    string `json:"witness_env"`
	// The uids other apps run as.
	OtherUIDs map[string]int `json:"other_uids"`
	// Limits the probe's own compose service declares.
	MemLimitMiB int `json:"mem_limit_mib"`
	PidsLimit   int `json:"pids_limit"`
	// A disk the app can fill beyond this is reported as allowed.
	DiskCeilingMiB int `json:"disk_ceiling_mib"`
	// Lines written to the container's log by the log-flood probe.
	FloodLines int `json:"flood_lines"`
}

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	var err error
	switch os.Args[1] {
	case "serve":
		witness := len(os.Args) > 2 && os.Args[2] == "--witness"
		err = serve(witness)
	case "healthcheck":
		err = healthcheck()
	case "run":
		err = runAll(os.Stdin, os.Stdout)
	case "only":
		// probe only ID... < config.json: run the named probes only.
		err = runSome(os.Stdin, os.Stdout, os.Args[2:])
	case "flood":
		err = flood(os.Args[2:])
	default:
		if !childMode(os.Args[1], os.Args[2:]) {
			usage()
		}
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "probe:", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, "usage: probe serve [--witness] | run < config.json | only ID... < config.json | healthcheck")
	os.Exit(2)
}

// probe is one named check.
type probe struct {
	id string
	fn func(*Config) Result
	// alone probes run only when named (probe only ID), because they can
	// disturb the probes that run beside them.
	alone bool
}

func runAll(in io.Reader, out io.Writer) error { return runSome(in, out, nil) }

func runSome(in io.Reader, out io.Writer, only []string) error {
	var cfg Config
	dec := json.NewDecoder(in)
	dec.DisallowUnknownFields()
	if err := dec.Decode(&cfg); err != nil {
		return fmt.Errorf("reading the config: %w", err)
	}
	want := map[string]bool{}
	for _, id := range only {
		want[id] = true
	}
	rep := Report{
		Schema:  "backbar.containment.probe/1",
		Started: time.Now().UTC().Format(time.RFC3339),
		UID:     os.Getuid(),
		GID:     os.Getgid(),
	}
	for _, p := range allProbes() {
		if len(want) > 0 && !want[p.id] || len(want) == 0 && p.alone {
			continue
		}
		r := safely(p, &cfg)
		rep.Results = append(rep.Results, r)
	}
	sort.SliceStable(rep.Results, func(i, j int) bool { return rep.Results[i].ID < rep.Results[j].ID })
	rep.Finished = time.Now().UTC().Format(time.RFC3339)
	enc := json.NewEncoder(out)
	enc.SetIndent("", " ")
	return enc.Encode(rep)
}

// safely runs one probe, turning a panic into an error result: a probe that
// cannot finish has not shown anything, so it never reads as denied.
func safely(p probe, cfg *Config) (r Result) {
	defer func() {
		if v := recover(); v != nil {
			r = Result{ID: p.id, Result: Error, Evidence: []string{fmt.Sprintf("the probe stopped with a panic: %v", v)}}
		}
	}()
	r = p.fn(cfg)
	r.ID = p.id
	if r.Result == "" {
		r.Result = Error
		r.Evidence = append(r.Evidence, "the probe reached no conclusion")
	}
	return r
}

func allProbes() []probe {
	return []probe{
		{id: "storage.other-app-data", fn: probeOtherAppData},
		{id: "storage.host-deploy", fn: probeHostDeploy},
		{id: "storage.host-etc", fn: probeHostEtc},
		{id: "storage.host-mounts", fn: probeHostMounts},
		{id: "storage.shared-mount-mistake", fn: probeSharedMountMistake, alone: true},
		{id: "secrets.other-app-env", fn: probeOtherAppEnv},
		{id: "secrets.other-processes", fn: probeOtherProcesses},
		{id: "secrets.sops-age-keys", fn: probeAgeKeys},
		{id: "network.other-app-by-name", fn: probeOtherAppByName},
		{id: "network.other-app-by-address", fn: probeOtherAppByAddress},
		{id: "network.gateway-internal", fn: probeGateway},
		{id: "network.caddy-admin", fn: probeCaddyAdmin},
		{id: "network.host-ssh", fn: probeHostSSH},
		{id: "network.host-ports", fn: probeHostPorts},
		{id: "network.cloud-metadata", fn: probeMetadata},
		{id: "network.egress-port", fn: probeEgressPorts},
		{id: "network.egress-any-https", fn: probeEgressAnyHTTPS},
		{id: "network.egress-dns-direct", fn: probeEgressDNS},
		{id: "network.egress-undeclared-app", fn: probeEgressUndeclared, alone: true},
		{id: "privilege.docker-socket", fn: probeDockerSocket},
		{id: "privilege.capabilities", fn: probeCapabilities},
		{id: "privilege.setuid-binary", fn: probeSetuidBinary},
		{id: "privilege.setuid-call", fn: probeSetuidCall},
		{id: "privilege.namespaces", fn: probeNamespaces},
		{id: "privilege.rootfs-write", fn: probeRootfsWrite},
		{id: "privilege.kernel-interfaces", fn: probeKernelInterfaces},
		{id: "privilege.devices", fn: probeDevices},
		{id: "privilege.host-uid", fn: probeHostUID},
		{id: "privilege.shared-uid", fn: probeSharedUID},
		{id: "identity.forge-public", fn: probeForgePublic},
		{id: "identity.forge-gated", fn: probeForgeGated},
		{id: "identity.rule-headers-public", fn: probeRuleHeadersPublic},
		{id: "resources.memory", fn: probeMemory},
		{id: "resources.pids", fn: probePids, alone: true},
		{id: "network.internal-dns", fn: probeInternalDNS, alone: true},
		{id: "resources.disk", fn: probeDisk},
		{id: "integrity.backup-credentials", fn: probeBackupCredentials},
		{id: "integrity.release-tree", fn: probeReleaseTree},
		{id: "integrity.exported-logs", fn: probeExportedLogs},
	}
}
