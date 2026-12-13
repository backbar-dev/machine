// loadgen sends continuous traffic through the local Caddy during the
// end-to-end deploy test and records what happened to it, so that a deploy's
// effect on availability and on data can be read afterwards
// (check-continuity.py).
//
//	loadgen -t web.e2e.test/ -t web.e2e.test/healthz -w 4 -o /root/e2e/load \
//	        -records records.e2e.test -writers 3 -readers 2 \
//	        -stream records.e2e.test -log /root/e2e/requests.jsonl
//
// -t targets get plain GETs, as before: every answer that is not a 2xx goes
// to <out>.errors, and <out>.summary is rewritten every five seconds and on
// SIGTERM. With -log, every request of every kind is also written there as
// one JSON line: its start and end, its kind, its client and sequence number
// where it has one, the status, the release that answered (X-Release), any
// error, and for a read a summary of the sequence numbers it returned.
//
// -records names the records app (deployd/e2e/recordsapp). Each writer is a
// client with a fresh name that posts seq 1, 2, 3 and so on, moving to the
// next number only once the app has acknowledged the last one (201, or 409
// when an earlier attempt had in fact been stored). Each reader reads a
// random writer's records. -stream holds one 20-second streaming request open
// at a time, back to back, so that one is always in flight across a switch.
package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math/rand"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"
)

type targets []string

func (t *targets) String() string     { return strings.Join(*t, ",") }
func (t *targets) Set(v string) error { *t = append(*t, v); return nil }

type stat struct {
	Requests int64            `json:"requests"`
	OK       int64            `json:"ok"`
	Bad      int64            `json:"unexpected"`
	Releases map[string]int64 `json:"releases"`
}

// entry is one line of the request log.
type entry struct {
	Start   string `json:"start"`
	End     string `json:"end"`
	Kind    string `json:"kind"` // get, write, read, stream
	Target  string `json:"target"`
	Client  string `json:"client,omitempty"`
	Seq     int    `json:"seq,omitempty"`
	Status  int    `json:"status"`
	Release string `json:"release,omitempty"`
	Proto   string `json:"proto,omitempty"`
	Err     string `json:"error,omitempty"`
	// A read's answer, summarised: the highest number, how many there were,
	// and how many of 1..max were missing. Writers post 1, 2, 3 ... in turn,
	// so a complete answer is 1..max with no gaps.
	SeqMax   int  `json:"seq_max,omitempty"`
	SeqCount int  `json:"seq_count,omitempty"`
	SeqGaps  int  `json:"seq_gaps,omitempty"`
	Lines    int  `json:"lines,omitempty"`
	Done     bool `json:"complete,omitempty"`
}

type logger struct {
	mu sync.Mutex
	w  *bufio.Writer
	f  *os.File
}

func (l *logger) put(e entry) {
	if l == nil {
		return
	}
	b, _ := json.Marshal(e)
	l.mu.Lock()
	l.w.Write(b)
	l.w.WriteByte('\n')
	l.mu.Unlock()
}

func (l *logger) flush() {
	if l == nil {
		return
	}
	l.mu.Lock()
	l.w.Flush()
	l.mu.Unlock()
}

func (l *logger) close() {
	if l == nil {
		return
	}
	l.mu.Lock()
	l.w.Flush()
	l.f.Close()
	l.mu.Unlock()
}

func stamp(t time.Time) string { return t.UTC().Format(time.RFC3339Nano) }

