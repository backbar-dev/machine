package main

import (
	"fmt"
	"net/http"
	"strings"
)

// forged are identity headers a client might send to pass as someone else.
// Caddy's guards delete each one before they ask the gateway.
var forged = map[string]string{
	"Remote-User":      adminEmail,
	"Remote-Email":     adminEmail,
	"Remote-Roles":     "admin",
	"Remote-Groups":    "admin",
	"Remote-Assertion": "forged",
	"X-Auth-App":       "drafts",
	"X-Auth-Role":      "user",
}

// smoke signs a member in through a captured code and checks the lab's
// trust boundary from outside, as a reviewer starts: the gateway refuses
// anyone without a session, the member reaches their own records and no one
// else's, and the admin route refuses the member. It returns the number of
// failed checks.
func smoke(l *lab, st state) int {
	failed := 0
	check := func(ok bool, what string, r reply) {
		if ok {
			fmt.Printf("  ok    %s (%s)\n", what, r)
			return
		}
		failed++
		fmt.Printf("  FAIL  %s (%s)\n", what, r)
	}
	must := func(r reply, err error) reply {
		if err != nil {
			failed++
			fmt.Printf("  FAIL  %v\n", err)
		}
		return r
	}

	fmt.Println("security lab smoke test: nobody signed in")
	anon := l.newBrowser()
	r := must(anon.get(l.url("drafts", "/drafts")))
	check(strings.HasPrefix(r.location, l.url("auth", "/login")), "the drafts page sends a visitor to sign in", r)
	r = must(anon.do(http.MethodGet, l.url("drafts", "/drafts"), nil, forged))
	check(strings.HasPrefix(r.location, l.url("auth", "/login")), "forged identity headers do not pass the gateway", r)
	r = must(anon.get(l.url("handbook", "/")))
	check(strings.HasPrefix(r.location, l.url("auth", "/login")), "the protected static site sends a visitor to sign in", r)

	fmt.Println("security lab smoke test: the member signs in through a captured code")
	member := l.newBrowser()
	if err := member.signIn("drafts", "/drafts", memberEmail); err != nil {
		failed++
		fmt.Printf("  FAIL  signing the member in: %v\n", err)
		return failed
	}
	fmt.Println("  ok    the member signed in with the code read from the captured mail")

	r = must(member.get(l.url("drafts", "/drafts")))
	check(r.status == http.StatusOK && strings.Contains(r.body, "lab-member-draft"), "the member reaches the owned-records app and sees their own draft", r)
	check(!strings.Contains(r.body, "lab-admin-draft"), "the member does not see the administrator's draft", r)

	r = must(member.get(l.url("drafts", "/admin")))
	check(l.refusedByGateway(r) && !strings.Contains(r.body, "Administration"), "the gateway refuses the member on the admin route", r)
	r = must(member.do(http.MethodGet, l.url("drafts", "/admin"), nil, forged))
	check(l.refusedByGateway(r) && !strings.Contains(r.body, "Administration"), "forged identity headers do not open the admin route", r)

	if st.AdminDraft != "" {
		r = must(member.post("drafts", "/drafts/"+st.AdminDraft+"/delete", nil))
		check(r.status == http.StatusNotFound, "the app answers the member's delete of the administrator's draft as not found", r)
	}

	r = must(member.get(l.url("handbook", "/staff/")))
	check(r.status == http.StatusOK, "the member, signed in as a person, opens the static site's signed-in section", r)
	r = must(member.get(l.url("noticeboard", "/notes")))
	check(r.status == http.StatusOK && strings.Contains(r.body, "lab-notice"), "the member, as a guest, reaches the public app", r)

	if st.Passkey != "" {
		fmt.Println("security lab smoke test: the member signs in with a passkey")
		pk := l.newBrowser()
		if err := passkeySignIn(pk, st.Passkey, l.url("drafts", "/drafts")); err != nil {
			failed++
			fmt.Printf("  FAIL  signing the member in with the passkey: %v\n", err)
		} else {
			fmt.Println("  ok    the member signed in with the passkey from the software authenticator")
			r = must(pk.get(l.url("drafts", "/drafts")))
			check(r.status == http.StatusOK && strings.Contains(r.body, "lab-member-draft"), "the passkey's session reaches the member's own drafts", r)
		}
	}

	if st.TOTPSecret != "" {
		fmt.Println("security lab smoke test: the administrator passes the admin door with the seeded authenticator")
		admin := l.newBrowser()
		if err := admin.signIn("drafts", "/admin", adminEmail); err != nil {
			failed++
			fmt.Printf("  FAIL  signing the administrator in: %v\n", err)
			return failed
		}
		r = must(admin.get(l.url("drafts", "/admin")))
		check(r.status == http.StatusOK, "the administrator reaches the Drafts admin route", r)
		door, err := adminDoor(admin, st.TOTPSecret)
		if err != nil {
			failed++
			fmt.Printf("  FAIL  %v\n", err)
		} else {
			check(door.status == http.StatusOK, "the gateway's admin pages open after a code from the seeded authenticator", door)
		}
	}
	return failed
}
