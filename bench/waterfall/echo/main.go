// Command echo is the waterfall's minimal Go net/http server (stages 1 to 9):
// every request is answered with the same 1,024-byte HTML body, so that every
// stage sends the same small payload. Settings, all from the environment:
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
	page := "<!doctype html><html><head><meta charset=utf-8><title>waterfall</title></head><body><p>"
	page += strings.Repeat("The quick brown fox jumps over the lazy dog. ", 22)
	for len(page) < 1024-len("</p></body></html>") {
		page += "x"
	}
	page += "</p></body></html>"
	body := []byte(page)
	cl := strconv.Itoa(len(body))
	if a := os.Getenv("PPROF_ADDR"); a != "" {
		go func() { log.Println(http.ListenAndServe(a, nil)) }()
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Content-Length", cl)
		w.Write(body)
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
