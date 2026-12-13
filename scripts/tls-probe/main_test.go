package main

import (
	"crypto/tls"
	"net"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// server starts a TLS 1.3 server that accepts only the given groups.
func server(t *testing.T, curves []tls.CurveID) string {
	t.Helper()
	s := httptest.NewUnstartedServer(nil)
	s.TLS = &tls.Config{MinVersion: tls.VersionTLS13, CurvePreferences: curves}
	s.StartTLS()
	t.Cleanup(s.Close)
	return s.Listener.Addr().String()
}

func TestHybridServerPasses(t *testing.T) {
	addr := server(t, []tls.CurveID{tls.X25519MLKEM768, tls.X25519})
	if err := probe(addr, "example.com", true, 5*time.Second); err != nil {
		t.Fatalf("a server offering the hybrid failed: %v", err)
	}
}

func TestClassicalServerFails(t *testing.T) {
	addr := server(t, []tls.CurveID{tls.X25519})
	err := probe(addr, "example.com", true, 5*time.Second)
	if err == nil || !strings.Contains(err.Error(), "offering only X25519MLKEM768 failed") {
		t.Fatalf("a classical-only server: want a handshake failure, got %v", err)
	}
}

func TestTLS12ServerFails(t *testing.T) {
	s := httptest.NewUnstartedServer(nil)
	s.TLS = &tls.Config{MaxVersion: tls.VersionTLS12}
	s.StartTLS()
	defer s.Close()
	if err := probe(s.Listener.Addr().String(), "example.com", true, 5*time.Second); err == nil {
		t.Fatal("a TLS 1.2 server passed")
	}
}

func TestCertificateVerifiedByDefault(t *testing.T) {
	addr := server(t, []tls.CurveID{tls.X25519MLKEM768})
	err := probe(addr, "example.com", false, 5*time.Second)
	if err == nil || !strings.Contains(err.Error(), "certificate") {
		t.Fatalf("an untrusted certificate: want a certificate error, got %v", err)
	}
}

func TestNothingListeningFails(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := l.Addr().String()
	l.Close()
	if err := probe(addr, "example.com", true, time.Second); err == nil {
		t.Fatal("a closed port passed")
	}
}

func TestArguments(t *testing.T) {
	if err := run(nil); err == nil || !strings.Contains(err.Error(), "usage") {
		t.Fatalf("no arguments: want usage, got %v", err)
	}
	addr := server(t, []tls.CurveID{tls.X25519MLKEM768})
	if err := run([]string{"-insecure", addr, "example.com"}); err != nil {
		t.Fatalf("host:port and a server name: %v", err)
	}
}
