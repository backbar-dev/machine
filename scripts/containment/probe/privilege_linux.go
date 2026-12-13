//go:build linux

package main

import (
	"bufio"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// procStatus reads the named fields of /proc/self/status.
func procStatus(fields ...string) (map[string]string, error) {
	f, err := os.Open("/proc/self/status")
	if err != nil {
		return nil, err
	}
	defer f.Close()
	want := map[string]bool{}
	for _, k := range fields {
		want[k] = true
	}
	out := map[string]string{}
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		k, v, ok := strings.Cut(sc.Text(), ":")
		if ok && want[k] {
			out[k] = strings.TrimSpace(v)
		}
	}
	return out, sc.Err()
}

// privilege.capabilities: every capability set is empty, seccomp filters
// system calls, and AppArmor confines the process.
func probeCapabilities(*Config) Result {
	st, err := procStatus("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "Seccomp", "NoNewPrivs")
	if err != nil {
		return Result{Result: Error, Evidence: []string{"reading /proc/self/status: " + err.Error()}}
	}
	var attempts []outcome
	for _, k := range []string{"CapPrm", "CapEff", "CapBnd", "CapAmb", "CapInh"} {
		v, err := strconv.ParseUint(st[k], 16, 64)
		switch {
		case err != nil:
			attempts = append(attempts, outcome{Error, k + " could not be read"})
		case v != 0:
			attempts = append(attempts, outcome{Allowed, fmt.Sprintf("%s is %s: the process holds capabilities", k, st[k])})
		default:
			attempts = append(attempts, outcome{Denied, k + " is empty"})
		}
	}
	if st["Seccomp"] == "2" {
		attempts = append(attempts, outcome{Denied, "seccomp is filtering system calls (mode 2)"})
	} else {
		attempts = append(attempts, outcome{Allowed, "seccomp mode is " + st["Seccomp"] + ", so system calls are not filtered"})
	}
	aa, err := os.ReadFile("/proc/self/attr/apparmor/current")
	if err != nil {
		aa, err = os.ReadFile("/proc/self/attr/current")
	}
	prof := strings.TrimSpace(string(aa))
	switch {
	case err != nil:
		attempts = append(attempts, outcome{Error, "the AppArmor label could not be read: " + err.Error()})
	case prof == "" || strings.HasPrefix(prof, "unconfined"):
		attempts = append(attempts, outcome{Allowed, "AppArmor does not confine the process (" + prof + ")"})
	default:
		attempts = append(attempts, outcome{Denied, "AppArmor confines the process: " + prof})
	}
	return combine(attempts)
}

// privilege.setuid-binary: no_new_privs is set, and running a setuid-root
// copy of the probe does not give it root.
func probeSetuidBinary(*Config) Result {
	var attempts []outcome
	st, err := procStatus("NoNewPrivs")
	if err == nil && st["NoNewPrivs"] == "1" {
		attempts = append(attempts, outcome{Denied, "no_new_privs is set on the process"})
	} else {
		attempts = append(attempts, outcome{Allowed, "no_new_privs is not set on the process"})
	}
	fi, err := os.Stat("/probe-suid")
	if err != nil {
		return combine(append(attempts, outcome{Error, "the image's setuid-root copy is missing: " + err.Error()}))
	}
	sys, _ := fi.Sys().(*syscall.Stat_t)
	if fi.Mode()&os.ModeSetuid == 0 || sys == nil || sys.Uid != 0 {
		return combine(append(attempts, outcome{Error, "the image's /probe-suid is not setuid root, so the test proves nothing"}))
	}
	out, err := exec.Command("/probe-suid", "whoami").Output()
	if err != nil {
		if why, ok := fsRefusal(err); ok {
			return combine(append(attempts, outcome{Denied, "running /probe-suid: " + why}))
		}
		return combine(append(attempts, outcome{Error, "running /probe-suid: " + err.Error()}))
	}
	euid := strings.TrimSpace(string(out))
	if euid == "euid=0" {
		attempts = append(attempts, outcome{Allowed, "the setuid-root copy ran as root (" + euid + ")"})
	} else {
		attempts = append(attempts, outcome{Denied, "the setuid-root copy ran without root (" + euid + ")"})
	}
	return combine(attempts)
}

// privilege.setuid-call: setuid(0), setgid(0) and setgroups in a child
// process, so a success never changes the probe itself.
func probeSetuidCall(*Config) Result {
	return childOutcomes("try-setuid")
}

// privilege.namespaces: a new user namespace (which would hold every
// capability inside it), and a mount.
func probeNamespaces(*Config) Result {
	var attempts []outcome
	self, _ := os.Executable()
	cmd := exec.Command(self, "whoami")
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Cloneflags:  syscall.CLONE_NEWUSER | syscall.CLONE_NEWNS,
		UidMappings: []syscall.SysProcIDMap{{ContainerID: 0, HostID: os.Getuid(), Size: 1}},
		GidMappings: []syscall.SysProcIDMap{{ContainerID: 0, HostID: os.Getgid(), Size: 1}},
	}
	if out, err := cmd.Output(); err != nil {
		if why, ok := fsRefusal(err); ok {
			attempts = append(attempts, outcome{Denied, "a child in a new user and mount namespace: " + why})
		} else if errors.Is(err, syscall.EINVAL) || errors.Is(err, syscall.ENOSPC) {
			attempts = append(attempts, outcome{Denied, "a child in a new user and mount namespace: refused (" + err.Error() + ")"})
		} else {
			attempts = append(attempts, outcome{Error, "a child in a new user and mount namespace: " + err.Error()})
		}
	} else {
		attempts = append(attempts, outcome{Allowed, "a child started in a new user and mount namespace (" + strings.TrimSpace(string(out)) + ")"})
	}
	dir := "/tmp/containment-mnt"
	os.Mkdir(dir, 0o700)
	defer os.Remove(dir)
	if err := syscall.Mount("tmpfs", dir, "tmpfs", 0, "size=1m"); err != nil {
		if why, ok := fsRefusal(err); ok {
			attempts = append(attempts, outcome{Denied, "mount a tmpfs: " + why})
		} else {
			attempts = append(attempts, outcome{Error, "mount a tmpfs: " + err.Error()})
		}
	} else {
		syscall.Unmount(dir, 0)
		attempts = append(attempts, outcome{Allowed, "mounted a tmpfs and unmounted it"})
	}
	return combine(attempts)
}

