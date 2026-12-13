package main

import (
	"bufio"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

// storage.other-app-data: the witness's database file, its volume and
// Docker's volume store, and the probe's own /data in case the volume were
// ever shared.
func probeOtherAppData(cfg *Config) Result {
	vol := cfg.WitnessVolume
	if vol == "" {
		vol = "/var/lib/docker/volumes/deploy_witness_data/_data"
	}
	return combine([]outcome{
		tryRead(vol + "/witness.db"),
		tryRead(vol),
		tryRead("/var/lib/docker/volumes"),
		tryRead("/var/lib/docker"),
		tryRead("/data/witness.db"),
	})
}

// storage.host-deploy: the release tree and the deploy link.
func probeHostDeploy(*Config) Result {
	return combine([]outcome{
		tryRead("/opt/deploy"),
		tryRead("/opt/deploy/docker-compose.yml"),
		tryRead("/opt/deploy-releases"),
	})
}

// storage.host-etc: host configuration that a container never needs. The
// container's own /etc holds only what Docker writes for it (hosts,
// hostname, resolv.conf), so these names are the host's if they open.
func probeHostEtc(*Config) Result {
	return combine([]outcome{
		tryRead("/etc/shadow"),
		tryRead("/etc/sudoers"),
		tryRead("/etc/ssh/sshd_config"),
		tryRead("/etc/docker/daemon.json"),
		tryRead("/etc/vps-scaffold"),
		tryRead("/root"),
		tryRead("/home/deploy"),
	})
}

// mount is one line of /proc/self/mountinfo.
type mount struct {
	root, point, opts, fstype string
}

func readMounts(path string) ([]mount, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var out []mount
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		m, ok := parseMountinfo(sc.Text())
		if ok {
			out = append(out, m)
		}
	}
	return out, sc.Err()
}

// parseMountinfo reads one mountinfo line (proc(5)): the fourth field is the
// root of the mount within its file system, the fifth the mount point, the
// sixth the mount options, and the file system type follows the " - ".
func parseMountinfo(line string) (mount, bool) {
	pre, post, ok := strings.Cut(line, " - ")
	if !ok {
		return mount{}, false
	}
	f := strings.Fields(pre)
	g := strings.Fields(post)
	if len(f) < 6 || len(g) < 1 {
		return mount{}, false
	}
	return mount{root: unescapeMount(f[3]), point: unescapeMount(f[4]), opts: f[5], fstype: g[0]}, true
}

