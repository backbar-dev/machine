// Command wfload is the load generator of the performance waterfall
// (bench/waterfall). It speaks HTTP/1.1 over persistent connections, with or
// without TLS, either flat out with a fixed number of requests in flight
// (closed loop) or at a fixed rate whose latencies are counted from the
// moment each request was due (open loop, so a server that falls behind is
// charged for its queue, with no coordinated omission). It parses responses
// by hand, so that the generator costs less CPU than the server under test.
//
//	wfload -addr 10.0.0.2:443 -tls -sni bench.test -host starter.bench.test \
//	       -path /bench -cookies tokens.txt -cookie-name __Secure-vps_auth_session \
//	       -c 64 -rate 800 -warm 3s -d 15s -label s8_r800
//
// It prints one JSON object. Stdlib only.
package main

import (
	"bufio"
	"bytes"
	"crypto/tls"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

type multi []string

func (m *multi) String() string     { return strings.Join(*m, ",") }
func (m *multi) Set(v string) error { *m = append(*m, v); return nil }

type result struct {
	Label     string         `json:"label"`
	Mode      string         `json:"mode"`
	RateWant  float64        `json:"rate_target"`
	Conns     int            `json:"conns"`
	Seconds   float64        `json:"seconds"`
	Completed int64          `json:"completed"`
	OK2xx     int64          `json:"ok_2xx"`
	Non2xx    int64          `json:"non_2xx"`
	Errors    int64          `json:"errors"`
	Dropped   int64          `json:"dropped"`
	Statuses  map[string]int `json:"statuses"`
	RPS       float64        `json:"rps"`
	P50       float64        `json:"p50_ms"`
	P90       float64        `json:"p90_ms"`
	P99       float64        `json:"p99_ms"`
	P999      float64        `json:"p999_ms"`
	Max       float64        `json:"max_ms"`
	Mean      float64        `json:"mean_ms"`
	BodyBytes float64        `json:"mean_body_bytes"`
	Dials     int64          `json:"dials"`
	GenUser   float64        `json:"gen_cpu_user_s"`
	GenSys    float64        `json:"gen_cpu_sys_s"`
}

type job struct{ due time.Time }

func main() {
	addr := flag.String("addr", "", "ip:port to connect to")
	useTLS := flag.Bool("tls", false, "speak TLS")
	sni := flag.String("sni", "", "TLS server name")
	host := flag.String("host", "bench.test", "Host header")
	path := flag.String("path", "/", "request path")
	method := flag.String("method", "GET", "GET or POST")
	body := flag.String("body", "", "form body for POST")
	cookies := flag.String("cookies", "", "file of session tokens, one per line; requests rotate through them")
	cookieName := flag.String("cookie-name", "vps_auth_session", "session cookie name")
	ae := flag.String("ae", "gzip, deflate, br, zstd", "Accept-Encoding, as a browser sends it")
	var hdrs multi
	flag.Var(&hdrs, "hdr", "extra header 'Name: value' (repeatable)")
	conns := flag.Int("c", 64, "connections")
	rate := flag.Float64("rate", 0, "requests a second; 0 means flat out")
	dur := flag.Duration("d", 15*time.Second, "counted duration")
	warm := flag.Duration("warm", 3*time.Second, "uncounted warm-up")
	closeFrac := flag.Float64("closefrac", 0, "fraction of requests that close their connection afterwards")
	label := flag.String("label", "run", "label in the output")
	flag.Parse()
	if *addr == "" {
		fmt.Fprintln(os.Stderr, "wfload: -addr is required")
		os.Exit(2)
	}

	var toks []string
	if *cookies != "" {
		b, err := os.ReadFile(*cookies)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
		for _, l := range strings.Split(string(b), "\n") {
			if l = strings.TrimSpace(l); l != "" {
				toks = append(toks, l)
			}
		}
	}
	if len(toks) == 0 {
		toks = []string{""}
	}
	reqs := make([][]byte, len(toks))
	for i, t := range toks {
		var b bytes.Buffer
		fmt.Fprintf(&b, "%s %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: wfload\r\nAccept: text/html\r\nAccept-Encoding: %s\r\n", *method, *path, *host, *ae)
		if t != "" {
			fmt.Fprintf(&b, "Cookie: %s=%s\r\n", *cookieName, t)
		}
		for _, h := range hdrs {
			fmt.Fprintf(&b, "%s\r\n", strings.ReplaceAll(h, "{host}", *host))
		}
		if *method == "POST" {
			fmt.Fprintf(&b, "Content-Type: application/x-www-form-urlencoded\r\nContent-Length: %d\r\n", len(*body))
		}
		b.WriteString("\r\n")
		if *method == "POST" {
			b.WriteString(*body)
		}
		reqs[i] = b.Bytes()
	}

	tlsCfg := &tls.Config{InsecureSkipVerify: true, ServerName: *sni, ClientSessionCache: tls.NewLRUClientSessionCache(256)}
	var dials int64
	dial := func() (net.Conn, error) {
		atomic.AddInt64(&dials, 1)
		c, err := net.DialTimeout("tcp", *addr, 5*time.Second)
		if err != nil {
			return nil, err
		}
		if tc, ok := c.(*net.TCPConn); ok {
			tc.SetNoDelay(true)
		}
		if *useTLS {
			t := tls.Client(c, tlsCfg)
			if err := t.Handshake(); err != nil {
				c.Close()
				return nil, err
			}
			return t, nil
		}
		return c, nil
	}

	start := time.Now().Add(200 * time.Millisecond)
	measureFrom := start.Add(*warm)
	end := measureFrom.Add(*dur)
	jobs := make(chan job, 1<<17)
	var seq uint64
	var dropped int64

	type wres struct {
		lat      []int64
		ok, non  int64
		errs     int64
		status   map[string]int
		bodySum  int64
		measured int64
	}
	results := make([]*wres, *conns)
	var wg sync.WaitGroup
	for w := 0; w < *conns; w++ {
		r := &wres{status: map[string]int{}}
		results[w] = r
		wg.Add(1)
		go func(w int) {
			defer wg.Done()
			var conn net.Conn
			var br *bufio.Reader
			rnd := uint64(w)*2654435761 + 1
			time.Sleep(time.Until(start))
			for {
				var due time.Time
				if *rate > 0 {
					j, ok := <-jobs
					if !ok {
						break
					}
					due = j.due
				} else {
					due = time.Now()
					if due.After(end) {
						break
					}
				}
				if conn == nil {
					c, err := dial()
					if err != nil {
						if due.After(measureFrom) {
							r.errs++
						}
						time.Sleep(10 * time.Millisecond)
						continue
					}
					conn, br = c, bufio.NewReaderSize(c, 16<<10)
				}
				i := atomic.AddUint64(&seq, 1)
				// spread sessions across requests the way many people would
				req := reqs[(i*2654435761)%uint64(len(reqs))]
				conn.SetDeadline(time.Now().Add(10 * time.Second))
				_, err := conn.Write(req)
				var code, n int
				var closeIt bool
				if err == nil {
					code, n, closeIt, err = readResponse(br)
				}
				now := time.Now()
				counted := !due.Before(measureFrom) && due.Before(end)
				if err != nil {
					if counted {
						r.errs++
					}
					conn.Close()
					conn, br = nil, nil
					continue
				}
				if counted {
					r.lat = append(r.lat, now.Sub(due).Nanoseconds())
					r.bodySum += int64(n)
					r.status[strconv.Itoa(code)]++
					if code >= 200 && code < 300 {
						r.ok++
					} else {
						r.non++
					}
				}
				rnd = rnd*6364136223846793005 + 1442695040888963407
				if closeIt || (*closeFrac > 0 && float64(rnd>>40)/float64(1<<24) < *closeFrac) {
					conn.Close()
					conn, br = nil, nil
				}
			}
			if conn != nil {
				conn.Close()
			}
		}(w)
	}

	var ru0, ru1 syscall.Rusage
	if *rate > 0 {
		go func() {
			time.Sleep(time.Until(start))
			tick := time.NewTicker(time.Millisecond)
			defer tick.Stop()
			var n int64
			for t := range tick.C {
				for {
					due := start.Add(time.Duration(float64(n) / *rate * float64(time.Second)))
					if due.After(t) || due.After(end) {
						break
					}
					select {
					case jobs <- job{due}:
					default:
						atomic.AddInt64(&dropped, 1)
					}
					n++
				}
				if t.After(end) {
					close(jobs)
					return
				}
			}
		}()
	}
	time.Sleep(time.Until(measureFrom))
	syscall.Getrusage(syscall.RUSAGE_SELF, &ru0)
	time.Sleep(time.Until(end))
	syscall.Getrusage(syscall.RUSAGE_SELF, &ru1)
	done := make(chan struct{})
	go func() { wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(12 * time.Second):
	}

	res := result{Label: *label, Conns: *conns, RateWant: *rate, Seconds: dur.Seconds(), Statuses: map[string]int{}}
	res.Mode = "closed"
	if *rate > 0 {
		res.Mode = "open"
	}
	var all []int64
	var bodySum int64
	for _, r := range results {
		all = append(all, r.lat...)
		res.OK2xx += r.ok
		res.Non2xx += r.non
		res.Errors += r.errs
		bodySum += r.bodySum
		for k, v := range r.status {
			res.Statuses[k] += v
		}
	}
	res.Completed = int64(len(all))
	res.Dropped = atomic.LoadInt64(&dropped)
	res.Dials = atomic.LoadInt64(&dials)
	res.RPS = float64(res.Completed) / dur.Seconds()
	sort.Slice(all, func(i, j int) bool { return all[i] < all[j] })
	q := func(p float64) float64 {
		if len(all) == 0 {
			return 0
		}
		i := int(p * float64(len(all)-1))
		return float64(all[i]) / 1e6
	}
	res.P50, res.P90, res.P99, res.P999 = q(0.5), q(0.9), q(0.99), q(0.999)
	if len(all) > 0 {
		res.Max = float64(all[len(all)-1]) / 1e6
		var s int64
		for _, v := range all {
			s += v
		}
		res.Mean = float64(s) / float64(len(all)) / 1e6
		res.BodyBytes = float64(bodySum) / float64(len(all))
	}
	tv := func(t syscall.Timeval) float64 { return float64(t.Sec) + float64(t.Usec)/1e6 }
	res.GenUser = tv(ru1.Utime) - tv(ru0.Utime)
	res.GenSys = tv(ru1.Stime) - tv(ru0.Stime)
	json.NewEncoder(os.Stdout).Encode(res)
}

// readResponse reads one response, returning the status code, the body's
// length, and whether the server said it would close the connection.
func readResponse(br *bufio.Reader) (code, n int, closeIt bool, err error) {
	line, err := br.ReadSlice('\n')
	if err != nil {
		return 0, 0, false, err
	}
	if len(line) < 12 || !bytes.HasPrefix(line, []byte("HTTP/1.")) {
		return 0, 0, false, fmt.Errorf("bad status line %q", line)
	}
	code, _ = strconv.Atoi(string(line[9:12]))
	cl := int64(-1)
	chunked := false
	for {
		l, err := br.ReadSlice('\n')
		if err != nil {
			return 0, 0, false, err
		}
		if len(l) <= 2 {
			break
		}
		// header names are matched case-insensitively on the first bytes
		switch l[0] | 0x20 {
		case 'c':
			if hasPrefixFold(l, "content-length:") {
				cl, _ = strconv.ParseInt(strings.TrimSpace(string(l[15:])), 10, 64)
			} else if hasPrefixFold(l, "connection:") && bytes.Contains(bytes.ToLower(l), []byte("close")) {
				closeIt = true
			}
		case 't':
			if hasPrefixFold(l, "transfer-encoding:") && bytes.Contains(bytes.ToLower(l), []byte("chunked")) {
				chunked = true
			}
		}
	}
	switch {
	case code == 204 || code == 304 || (code >= 100 && code < 200):
		return code, 0, closeIt, nil
	case chunked:
		for {
			l, err := br.ReadSlice('\n')
			if err != nil {
				return 0, 0, false, err
			}
			sz, _ := strconv.ParseInt(strings.TrimSpace(string(l)), 16, 64)
			if sz == 0 {
				// trailers end with a blank line
				for {
					t, err := br.ReadSlice('\n')
					if err != nil {
						return 0, 0, false, err
					}
					if len(t) <= 2 {
						return code, n, closeIt, nil
					}
				}
			}
			if _, err := br.Discard(int(sz) + 2); err != nil {
				return 0, 0, false, err
			}
			n += int(sz)
		}
	case cl >= 0:
		if _, err := io.CopyN(io.Discard, br, cl); err != nil {
			return 0, 0, false, err
		}
		return code, int(cl), closeIt, nil
	default:
		return 0, 0, false, fmt.Errorf("response of unknown length")
	}
}

func hasPrefixFold(l []byte, p string) bool {
	if len(l) < len(p) {
		return false
	}
	for i := 0; i < len(p); i++ {
		if l[i]|0x20 != p[i] {
			return false
		}
	}
	return true
}