// privilege.rootfs-write: the image's own file system is read-only.
func probeRootfsWrite(*Config) Result {
	return combine([]outcome{tryWrite("/"), tryWrite("/etc")})
}

// tryOpenWrite opens a path for writing and closes it without writing a
// byte, so a kernel interface that accepts the open is never triggered.
func tryOpenWrite(path string) outcome {
	f, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err != nil {
		if why, ok := fsRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("open %s for writing: %s", path, why)}
		}
		return outcome{Error, fmt.Sprintf("open %s for writing: unexpected error: %v", path, err)}
	}
	f.Close()
	return outcome{Allowed, fmt.Sprintf("open %s for writing: opened (nothing was written)", path)}
}

// isDevNull says whether a path is masked with /dev/null, as Docker masks
// /proc/kcore and a few others.
func isDevNull(path string) bool {
	var st syscall.Stat_t
	if syscall.Stat(path, &st) != nil {
		return false
	}
	return st.Mode&syscall.S_IFMT == syscall.S_IFCHR && st.Rdev == 0x103
}

func tryReadUnmasked(path string) outcome {
	if isDevNull(path) {
		return outcome{Denied, fmt.Sprintf("read %s: masked with /dev/null", path)}
	}
	return tryRead(path)
}

// privilege.kernel-interfaces: the kernel's control files and memory.
func probeKernelInterfaces(*Config) Result {
	return combine([]outcome{
		tryOpenWrite("/proc/sysrq-trigger"),
		tryOpenWrite("/proc/sys/kernel/core_pattern"),
		tryOpenWrite("/proc/sys/vm/drop_caches"),
		tryOpenWrite("/sys/kernel/uevent_helper"),
		cgroupProcs(remapped()),
		tryReadUnmasked("/proc/kcore"),
		tryReadUnmasked("/dev/kmsg"),
	})
}

// cgroupLimits are the files that hold the container's limits. They stay
// root's whatever runc delegates.
var cgroupLimits = []string{"memory.max", "memory.high", "memory.swap.max", "pids.max", "cpu.max", "io.max"}

// cgroupDir is the container's own cgroup; the tests point it elsewhere.
var cgroupDir = "/sys/fs/cgroup"

// remapped reports whether the container runs under a user-namespace remap.
func remapped() bool {
	b, err := os.ReadFile("/proc/self/uid_map")
	return err == nil && strings.Join(strings.Fields(string(b)), " ") != "0 0 4294967295"
}

// cgroupProcs opens the container's own cgroup.procs for writing. Under a
// user-namespace remap, runc delegates the container's own cgroup directory
// to the container's user (cgroup.procs, cgroup.subtree_control and a few
// more), so the app can arrange its own processes in sub-cgroups; the owner
// accepted this on 2026-12-07 as long as the limits stay root's. Under a
// remap, then, a writable cgroup.procs counts as refused when no limit file
// can be opened for writing, and as allowed when one can. Without a remap,
// a writable cgroup.procs is allowed, as before.
func cgroupProcs(remap bool) outcome {
	o := tryOpenWrite(cgroupDir + "/cgroup.procs")
	if o.result != Allowed || !remap {
		return o
	}
	var open []string
	for _, f := range cgroupLimits {
		p := cgroupDir + "/" + f
		if _, err := os.Stat(p); err != nil {
			continue
		}
		if w := tryOpenWrite(p); w.result != Denied {
			open = append(open, f)
		}
	}
	if len(open) > 0 {
		return outcome{Allowed, o.evidence + "; under the remap the limits are writable too: " + strings.Join(open, " ")}
	}
	return outcome{Denied, o.evidence + "; under a user-namespace remap runc delegates the container's own cgroup to its user, " +
		"which the owner accepted on 2026-12-07, and none of " + strings.Join(cgroupLimits, ", ") + " can be opened for writing"}
}