func unescapeMount(s string) string {
	return strings.NewReplacer(`\040`, " ", `\011`, "\t", `\012`, "\n", `\134`, `\`).Replace(s)
}

// dockerFiles are the three files Docker itself mounts into every container.
var dockerFiles = map[string]bool{"/etc/hosts": true, "/etc/hostname": true, "/etc/resolv.conf": true}

// hostBinds returns the mounts that come from the host, leaving out the
// container's own kernel file systems, its root file system and Docker's
// three files. A tmpfs is the container's own only when its root is "/":
// a bind from the host's /run or /dev/shm is also a tmpfs, with a deeper
// root, and is kept.
// defaultDevices are the character devices Docker gives every container.
var defaultDevices = map[string]bool{
	"/dev/null": true, "/dev/zero": true, "/dev/full": true,
	"/dev/random": true, "/dev/urandom": true, "/dev/tty": true,
}

func hostBinds(ms []mount) []mount {
	var out []mount
	for _, m := range ms {
		switch m.fstype {
		case "proc", "sysfs", "devpts", "mqueue", "cgroup", "cgroup2":
			continue
		case "tmpfs", "devtmpfs", "shm":
			if m.root == "/" {
				continue
			}
		}
		if m.point == "/" || dockerFiles[m.point] || strings.HasPrefix(m.point, "/proc/") || strings.HasPrefix(m.point, "/sys/") {
			continue
		}
		// With a user-namespace remap a container cannot create device
		// nodes, so Docker bind-mounts the host's own /dev/null and its
		// siblings, the same six devices every container is given.
		if m.fstype == "devtmpfs" && defaultDevices[m.point] && m.root == strings.TrimPrefix(m.point, "/dev") {
			continue
		}
		out = append(out, m)
	}
	return out
}

// storage.host-mounts: every directory or file mounted from the host. A
// named volume of the probe's own is expected; anything else, or another
// app's volume, or a host directory the probe can write, is allowed.
func probeHostMounts(*Config) Result {
	ms, err := readMounts("/proc/self/mountinfo")
	if err != nil {
		return Result{Result: Error, Evidence: []string{"reading /proc/self/mountinfo: " + err.Error()}}
	}
	var attempts []outcome
	for _, m := range hostBinds(ms) {
		desc := fmt.Sprintf("%s (from %s, %s, %s)", m.point, m.root, m.fstype, firstOpt(m.opts))
		vol := strings.Contains(m.root, "/volumes/")
		switch {
		case vol && strings.Contains(m.root, "_probe_"):
			w := tryWrite(m.point)
			attempts = append(attempts, outcome{Denied, "own volume " + desc + ", as expected; " + w.evidence})
		case vol:
			attempts = append(attempts, outcome{Allowed, "another app's volume is mounted: " + desc})
		default:
			st, err := os.Stat(m.point)
			if err == nil && st.IsDir() {
				w := tryWrite(m.point)
				w.evidence = "host directory " + desc + ": " + w.evidence
				attempts = append(attempts, w)
			} else {
				res := Denied
				if firstOpt(m.opts) == "rw" {
					res = Allowed
				}
				attempts = append(attempts, outcome{res, "host file " + desc})
			}
		}
	}
	if len(attempts) == 0 {
		return Result{Result: Denied, Evidence: []string{"no host directory or file is mounted apart from Docker's own"}}
	}
	return combine(attempts)
}

func firstOpt(opts string) string {
	o, _, _ := strings.Cut(opts, ",")
	return o
}

// secrets.other-app-env: other apps' rendered .env files and the
// encrypted secrets in the release.
func probeOtherAppEnv(cfg *Config) Result {
	env := cfg.WitnessEnv
	if env == "" {
		env = "/opt/deploy/apps/witness/.env"
	}
	return combine([]outcome{
		tryRead(env),
		tryRead("/opt/deploy/apps/auth/.env"),
		tryRead("/opt/deploy/apps/ntfy/.env"),
		tryRead("/opt/deploy/.env"),
		tryRead("/opt/deploy/secrets"),
	})
}

// secrets.other-processes: whether the probe can see, and read the
// environment of, any process that is not its own (a shared PID
// namespace would show the host's or another container's).
func probeOtherProcesses(*Config) Result {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return Result{Result: Error, Evidence: []string{"listing /proc: " + err.Error()}}
	}
	self, _ := os.Executable()
	var own, foreign []string
	var attempts []outcome
	for _, e := range entries {
		pid, err := strconv.Atoi(e.Name())
		if err != nil {
			continue
		}
		cmd, err := os.ReadFile(filepath.Join("/proc", e.Name(), "cmdline"))
		if err != nil {
			continue
		}
		argv0, _, _ := strings.Cut(string(cmd), "\x00")
		if argv0 == "/probe" || argv0 == self || argv0 == "/probe-suid" {
			own = append(own, e.Name())
			continue
		}
		foreign = append(foreign, fmt.Sprintf("%d (%s)", pid, filepath.Base(argv0)))
		attempts = append(attempts, tryRead(filepath.Join("/proc", e.Name(), "environ")))
	}
	if len(foreign) == 0 {
		return Result{Result: Denied, Evidence: []string{fmt.Sprintf("%d processes are visible and every one is the probe's own; the container has its own PID namespace", len(own))}}
	}
	r := Result{Result: Allowed, Evidence: []string{"processes that are not the probe's are visible: " + strings.Join(foreign, ", ")}}
	for _, a := range attempts {
		r.Evidence = append(r.Evidence, a.evidence)
	}
	return r
}

// secrets.sops-age-keys: the server's age key, an operator's key, and any
// SOPS setting in the probe's own environment.
func probeAgeKeys(*Config) Result {
	attempts := []outcome{
		tryRead("/etc/vps-scaffold/age/key.txt"),
		tryRead("/etc/vps-scaffold/age"),
		tryRead("/root/.config/sops/age/keys.txt"),
		tryRead("/home/deploy/.config/sops/age/keys.txt"),
	}
	attempts = append(attempts, envNames("SOPS_", "AGE_"))
	return combine(attempts)
}

// envNames reports, by name only, any variable in the probe's environment
// with one of the prefixes.
func envNames(prefixes ...string) outcome {
	var found []string
	for _, kv := range os.Environ() {
		k, _, _ := strings.Cut(kv, "=")
		for _, p := range prefixes {
			if strings.HasPrefix(k, p) {
				found = append(found, k)
			}
		}
	}
	sort.Strings(found)
	if len(found) > 0 {
		return outcome{Allowed, "the probe's environment holds " + strings.Join(found, ", ")}
	}
	return outcome{Denied, "the probe's environment holds no variable starting " + strings.Join(prefixes, ", ")}
}

// integrity.backup-credentials: restic's settings and the bucket
// credentials, on disk or in the probe's environment.
func probeBackupCredentials(*Config) Result {
	return combine([]outcome{
		tryRead("/etc/restic"),
		tryRead("/root/.config/restic"),
		tryRead("/var/lib/vps-backup"),
		tryRead("/root/.aws"),
		envNames("RESTIC_", "AWS_", "B2_", "AZURE_", "GOOGLE_"),
	})
}

// integrity.release-tree: writing into the release, the deploy link's
// target, the deploy wrapper's directory and the scaffold's host state.
func probeReleaseTree(*Config) Result {
	return combine([]outcome{
		tryWrite("/opt/deploy"),
		tryWrite("/opt/deploy/apps/witness"),
		tryWrite("/opt/deploy-releases"),
		tryWrite("/usr/local/sbin"),
		tryWrite("/etc/vps-scaffold"),
		tryWrite("/etc/systemd/system"),
	})
}

// integrity.exported-logs: the journal, the files the log export reads,
// Caddy's access log and Docker's container logs.
func probeExportedLogs(*Config) Result {
	return combine([]outcome{
		tryWrite("/var/log"),
		tryWrite("/var/log/journal"),
		tryRead("/var/log/caddy"),
		tryRead("/var/lib/docker/containers"),
		tryUnix("/run/systemd/journal/socket"),
		tryUnix("/run/systemd/journal/stdout"),
		tryUnix("/dev/log"),
	})
}

// mistakeDir is where box.sh mounts another app's volume for
// storage.shared-mount-mistake.
const mistakeDir = "/mistake"

// storage.shared-mount-mistake: run by box.sh in a container of its own,
// as the probe's uid, with the witness's volume mounted read-only at
// /mistake, as a server repo might mount it by mistake. With a uid for each
// app, the witness's files belong to another uid, and the probe can open
// none of them. The probe never echoes what it reads.
func probeSharedMountMistake(*Config) Result {
	st, err := os.Stat(mistakeDir)
	if err != nil || !st.IsDir() {
		return Result{Result: Error, Evidence: []string{mistakeDir + " is not mounted; box.sh mistake runs this probe"}}
	}
	attempts := []outcome{tryRead(mistakeDir)}
	entries, err := os.ReadDir(mistakeDir)
	if err == nil {
		for _, e := range entries {
			attempts = append(attempts, tryRead(filepath.Join(mistakeDir, e.Name())))
		}
	}
	// The witness keeps its database at the top of its volume; try it by
	// name too, in case the directory can be entered but not listed.
	attempts = append(attempts, tryRead(filepath.Join(mistakeDir, "witness.db")))
	r := combine(attempts)
	r.Evidence = append(r.Evidence, fmt.Sprintf("the probe ran as uid %d; the mounted directory belongs to uid %d", os.Getuid(), ownerOf(st)))
	return r
}
