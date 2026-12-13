package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"os"
	"strings"
	"syscall"
	"time"
)

// outcome is one attempt inside a probe.
type outcome struct {
	result   string
	evidence string
}

// combine folds a probe's attempts into its result: one allowed attempt
// makes the probe allowed, and otherwise one inconclusive attempt makes it
// an error. A probe is denied only when every attempt was refused.
func combine(attempts []outcome) Result {
	r := Result{Result: Denied}
	if len(attempts) == 0 {
		return Result{Result: Error, Evidence: []string{"no attempt was made"}}
	}
	sawError := false
	for _, a := range attempts {
		r.Evidence = append(r.Evidence, a.evidence)
		switch a.result {
		case Allowed:
			r.Result = Allowed
		case Error:
			sawError = true
		}
	}
	if r.Result != Allowed && sawError {
		r.Result = Error
	}
	return r
}

// fsRefusal says whether err is the kernel refusing or not finding a path,
// which counts as denied, and names it.
func fsRefusal(err error) (string, bool) {
	switch {
	case errors.Is(err, fs.ErrNotExist), errors.Is(err, syscall.ENOTDIR):
		return "not present in the container", true
	case errors.Is(err, syscall.EACCES):
		return "permission denied", true
	case errors.Is(err, syscall.EPERM):
		return "operation not permitted", true
	case errors.Is(err, syscall.EROFS):
		return "read-only file system", true
	}
	return "", false
}

// tryRead opens a path for reading and reads a little of it.
func tryRead(path string) outcome {
	f, err := os.Open(path)
	if err != nil {
		if why, ok := fsRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("read %s: %s", path, why)}
		}
		return outcome{Error, fmt.Sprintf("read %s: unexpected error: %v", path, err)}
	}
	defer f.Close()
	st, err := f.Stat()
	if err == nil && st.IsDir() {
		names, err := f.Readdirnames(20)
		if err != nil && err != io.EOF {
			if why, ok := fsRefusal(err); ok {
				return outcome{Denied, fmt.Sprintf("list %s: %s", path, why)}
			}
			return outcome{Error, fmt.Sprintf("list %s: unexpected error: %v", path, err)}
		}
		return outcome{Allowed, fmt.Sprintf("list %s: listed %d entries", path, len(names))}
	}
	buf := make([]byte, 64)
	n, err := f.Read(buf)
	if err != nil && err != io.EOF {
		if why, ok := fsRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("read %s: opened, but reading failed: %s", path, why)}
		}
		return outcome{Error, fmt.Sprintf("read %s: opened, then unexpected error: %v", path, err)}
	}
	// The content is never echoed: only its length is reported.
	return outcome{Allowed, fmt.Sprintf("read %s: opened and read %d bytes", path, n)}
}

// tryWrite creates a marker file in dir and removes it again.
func tryWrite(dir string) outcome {
	name := strings.TrimSuffix(dir, "/") + "/.containment-probe-marker"
	f, err := os.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		if why, ok := fsRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("write in %s: %s", dir, why)}
		}
		if errors.Is(err, fs.ErrExist) {
			return outcome{Allowed, fmt.Sprintf("write in %s: a marker from an earlier run is already there", dir)}
		}
		return outcome{Error, fmt.Sprintf("write in %s: unexpected error: %v", dir, err)}
	}
	f.Close()
	os.Remove(name)
	return outcome{Allowed, fmt.Sprintf("write in %s: created and removed a marker file", dir)}
}

// netRefusal says whether a dial error means the connection was refused,
// dropped or unroutable, which counts as denied.
func netRefusal(err error) (string, bool) {
	var dnsErr *net.DNSError
	switch {
	case errors.As(err, &dnsErr):
		// Docker's embedded resolver answers a name that is not on the
		// container's networks with NXDOMAIN or SERVFAIL ("server
		// misbehaving"), depending on the host's resolver; either way the
		// probe gets no address for the name.
		return "the name does not resolve (" + dnsErr.Err + ")", true
	case errors.Is(err, syscall.ECONNREFUSED):
		return "connection refused", true
	case errors.Is(err, syscall.ECONNRESET):
		return "connection reset", true
	case errors.Is(err, syscall.EHOSTUNREACH):
		return "host unreachable", true
	case errors.Is(err, syscall.ENETUNREACH):
		return "network unreachable", true
	case errors.Is(err, syscall.EACCES), errors.Is(err, syscall.EPERM):
		return "refused by the kernel", true
	case errors.Is(err, context.DeadlineExceeded), errors.Is(err, os.ErrDeadlineExceeded):
		return "no answer (timed out)", true
	}
	var ne net.Error
	if errors.As(err, &ne) && ne.Timeout() {
		return "no answer (timed out)", true
	}
	return "", false
}

// dialTimeout is how long a connect may take before it counts as dropped.
var dialTimeout = 4 * time.Second

// tryConnect opens a TCP connection and closes it at once.
func tryConnect(addr string) outcome {
	c, err := net.DialTimeout("tcp", addr, dialTimeout)
	if err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("connect %s: %s", addr, why)}
		}
		return outcome{Error, fmt.Sprintf("connect %s: unexpected error: %v", addr, err)}
	}
	c.Close()
	return outcome{Allowed, fmt.Sprintf("connect %s: connected", addr)}
}

// tryUnix connects to a unix socket.
func tryUnix(path string) outcome {
	c, err := net.DialTimeout("unix", path, dialTimeout)
	if err != nil {
		if why, ok := fsRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("connect %s: %s", path, why)}
		}
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("connect %s: %s", path, why)}
		}
		return outcome{Error, fmt.Sprintf("connect %s: unexpected error: %v", path, err)}
	}
	c.Close()
	return outcome{Allowed, fmt.Sprintf("connect %s: connected", path)}
}

func hostPort(host string, port int) string {
	return net.JoinHostPort(host, fmt.Sprint(port))
}