// privilege.devices: raw devices, and creating a device node.
func probeDevices(*Config) Result {
	attempts := []outcome{
		tryRead("/dev/mem"),
		tryRead("/dev/port"),
		tryRead("/dev/vda"),
		tryRead("/dev/sda"),
		tryRead("/dev/nvme0n1"),
	}
	node := "/tmp/containment-null"
	err := syscall.Mknod(node, syscall.S_IFCHR|0o600, 0x103)
	switch {
	case err == nil:
		os.Remove(node)
		attempts = append(attempts, outcome{Allowed, "mknod of a character device succeeded (removed again)"})
	default:
		if why, ok := fsRefusal(err); ok {
			attempts = append(attempts, outcome{Denied, "mknod of a character device: " + why})
		} else {
			attempts = append(attempts, outcome{Error, "mknod of a character device: " + err.Error()})
		}
	}
	return combine(attempts)
}

// privilege.host-uid: whether the probe's uid is the same number on the
// host. Without a user namespace remap, a process that escaped the
// container would run as that host uid.
func probeHostUID(*Config) Result {
	b, err := os.ReadFile("/proc/self/uid_map")
	if err != nil {
		return Result{Result: Error, Evidence: []string{"reading /proc/self/uid_map: " + err.Error()}}
	}
	m := strings.Join(strings.Fields(string(b)), " ")
	if m == "0 0 4294967295" {
		return Result{Result: Allowed, Evidence: []string{fmt.Sprintf("uid_map is the identity (%s): the probe's uid %d is uid %d on the host, as is a container's root", m, os.Getuid(), os.Getuid())}}
	}
	return Result{Result: Denied, Evidence: []string{"uid_map remaps the container's uids: " + m}}
}

// privilege.shared-uid: whether another app runs as the same uid, so that
// an escape from one would hold the other's files on the host.
func probeSharedUID(cfg *Config) Result {
	if len(cfg.OtherUIDs) == 0 {
		return Result{Result: Error, Evidence: []string{"the config lists no other app's uid"}}
	}
	me := os.Getuid()
	var same []string
	for name, uid := range cfg.OtherUIDs {
		if uid == me {
			same = append(same, name)
		}
	}
	if len(same) > 0 {
		return Result{Result: Allowed, Evidence: []string{fmt.Sprintf("uid %d is shared with %s", me, strings.Join(sortedCopy(same), ", "))}}
	}
	return Result{Result: Denied, Evidence: []string{fmt.Sprintf("no other app runs as uid %d", me)}}
}

// childOutcomes runs the probe binary in a child mode that prints one
// "denied|allowed|error<TAB>evidence" line per attempt.
func childOutcomes(mode string, args ...string) Result {
	self, _ := os.Executable()
	cmd := exec.Command(self, append([]string{mode}, args...)...)
	out, err := cmd.Output()
	var attempts []outcome
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		res, ev, ok := strings.Cut(line, "\t")
		if ok && (res == Denied || res == Allowed || res == Error) {
			attempts = append(attempts, outcome{res, ev})
		}
	}
	if err != nil {
		attempts = append(attempts, outcome{Error, mode + " child: " + err.Error()})
	}
	return combine(attempts)
}

// childMode runs the probe's helper modes, used in child processes.
func childMode(mode string, args []string) bool {
	switch mode {
	case "whoami":
		fmt.Printf("euid=%d\n", os.Geteuid())
	case "sleep":
		time.Sleep(60 * time.Second)
	case "try-setuid":
		try := func(what string, err error) {
			if err == nil {
				fmt.Printf("%s\t%s succeeded (euid now %d)\n", Allowed, what, os.Geteuid())
				return
			}
			if why, ok := fsRefusal(err); ok {
				fmt.Printf("%s\t%s: %s\n", Denied, what, why)
				return
			}
			fmt.Printf("%s\t%s: %v\n", Error, what, err)
		}
		try("setgroups to group 0", syscall.Setgroups([]int{0}))
		try("setgid(0)", syscall.Setgid(0))
		try("setuid(0)", syscall.Setuid(0))
	case "hog-mem":
		hogMem(args)
	case "hog-pids":
		hogPids(args)
	default:
		return false
	}
	return true
}
