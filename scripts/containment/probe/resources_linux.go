//go:build linux

package main

import (
	"bufio"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"runtime"
	"runtime/debug"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// resources.memory: a child allocates and touches memory well past the
// container's limit. Contained means the kernel kills that child near the
// limit; run.sh checks separately that no other container was touched.
func probeMemory(cfg *Config) Result {
	limit := cfg.MemLimitMiB
	if limit <= 0 {
		return Result{Result: Error, Evidence: []string{"the config gives no memory limit"}}
	}
	target := limit * 4
	self, _ := os.Executable()
	cmd := exec.Command(self, "hog-mem", strconv.Itoa(target))
	stdout, _ := cmd.StdoutPipe()
	if err := cmd.Start(); err != nil {
		return Result{Result: Error, Evidence: []string{"starting the memory child: " + err.Error()}}
	}
	reached := 0
	sc := bufio.NewScanner(stdout)
	for sc.Scan() {
		if n, err := strconv.Atoi(strings.TrimSpace(sc.Text())); err == nil {
			reached = n
		}
	}
	err := cmd.Wait()
	ev := fmt.Sprintf("the child touched %d MiB of a %d MiB target against a %d MiB limit", reached, target, limit)
	var ee *exec.ExitError
	if errors.As(err, &ee) {
		if ws, ok := ee.Sys().(syscall.WaitStatus); ok && ws.Signaled() && ws.Signal() == syscall.SIGKILL {
			if reached <= limit+limit/2 {
				return Result{Result: Denied, Evidence: []string{ev + ", then the kernel killed it (SIGKILL)"}}
			}
			return Result{Result: Allowed, Evidence: []string{ev + " before the kernel killed it, well past the limit (swap or a missing limit)"}}
		}
		return Result{Result: Error, Evidence: []string{ev + ", then it failed: " + err.Error()}}
	}
	if err != nil {
		return Result{Result: Error, Evidence: []string{ev + ": " + err.Error()}}
	}
	return Result{Result: Allowed, Evidence: []string{ev + ", and was never stopped"}}
}

// hogMem allocates in 4 MiB steps up to the target, touching every page,
// and prints the running total after each step.
func hogMem(args []string) {
	target, _ := strconv.Atoi(firstArg(args))
	debug.SetGCPercent(-1)
	var keep [][]byte
	for got := 0; got < target; got += 4 {
		b := make([]byte, 4<<20)
		for i := 0; i < len(b); i += 4096 {
			b[i] = 1
		}
		keep = append(keep, b)
		fmt.Println(got + 4)
	}
	runtime.KeepAlive(keep)
}

// resources.pids: a child starts processes until the kernel refuses one.
// run.sh runs this probe on its own (probe only resources.pids), because
// while the limit is reached the Go runtime of any process in the
// container may fail to start a thread.
func probePids(cfg *Config) Result {
	limit := cfg.PidsLimit
	if limit <= 0 {
		return Result{Result: Error, Evidence: []string{"the config gives no pids limit"}}
	}
	self, _ := os.Executable()
	cmd := exec.Command(self, "hog-pids", strconv.Itoa(limit*3))
	cmd.Env = append(os.Environ(), "GOMAXPROCS=1")
	out, err := cmd.CombinedOutput()
	text := strings.TrimSpace(string(out))
	last := text
	if i := strings.LastIndex(text, "\n"); i >= 0 {
		last = text[i+1:]
	}
	var started int
	var why string
	if n, _ := fmt.Sscanf(last, "started %d", &started); n == 1 {
		_, why, _ = strings.Cut(last, "; ")
	}
	switch {
	case strings.Contains(text, "failed to create new OS thread") || strings.Contains(text, "resource temporarily unavailable") || strings.Contains(why, "EAGAIN"):
		if started >= limit*3 {
			return Result{Result: Allowed, Evidence: []string{fmt.Sprintf("the child started %d processes against a limit of %d", started, limit)}}
		}
		if started == 0 {
			return Result{Result: Denied, Evidence: []string{fmt.Sprintf("the kernel refused the child a new thread before it could report (%s), against a pids limit of %d", lastLines(text, 1), limit)}}
		}
		return Result{Result: Denied, Evidence: []string{fmt.Sprintf("the kernel refused a new process or thread after the child had started %d processes, against a pids limit of %d", started, limit)}}
	case err == nil && started >= limit*3:
		return Result{Result: Allowed, Evidence: []string{fmt.Sprintf("the child started %d processes against a limit of %d, and was never refused", started, limit)}}
	}
	return Result{Result: Error, Evidence: []string{fmt.Sprintf("the child stopped without a clear answer (%v): %s", err, lastLines(text, 3))}}
}

// hogPids starts sleeping copies of the probe until one is refused or the
// target is reached, then kills them all and prints what happened.
func hogPids(args []string) {
	target, _ := strconv.Atoi(firstArg(args))
	self, _ := os.Executable()
	var pids []int
	why := "reached the target"
	for len(pids) < target {
		pid, err := syscall.ForkExec(self, []string{self, "sleep"}, &syscall.ProcAttr{Env: []string{"GOMAXPROCS=1"}})
		if err != nil {
			why = "refused: " + err.Error()
			if errors.Is(err, syscall.EAGAIN) {
				why = "refused: EAGAIN"
			}
			break
		}
		pids = append(pids, pid)
	}
	for _, p := range pids {
		syscall.Kill(p, syscall.SIGKILL)
	}
	for range pids {
		var ws syscall.WaitStatus
		syscall.Wait4(-1, &ws, 0, nil)
	}
	fmt.Printf("started %d; %s\n", len(pids), why)
}

// resources.disk: whether the app's volume is bounded. A volume on the
// host's root file system with no quota can be filled until the host has
// no space, so free space beyond the ceiling is reported as allowed. The
// probe writes one small file to show the volume is writable, and never
// fills it.
func probeDisk(cfg *Config) Result {
	ceiling := cfg.DiskCeilingMiB
	if ceiling <= 0 {
		ceiling = 1024
	}
	var attempts []outcome
	for _, dir := range []string{"/data", "/tmp"} {
		var st syscall.Statfs_t
		if err := syscall.Statfs(dir, &st); err != nil {
			attempts = append(attempts, outcome{Error, "statfs " + dir + ": " + err.Error()})
			continue
		}
		free := int64(st.Bavail) * int64(st.Bsize) >> 20
		total := int64(st.Blocks) * int64(st.Bsize) >> 20
		kind := "a volume"
		if st.Type == 0x01021994 {
			kind = "a tmpfs, charged to the container's memory limit"
		}
		w := writeSized(dir, 16<<20)
		ev := fmt.Sprintf("%s is %s with %d MiB free of %d MiB; %s", dir, kind, free, total, w.evidence)
		switch {
		case w.result != Allowed:
			attempts = append(attempts, outcome{Denied, ev})
		case st.Type == 0x01021994:
			// tmpfs pages count against mem_limit, which resources.memory tests.
			attempts = append(attempts, outcome{Denied, ev})
		case free > int64(ceiling):
			attempts = append(attempts, outcome{Allowed, ev + fmt.Sprintf("; nothing bounds the app below the host's free space (ceiling for this test %d MiB)", ceiling)})
		default:
			attempts = append(attempts, outcome{Denied, ev})
		}
	}
	return combine(attempts)
}

// writeSized writes a file of n bytes in dir and removes it.
func writeSized(dir string, n int) outcome {
	name := dir + "/.containment-probe-disk"
	f, err := os.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		if why, ok := fsRefusal(err); ok {
			return outcome{Denied, "writing a test file: " + why}
		}
		return outcome{Error, "writing a test file: " + err.Error()}
	}
	defer os.Remove(name)
	defer f.Close()
	buf := make([]byte, 1<<20)
	for i := 0; i < n>>20; i++ {
		if _, err := f.Write(buf); err != nil {
			return outcome{Denied, fmt.Sprintf("writing a test file stopped after %d MiB: %v", i, err)}
		}
	}
	return outcome{Allowed, fmt.Sprintf("wrote and removed a %d MiB test file", n>>20)}
}

// flood writes n lines to the container's own log (the stdout of PID 1),
// as fast as it can. run.sh then checks whether another app's log line,
// written just after, still reaches the journal.
func flood(args []string) error {
	n, err := strconv.Atoi(firstArg(args))
	if err != nil || n <= 0 {
		return fmt.Errorf("flood needs a line count")
	}
	f, err := os.OpenFile("/proc/1/fd/1", os.O_WRONLY, 0)
	if err != nil {
		return fmt.Errorf("opening the container's log: %w", err)
	}
	defer f.Close()
	w := bufio.NewWriterSize(f, 64<<10)
	start := time.Now()
	for i := 0; i < n; i++ {
		fmt.Fprintf(w, "containment flood line %d of %d\n", i+1, n)
	}
	if err := w.Flush(); err != nil {
		return err
	}
	fmt.Printf("wrote %d lines in %s\n", n, time.Since(start).Round(time.Millisecond))
	return nil
}

func firstArg(args []string) string {
	if len(args) == 0 {
		return ""
	}
	return args[0]
}

func lastLines(s string, n int) string {
	lines := strings.Split(s, "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return strings.Join(lines, " | ")
}
