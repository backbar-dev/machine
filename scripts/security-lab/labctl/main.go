// Command labctl seeds the security lab and runs its smoke test
// (docs/security-lab.md). scripts/security-lab/lab.sh runs it. Beyond Go's
// standard library it uses only the gateway's software passkey
// authenticator, passkey/softauthn, which cmd/softpasskey wraps.
//
//	labctl seed  -state FILE   sign the member and the administrator in by
//	                           code, add the synthetic records and the
//	                           member's passkey, and write FILE; the roles and
//	                           the administrator's authenticator come from the
//	                           gateway's own -seed, which lab.sh runs first
//	labctl smoke -state FILE   sign a member in through a captured code and
//	                           with the passkey, reach the owned-records app,
//	                           pass the admin door with the seeded
//	                           authenticator, and check the refusals listed
//	                           in smoke.go
//	labctl differential -state FILE -corpus FILE [-out FILE] [-baseline FILE]
//	                           send the request-interpretation corpus through
//	                           the lab's real chain and check what reached the
//	                           probe handlers (differential.go)
//	labctl totp SECRET         print the current authenticator code
//	labctl mail-certs DIR      write the lab's mail certificate authority,
//	                           and Mailpit's certificate and key
//	labctl spki CERT           print a certificate's public-key hash, for
//	                           Chrome's --ignore-certificate-errors-spki-list
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"time"
)

// The lab's identities. Every address is in example.invalid, which can
// never receive mail; the lab's mail goes to Mailpit only.
const (
	adminEmail    = "admin@example.invalid"
	memberEmail   = "member@example.invalid"
	outsiderEmail = "outsider@example.invalid"
)

// identity is one seeded identity, as lab.sh status prints it.
type identity struct {
	Email string `json:"email"`
	Holds string `json:"holds"`
}

