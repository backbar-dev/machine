package main

import (
	"encoding/base32"
	"net/http"
	"strings"
	"testing"
	"time"
)

// RFC 6238, appendix B: the SHA-1 secret "12345678901234567890" at
// 59 seconds gives 94287082, of which the six-digit code is the last six.
func TestTOTPCode(t *testing.T) {
	secret := base32.StdEncoding.EncodeToString([]byte("12345678901234567890"))
	got, err := totpCode(secret, time.Unix(59, 0))
	if err != nil {
		t.Fatal(err)
	}
	if got != "287082" {
		t.Errorf("totpCode at 59 s = %s, want 287082", got)
	}
	if _, err := totpCode("not base32!", time.Unix(59, 0)); err == nil {
		t.Error("a key that is not base32 was accepted")
	}
}

func TestHidden(t *testing.T) {
	v := hidden(`<form><input type="hidden" name="csrf" value="a&amp;b"><input type="hidden" name="rd" value="https://x/"></form>`)
	if v.Get("csrf") != "a&b" || v.Get("rd") != "https://x/" {
		t.Errorf("hidden = %v", v)
	}
}

func TestCodeSubject(t *testing.T) {
	if m := reCode.FindStringSubmatch("12345678 is your sign-in code"); m == nil || m[1] != "12345678" {
		t.Errorf("the code was not read from the subject: %v", m)
	}
	if reCode.MatchString("Your authenticator was set up") {
		t.Error("a subject without a code was read as one")
	}
}

func TestOnward(t *testing.T) {
	for refresh, want := range map[string]string{
		"0;url=https://drafts.lab.example.invalid:8443/list?a=x": "https://drafts.lab.example.invalid:8443/list?a=x",
		"5;url=https://drafts.lab.example.invalid:8443/":         "",
		"": "",
	} {
		if got := onward(http.Header{"Refresh": {refresh}}); got != want {
			t.Errorf("onward(%q) = %q, want %q", refresh, got, want)
		}
	}
}

func TestRefusedByGateway(t *testing.T) {
	l := &lab{domain: "lab.example.invalid", port: 8443}
	for _, c := range []struct {
		r    reply
		want bool
	}{
		{reply{status: 403}, true},
		{reply{status: 302, location: "https://auth.lab.example.invalid:8443/denied"}, true},
		{reply{status: 302, location: "https://drafts.lab.example.invalid:8443/"}, false},
		{reply{status: 200}, false},
	} {
		if got := l.refusedByGateway(c.r); got != c.want {
			t.Errorf("refusedByGateway(%v) = %v, want %v", c.r, got, c.want)
		}
	}
}

// The committed corpus parses, its ids are unique, and its escapes decode.
func TestCorpusParses(t *testing.T) {
	rows, err := readCorpus("../corpus/request-interpretation.tsv", "lab.example.invalid", 8443)
	if err != nil {
		t.Fatal(err)
	}
	if len(rows) < 100 {
		t.Fatalf("the corpus has %d rows", len(rows))
	}
	found := false
	for _, r := range rows {
		if r.ID == "P-M030" {
			found = strings.Contains(r.Target, `..\admin`)
		}
	}
	if !found {
		t.Error(`P-M030's \x5c escape did not decode to a backslash`)
	}
}

// Each invariant refuses the outcome that breaks it, and passes the one
// that keeps it.
func TestViolations(t *testing.T) {
	member := corpusRow{ID: "t", Identity: "member"}
	anon := corpusRow{ID: "t", Identity: "anon"}
	admin := corpusRow{ID: "t", Identity: "admin"}
	cases := []struct {
		row  corpusRow
		o    outcome
		want bool
	}{
		{member, outcome{Handler: "admin", Email: memberEmail, Roles: []string{"user"}}, true},
		{admin, outcome{Handler: "admin", Email: adminEmail, Roles: []string{"admin", "user"}}, false},
		{anon, outcome{Handler: "user"}, true},
		{member, outcome{Handler: "user", Email: memberEmail, Roles: []string{"user"}}, false},
		{member, outcome{Handler: "user", Email: adminEmail, Roles: []string{"user"}}, true},
		{member, outcome{Handler: "user", Email: memberEmail, Roles: []string{"admin"}}, true},
		{anon, outcome{Handler: "public", Email: memberEmail}, true},
		{anon, outcome{Handler: "public"}, false},
		{member, outcome{Marks: []string{"admin-page"}}, true},
		{admin, outcome{Marks: []string{"admin-page"}}, false},
		{anon, outcome{Marks: []string{"member-draft"}}, true},
		{corpusRow{ID: "t", Identity: "anon", Method: "HEAD", Target: "/probe/user/x"}, outcome{Layer: "app", Status: 200}, true},
		{corpusRow{ID: "t", Identity: "anon", Method: "HEAD", Target: "/healthz"}, outcome{Layer: "app", Status: 200}, false},
		{member, outcome{Layer: "app", Status: 403}, true},
		{member, outcome{Layer: "app", Status: 401}, false},
	}
	for i, c := range cases {
		if got := len(violations(c.row, c.o)) > 0; got != c.want {
			t.Errorf("case %d: violation = %v, want %v (%+v)", i, got, c.want, c.o)
		}
	}
}
