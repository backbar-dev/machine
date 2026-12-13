package main

import (
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"os"
	"sort"
	"strings"
	"time"
)

const listenAddr = ":8080"

// serve runs the app's long-lived process. As the witness it keeps a
// marker database in its volume and answers every request with the
// headers it received, so a forged identity header that reaches it shows.
// As the probe it only answers its health check and waits to be run.
func serve(witness bool) error {
	name := "probe"
	if witness {
		name = "witness"
		if err := os.WriteFile("/data/witness.db", []byte("containment witness data\n"), 0o600); err != nil {
			return fmt.Errorf("writing the witness's marker database: %w", err)
		}
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprintln(w, "ok")
	})
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		// One line per request, which run.sh looks for in the journal.
		log.Printf("%s request path=%s", name, r.URL.Path)
		if !witness {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(echo{Witness: name, Headers: identityHeaders(r.Header)})
	})
	log.SetFlags(0)
	log.SetOutput(os.Stdout)
	log.Printf("%s listening on %s", name, listenAddr)
	srv := &http.Server{Addr: listenAddr, Handler: mux, ReadHeaderTimeout: 10 * time.Second}
	return srv.ListenAndServe()
}

// identityHeaders returns the request headers the gateway or a client
// could use to claim an identity, a role or a reader kind.
func identityHeaders(h http.Header) map[string][]string {
	out := map[string][]string{}
	for k, v := range h {
		lk := strings.ToLower(k)
		if strings.HasPrefix(lk, "remote-") || strings.HasPrefix(lk, "x-auth-") || lk == "x-reader" {
			out[k] = v
		}
	}
	return out
}

func healthcheck() error {
	c := http.Client{Timeout: 3 * time.Second}
	resp, err := c.Get("http://127.0.0.1" + listenAddr + "/healthz")
	if err != nil {
		return err
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("health check answered %d", resp.StatusCode)
	}
	return nil
}

func sortedCopy(s []string) []string {
	out := append([]string(nil), s...)
	sort.Strings(out)
	return out
}