// state is what seed writes and smoke and lab.sh status read.
type state struct {
	Domain     string     `json:"domain"`
	Port       int        `json:"port"`
	Identities []identity `json:"identities"`
	// TOTPSecret is the administrator's authenticator key, which lab.sh
	// made and the gateway's -seed stored. It is for this lab only.
	TOTPSecret string `json:"totp_secret"`
	// Passkey is the member's passkey credential file, which holds its
	// private key in the clear and belongs to this lab only.
	Passkey string `json:"passkey"`
	// AdminDraft is the id of a draft the administrator owns, which the
	// member must not be able to delete.
	AdminDraft string    `json:"admin_draft"`
	SeededAt   time.Time `json:"seeded_at"`
}

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	cmd, args := os.Args[1], os.Args[2:]
	switch cmd {
	case "totp", "mail-certs", "spki":
		if len(args) != 1 {
			usage()
		}
		var out string
		var err error
		switch cmd {
		case "totp":
			out, err = totpCode(args[0], time.Now())
		case "mail-certs":
			err = mailCerts(args[0])
		case "spki":
			out, err = spki(args[0])
		}
		if err != nil {
			fail(err)
		}
		if out != "" {
			fmt.Println(out)
		}
		return
	}
	if cmd == "assertions" {
		fs := flag.NewFlagSet(cmd, flag.ExitOnError)
		gw := fs.String("gateway", "http://auth:8080", "the gateway, on its own network")
		app := fs.String("app", "http://drafts:8080", "the app, on its own network")
		cookie := fs.String("cookie", "", "the member's Cookie header at Drafts")
		otherCookie := fs.String("other-cookie", "", "the member's Cookie header at Noticeboard")
		expect := fs.Bool("expect-reject", true, "false: the negative control's oracle")
		wait := fs.Bool("wait-expiry", false, "also wait for an assertion to expire and try it")
		_ = fs.Parse(args)
		failed, err := assertions(*gw, *app, *cookie, *otherCookie, *expect, *wait)
		if err != nil {
			fail(err)
		}
		if failed > 0 {
			os.Exit(1)
		}
		return
	}
	fs := flag.NewFlagSet(cmd, flag.ExitOnError)
	stateFile := fs.String("state", "", "the lab's state file")
	domain := fs.String("domain", "", "the lab's domain")
	port := fs.Int("port", 0, "the port the lab's Caddy listens on, on 127.0.0.1")
	ca := fs.String("ca", "", "Caddy's root certificate")
	secret := fs.String("totp-secret", "", "the administrator's authenticator key, as seeded (seed)")
	passkey := fs.String("passkey", "", "where the member's passkey credential is written (seed)")
	corpus := fs.String("corpus", "", "the request-interpretation corpus (differential)")
	out := fs.String("out", "", "where the outcomes are written (differential)")
	baseline := fs.String("baseline", "", "an earlier -out to compare with (differential)")
	n := fs.Int("n", 2000, "requests (isolation)")
	workers := fs.Int("workers", 16, "concurrent workers (isolation)")
	skipSignOut := fs.Bool("skip-sign-out", false, "the negative control: never sign out (sessions)")
	as := fs.String("as", "member", "who signs in: member or admin (session-cookie)")
	cookieHost := fs.String("host", "drafts", "the lab host whose cookies session-cookie prints, such as drafts or auth")
	_ = fs.Parse(args)
	if *stateFile == "" || *domain == "" || *port == 0 || *ca == "" {
		usage()
	}
	l, err := newLab(*domain, *port, *ca)
	if err != nil {
		fail(err)
	}
	switch cmd {
	case "seed":
		if *secret == "" || *passkey == "" {
			usage()
		}
		st, err := seed(l, *secret, *passkey)
		if err != nil {
			fail(err)
		}
		data, _ := json.MarshalIndent(st, "", "  ")
		if err := os.WriteFile(*stateFile, append(data, '\n'), 0o600); err != nil {
			fail(err)
		}
	case "smoke":
		data, err := os.ReadFile(*stateFile)
		if err != nil {
			fail(err)
		}
		var st state
		if err := json.Unmarshal(data, &st); err != nil {
			fail(err)
		}
		if failed := smoke(l, st); failed > 0 {
			fmt.Printf("security lab smoke test: %d check(s) failed\n", failed)
			os.Exit(1)
		}
		fmt.Println("security lab smoke test: every check passed")
	case "isolation", "cache", "sessions", "artifacts":
		if data, err := os.ReadFile(*stateFile); err == nil {
			var st state
			if json.Unmarshal(data, &st) == nil {
				memberPasskey = st.Passkey
			}
		}
		var failed int
		var err error
		switch cmd {
		case "isolation":
			failed, err = isolation(l, *n, *workers)
		case "cache":
			failed, err = cacheHeaders(l)
		case "sessions":
			failed, err = sessions(l, *skipSignOut)
		case "artifacts":
			failed, err = artifacts(l)
		}
		if err != nil {
			fail(err)
		}
		if failed > 0 {
			fmt.Printf("%s: %d check(s) failed\n", cmd, failed)
			os.Exit(1)
		}
		fmt.Printf("%s: every check passed\n", cmd)
	case "session-cookie":
		if data, err := os.ReadFile(*stateFile); err == nil {
			var st state
			if json.Unmarshal(data, &st) == nil {
				memberPasskey = st.Passkey
			}
		}
		b := l.newBrowser()
		who := memberEmail
		if *as == "admin" {
			who = adminEmail
		}
		if err := signInAs(l, b, who); err != nil {
			fail(err)
		}
		fmt.Println(cookieAt(b, *cookieHost))
	case "differential":
		if *corpus == "" {
			usage()
		}
		failed, err := differential(l, *corpus, *out, *baseline)
		if err != nil {
			fail(err)
		}
		if failed > 0 {
			fmt.Printf("request-interpretation differential: %d request(s) broke an invariant\n", failed)
			os.Exit(1)
		}
		fmt.Println("request-interpretation differential: every invariant held")
	default:
		usage()
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, "usage: labctl seed|smoke|differential -state FILE -domain D -port P -ca FILE [-totp-secret K -passkey FILE] | labctl totp SECRET | labctl mail-certs DIR | labctl spki CERT")
	os.Exit(2)
}

func fail(err error) {
	fmt.Fprintln(os.Stderr, "labctl:", err)
	os.Exit(2)
}
