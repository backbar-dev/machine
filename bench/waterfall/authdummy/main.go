// Command authdummy stands in for the gateway in the waterfall's dummy
// forward-auth stage: every request is answered 200 with fixed identity
// headers and no work, so that the cost of the forward_auth hop can be told
// apart from the gateway's own work. ASSERT_BYTES, when set, adds a
// Remote-Assertion header of that many bytes, the size of a signed one.
// Settings, all from the environment:
//
//	LISTEN_ADDR  ":8080" (default), "127.0.0.1:18081", or "unix:/run/bench/app.sock"
//	H2C=1        also accept HTTP/2 without TLS (the transport diagnostics)
//	PPROF_ADDR   serve net/http/pprof there, for the profile runs
package main

import (
	"log"
	"net"
	"net/http"
	_ "net/http/pprof"
	"os"
	"strconv"
	"strings"
)

func main() {
	if a := os.Getenv("PPROF_ADDR"); a != "" {
		go func() { log.Println(http.ListenAndServe(a, nil)) }()
	}
	assertion := ""
	if n, _ := strconv.Atoi(os.Getenv("ASSERT_BYTES")); n > 0 {
		assertion = strings.Repeat("a", n)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		h := w.Header()
		h.Set("Remote-User", "person1@example.org")
		h.Set("Remote-Email", "person1@example.org")
		h.Set("Remote-Roles", "user")
		h.Set("Remote-Assertion", assertion)
		h.Set("Remote-Assertion-ML-DSA-87", "")
		w.WriteHeader(http.StatusOK)
	})
	addr := os.Getenv("LISTEN_ADDR")
	if addr == "" {
		addr = ":8080"
	}
	if len(os.Args) > 1 && os.Args[1] == "-healthcheck" {
		resp, err := http.Get("http://127.0.0.1" + addr + "/")
		if err != nil || resp.StatusCode != 200 {
			os.Exit(1)
		}
		return
	}
	serve(addr, mux)
}

func serve(addr string, h http.Handler) {
	srv := &http.Server{Handler: h}
	if os.Getenv("H2C") == "1" {
		srv.Protocols = new(http.Protocols)
		srv.Protocols.SetHTTP1(true)
		srv.Protocols.SetUnencryptedHTTP2(true)
	}
	network, a := "tcp", addr
	if p, ok := strings.CutPrefix(addr, "unix:"); ok {
		network, a = "unix", p
		os.Remove(p)
	}
	l, err := net.Listen(network, a)
	if err != nil {
		log.Fatal(err)
	}
	if network == "unix" {
		os.Chmod(a, 0o666)
	}
	log.Fatal(srv.Serve(l))
}