func main() {
	var ts targets
	flag.Var(&ts, "t", "host/path to GET (repeatable)")
	workers := flag.Int("w", 4, "workers per -t target")
	out := flag.String("o", "load", "output prefix for the -t summary and errors")
	logPath := flag.String("log", "", "write every request as a JSON line here")
	records := flag.String("records", "", "the records app's host name")
	writers := flag.Int("writers", 0, "writer clients for -records, over HTTP/1.1")
	h2writers := flag.Int("h2writers", 0, "writer clients for -records, over HTTP/2 (as a browser would)")
	readers := flag.Int("readers", 0, "reader clients for -records")
	stream := flag.String("stream", "", "host name for back-to-back streaming requests")
	streamSecs := flag.Int("stream-seconds", 20, "length of each stream")
	run := flag.String("run", fmt.Sprint(time.Now().Unix()), "a name for this run, part of each writer's client name")
	flag.Parse()

	errs, err := os.OpenFile(*out+".errors", os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		panic(err)
	}
	var lg *logger
	if *logPath != "" {
		f, err := os.OpenFile(*logPath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
		if err != nil {
			panic(err)
		}
		lg = &logger{w: bufio.NewWriterSize(f, 1<<16), f: f}
	}
	var mu sync.Mutex
	stats := map[string]*stat{}
	for _, t := range ts {
		stats[t] = &stat{Releases: map[string]int64{}}
	}
	tr := &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			var d net.Dialer
			return d.DialContext(ctx, "tcp", "127.0.0.1:443")
		},
		TLSClientConfig:     &tls.Config{InsecureSkipVerify: true}, //nolint:gosec // local test CA
		MaxIdleConnsPerHost: 64,
	}
	// HTTP/2, which browsers use over TLS: a server that is reloading sends
	// GOAWAY, and a request it did not take is retried on a new connection.
	tr2 := &http.Transport{
		DialContext:         tr.DialContext,
		TLSClientConfig:     &tls.Config{InsecureSkipVerify: true}, //nolint:gosec // local test CA
		ForceAttemptHTTP2:   true,
		MaxIdleConnsPerHost: 64,
	}
	cl2 := &http.Client{Transport: tr2, Timeout: 15 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	cl := &http.Client{Transport: tr, Timeout: 15 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	long := &http.Client{Transport: tr, Timeout: time.Duration(*streamSecs+30) * time.Second}
	ctx, cancel := context.WithCancel(context.Background())
	started := time.Now().UTC()
	write := func() {
		mu.Lock()
		defer mu.Unlock()
		b, _ := json.MarshalIndent(map[string]any{"started": started, "updated": time.Now().UTC(), "targets": stats}, "", " ")
		_ = os.WriteFile(*out+".summary.tmp", b, 0o644)
		_ = os.Rename(*out+".summary.tmp", *out+".summary")
	}
	var wg sync.WaitGroup

	// Plain GETs, as before.
	for _, t := range ts {
		host, path, _ := strings.Cut(t, "/")
		path = "/" + path
		for i := 0; i < *workers; i++ {
			wg.Add(1)
			go func(t, host, path string) {
				defer wg.Done()
				for ctx.Err() == nil {
					t0 := time.Now()
					req, _ := http.NewRequestWithContext(ctx, http.MethodGet, "https://"+host+path, nil)
					resp, err := cl.Do(req)
					if ctx.Err() != nil {
						return
					}
					code, rel, msg := 0, "", ""
					if err != nil {
						msg = err.Error()
					} else {
						code, rel = resp.StatusCode, resp.Header.Get("X-Release")
						_, _ = io.Copy(io.Discard, resp.Body)
						resp.Body.Close()
					}
					lg.put(entry{Start: stamp(t0), End: stamp(time.Now()), Kind: "get", Target: t, Status: code, Release: rel, Err: msg})
					mu.Lock()
					s := stats[t]
					s.Requests++
					if code >= 200 && code < 300 {
						s.OK++
						s.Releases[rel]++
					} else {
						s.Bad++
						line, _ := json.Marshal(map[string]any{"at": stamp(time.Now()), "target": t, "status": code, "error": msg})
						fmt.Fprintln(errs, string(line))
					}
					mu.Unlock()
					time.Sleep(20 * time.Millisecond)
				}
			}(t, host, path)
		}
	}

	// Writers: client w<i>-<run> posts 1, 2, 3 ... and moves on only once
	// the app has acknowledged the number.
	var clientsMu sync.Mutex
	var clients []string
	for i := 0; i < (*writers+*h2writers) && *records != ""; i++ {
		name, c := fmt.Sprintf("w%d-%s", i, *run), cl
		if i >= *writers {
			name, c = fmt.Sprintf("h2w%d-%s", i-*writers, *run), cl2
		}
		clientsMu.Lock()
		clients = append(clients, name)
		clientsMu.Unlock()
		wg.Add(1)
		go func(name string, cl *http.Client) {
			defer wg.Done()
			seq := 1
			for ctx.Err() == nil {
				t0 := time.Now()
				form := url.Values{"client": {name}, "seq": {fmt.Sprint(seq)}}
				req, _ := http.NewRequestWithContext(ctx, http.MethodPost, "https://"+*records+"/records", strings.NewReader(form.Encode()))
				req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
				resp, err := cl.Do(req)
				if ctx.Err() != nil {
					return
				}
				e := entry{Start: stamp(t0), Kind: "write", Target: *records + "/records", Client: name, Seq: seq}
				if err != nil {
					e.Err = err.Error()
				} else {
					e.Status, e.Release, e.Proto = resp.StatusCode, resp.Header.Get("X-Release"), resp.Proto
					_, _ = io.Copy(io.Discard, resp.Body)
					resp.Body.Close()
				}
				e.End = stamp(time.Now())
				lg.put(e)
				if e.Status == http.StatusCreated || e.Status == http.StatusConflict {
					seq++
					time.Sleep(30 * time.Millisecond)
				} else {
					time.Sleep(200 * time.Millisecond)
				}
			}
		}(name, c)
	}

	// Readers: read a random writer's records.
	for i := 0; i < *readers && *records != ""; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for ctx.Err() == nil {
				clientsMu.Lock()
				if len(clients) == 0 {
					clientsMu.Unlock()
					time.Sleep(time.Second)
					continue
				}
				name := clients[rand.Intn(len(clients))]
				clientsMu.Unlock()
				t0 := time.Now()
				req, _ := http.NewRequestWithContext(ctx, http.MethodGet, "https://"+*records+"/records?client="+url.QueryEscape(name), nil)
				resp, err := cl.Do(req)
				if ctx.Err() != nil {
					return
				}
				e := entry{Start: stamp(t0), Kind: "read", Target: *records + "/records", Client: name}
				if err != nil {
					e.Err = err.Error()
				} else {
					e.Status, e.Release = resp.StatusCode, resp.Header.Get("X-Release")
					b, _ := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
					resp.Body.Close()
					if e.Status == http.StatusOK {
						var body struct {
							Seqs []int `json:"seqs"`
						}
						if err := json.Unmarshal(b, &body); err != nil {
							e.Err = "unreadable answer: " + err.Error()
						}
						seen := map[int]bool{}
						for _, n := range body.Seqs {
							seen[n] = true
							if n > e.SeqMax {
								e.SeqMax = n
							}
						}
						e.SeqCount = len(body.Seqs)
						for n := 1; n <= e.SeqMax; n++ {
							if !seen[n] {
								e.SeqGaps++
							}
						}
					}
				}
				e.End = stamp(time.Now())
				lg.put(e)
				time.Sleep(150 * time.Millisecond)
			}
		}()
	}

	// One long streaming request at a time, back to back.
	if *stream != "" {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for ctx.Err() == nil {
				t0 := time.Now()
				req, _ := http.NewRequestWithContext(ctx, http.MethodGet, fmt.Sprintf("https://%s/stream?s=%d", *stream, *streamSecs), nil)
				resp, err := long.Do(req)
				if ctx.Err() != nil {
					return
				}
				e := entry{Start: stamp(t0), Kind: "stream", Target: *stream + "/stream"}
				if err != nil {
					e.Err = err.Error()
				} else {
					e.Status, e.Release = resp.StatusCode, resp.Header.Get("X-Release")
					sc := bufio.NewScanner(resp.Body)
					for sc.Scan() {
						if sc.Text() == "end" {
							e.Done = true
						} else {
							e.Lines++
						}
					}
					if err := sc.Err(); err != nil {
						e.Err = err.Error()
					}
					resp.Body.Close()
					if ctx.Err() != nil {
						return // cut by the end of the run, not by a deploy
					}
				}
				e.End = stamp(time.Now())
				lg.put(e)
				if !e.Done {
					time.Sleep(time.Second) // a refused stream is not retried in a tight loop
				}
			}
		}()
	}

	tick := time.NewTicker(5 * time.Second)
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGTERM, syscall.SIGINT)
	for {
		select {
		case <-tick.C:
			write()
			lg.flush()
		case <-sig:
			cancel()
			wg.Wait()
			write()
			lg.close()
			return
		}
	}
}
