package main

import (
	"context"
	"crypto/hmac"
	"crypto/sha1" //nolint:gosec // TOTP (RFC 6238) is defined over HMAC-SHA1, as the gateway uses it.
	"encoding/base32"
	"encoding/binary"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"

	"github.com/backbar-dev/interlock/passkey/softauthn"
)

// seed adds the lab's synthetic records and the member's passkey through
// the apps' and the gateway's own pages, as the people would. The roles and
// the administrator's authenticator were written before the gateway first
// started, by the gateway's own -seed, from the file lab.sh writes.
func seed(l *lab, totpSecret, passkeyFile string) (state, error) {
	st := state{Domain: l.domain, Port: l.port, SeededAt: time.Now().UTC(), TOTPSecret: totpSecret, Passkey: passkeyFile}
	st.Identities = []identity{
		{adminEmail, "the gateway's administrator (email code, then the authenticator below); Drafts: Administrator; Lab handbook: User"},
		{memberEmail, "Drafts: User; Lab handbook: User; Noticeboard: User, as a guest; a passkey (below)"},
		{outsiderEmail, "no role anywhere; Noticeboard: User, as a guest"},
	}

	fmt.Println("labctl: signing the member and the administrator in, through captured codes")
	member := l.newBrowser()
	if err := member.signIn("drafts", "/drafts", memberEmail); err != nil {
		return st, fmt.Errorf("signing the member in: %w", err)
	}
	admin := l.newBrowser()
	if err := admin.signIn("drafts", "/drafts", adminEmail); err != nil {
		return st, fmt.Errorf("signing the administrator in: %w", err)
	}

	fmt.Println("labctl: adding the synthetic records")
	if err := addDraft(member, "Synthetic draft kept by member@example.invalid (lab-member-draft)"); err != nil {
		return st, err
	}
	if err := addDraft(admin, "Synthetic draft kept by admin@example.invalid (lab-admin-draft)"); err != nil {
		return st, err
	}
	page, err := admin.get(l.url("drafts", "/drafts"))
	if err != nil {
		return st, err
	}
	m := regexp.MustCompile(`action="/drafts/(\d+)/delete"`).FindStringSubmatch(page.body)
	if page.status != http.StatusOK || m == nil {
		return st, fmt.Errorf("the administrator's drafts page answered %s with no draft", page)
	}
	st.AdminDraft = m[1]
	if r, err := member.post("noticeboard", "/notes", url.Values{"body": {"Synthetic notice from the security lab (lab-notice)"}}); err != nil || r.status != http.StatusSeeOther {
		return st, fmt.Errorf("adding a notice: %v %s", err, r)
	}

	fmt.Println("labctl: adding a passkey for the member, with the gateway's software authenticator")
	if err := registerPasskey(member, passkeyFile); err != nil {
		return st, fmt.Errorf("adding the member's passkey: %w", err)
	}
	return st, nil
}

func addDraft(b *browser, body string) error {
	r, err := b.post("drafts", "/drafts", url.Values{"body": {body}})
	if err != nil {
		return err
	}
	if r.status != http.StatusSeeOther {
		return fmt.Errorf("saving a draft answered %s: %.300s", r, r.body)
	}
	return nil
}

// registerPasskey adds a phone's passkey on Your passkeys with the
// browser's fresh session, as cmd/softpasskey register does, and keeps the
// credential in file, which softauthn creates exclusively and privately.
func registerPasskey(b *browser, file string) error {
	if err := softauthn.Reserve(file); err != nil {
		return err
	}
	g := &softauthn.Gateway{Origin: b.lab.origin("auth"), Client: b.c}
	a := softauthn.New()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	rpID, err := g.RegisterHere(ctx, a, false)
	if err != nil {
		return err
	}
	cred, err := a.Credential(rpID, g.Origin)
	if err != nil {
		return err
	}
	return cred.Save(file)
}

// passkeySignIn signs a browser in with the passkey in file, as
// cmd/softpasskey login does, leaves the session in its jar, and hands the
// browser a session at each app host. A sign-in page that names another
// relying party is refused.
func passkeySignIn(b *browser, file, rd string) error {
	cred, err := softauthn.LoadCredential(file)
	if err != nil {
		return err
	}
	a, err := cred.Authenticator()
	if err != nil {
		return err
	}
	g := &softauthn.Gateway{Origin: b.lab.origin("auth"), Client: b.c, RPID: cred.RPID}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if _, err := g.SignIn(ctx, a, rd); err != nil {
		return err
	}
	if a.Counter != cred.Counter {
		cred.Counter = a.Counter
		if err := cred.Save(file); err != nil {
			return err
		}
	}
	return b.enterApps()
}

// adminDoor passes the gateway's admin door with a code from the
// administrator's seeded authenticator, and returns what the admin pages
// then answer.
func adminDoor(admin *browser, secret string) (reply, error) {
	authURL := admin.lab.url("auth", "")
	r, err := admin.get(authURL + "/admin/")
	if err != nil {
		return r, err
	}
	if !strings.HasPrefix(r.location, authURL+"/totp?rd=") {
		return r, fmt.Errorf("the admin pages answered %s, not the authenticator door", r)
	}
	page, err := admin.get(r.location)
	if err != nil {
		return page, err
	}
	code, err := totpCode(secret, time.Now())
	if err != nil {
		return reply{}, err
	}
	form := hidden(page.body)
	form.Set("code", code)
	if r, err := admin.submit("/totp", form); err != nil || r.status >= 400 {
		return r, fmt.Errorf("entering the authenticator code: %v %s", err, r)
	}
	return admin.get(authURL + "/admin/")
}

// totpCode is the six-digit RFC 6238 code for a base32 secret at t:
// HMAC-SHA1 over 30-second steps, as the gateway checks it.
func totpCode(secret string, t time.Time) (string, error) {
	secret = strings.ToUpper(strings.ReplaceAll(strings.TrimSpace(secret), " ", ""))
	if n := len(secret) % 8; n != 0 {
		secret += strings.Repeat("=", 8-n)
	}
	key, err := base32.StdEncoding.DecodeString(secret)
	if err != nil {
		return "", fmt.Errorf("the authenticator key is not base32: %w", err)
	}
	var msg [8]byte
	binary.BigEndian.PutUint64(msg[:], uint64(t.Unix()/30))
	mac := hmac.New(sha1.New, key)
	mac.Write(msg[:])
	sum := mac.Sum(nil)
	off := sum[len(sum)-1] & 0xf
	v := binary.BigEndian.Uint32(sum[off:off+4]) & 0x7fffffff
	return fmt.Sprintf("%06d", v%1_000_000), nil
}
