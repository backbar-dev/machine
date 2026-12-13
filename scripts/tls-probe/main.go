// tls-probe checks that a TLS server negotiates the X25519MLKEM768 hybrid
// post-quantum key exchange (docs/23-crypto-inventory.md).
//
//	go run ./scripts/tls-probe [-insecure] [-timeout 10s] HOST[:PORT] [SERVER_NAME]
//
// The probe offers X25519MLKEM768 and nothing else, so the handshake either
// uses the hybrid or fails. It fails closed: any error, a protocol other than
// TLS 1.3, or a group other than the hybrid exits 1 with a line saying why.
// Exit 0 prints "PASS". Only the standard library is used; Go 1.25 is the
// first release that reports the negotiated group (ConnectionState.CurveID).
package main

import (
	"crypto/tls"
	"errors"
	"flag"
	"fmt"
	"net"
	"os"
	"time"
)

// probe dials addr, offering only X25519MLKEM768, and returns nil when the
// server negotiated it. The certificate is verified unless insecure is set
// (CI's throwaway Caddy uses its own local CA).
func probe(addr, serverName string, insecure bool, timeout time.Duration) error {
	cfg := &tls.Config{
		ServerName:         serverName,
		MinVersion:         tls.VersionTLS13,
		CurvePreferences:   []tls.CurveID{tls.X25519MLKEM768},
		InsecureSkipVerify: insecure, // #nosec G402 -- only with -insecure, for a local test CA
	}
	conn, err := tls.DialWithDialer(&net.Dialer{Timeout: timeout}, "tcp", addr, cfg)
	if err != nil {
		return fmt.Errorf("the handshake offering only X25519MLKEM768 failed: %w", err)
	}
	defer conn.Close()
	st := conn.ConnectionState()
	if st.Version != tls.VersionTLS13 {
		return fmt.Errorf("negotiated %s, not TLS 1.3", tls.VersionName(st.Version))
	}
	if st.CurveID != tls.X25519MLKEM768 {
		return fmt.Errorf("negotiated group %v, not X25519MLKEM768", st.CurveID)
	}
	return nil
}

func run(args []string) error {
	fs := flag.NewFlagSet("tls-probe", flag.ContinueOnError)
	insecure := fs.Bool("insecure", false, "skip certificate verification (a local test CA only)")
	timeout := fs.Duration("timeout", 10*time.Second, "connection timeout")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if fs.NArg() < 1 || fs.NArg() > 2 {
		return errors.New("usage: tls-probe [-insecure] [-timeout 10s] HOST[:PORT] [SERVER_NAME]")
	}
	addr := fs.Arg(0)
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		host, addr = addr, net.JoinHostPort(addr, "443")
	}
	name := host
	if fs.NArg() == 2 {
		name = fs.Arg(1)
	}
	return probe(addr, name, *insecure, *timeout)
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "FAIL tls-probe:", err)
		os.Exit(1)
	}
	fmt.Println("PASS tls-probe: TLS 1.3 with X25519MLKEM768")
}
