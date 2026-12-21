package main

// Handbook case HB-007, regression-mining register CRM-007: the signed
// identity is mandatory. From a throwaway container on the gateway's and
// Drafts' networks, the check asks the gateway's /verify for real
// assertions (for Drafts and, as another audience, for Noticeboard), then
// sends Drafts' probe routes the identity headers with a valid assertion and
// with each way an assertion can be wrong, directly, without Caddy. Only the
// valid one may reach the handler, and the public route must receive no
// identity even with a valid assertion. lab.sh assertions runs it; with
// -expect-reject=false it is the negative control's oracle, reporting which
// wrong assertions were accepted.

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

type identityHeaders struct {
	User, Email, Roles, Assertion string
}

// fetchAssertion asks the gateway for the identity it would send app for a
// GET of path by the holder of cookie.
func fetchAssertion(gateway, cookie, app, host, path string) (identityHeaders, error) {
	req, _ := http.NewRequest(http.MethodGet, gateway+"/verify", nil)
	req.Header.Set("Cookie", cookie)
	req.Header.Set("X-Forwarded-Method", "GET")
	req.Header.Set("X-Forwarded-Proto", "https")
	req.Header.Set("X-Forwarded-Host", host)
	req.Header.Set("X-Forwarded-Uri", path)
	req.Header.Set("X-Forwarded-For", "203.0.113.70")
	req.Header.Set("X-Auth-App", app)
	req.Header.Set("X-Auth-Role", "user")
	// A redirect to sign in is the gateway's refusal, never an identity.
	noFollow := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := noFollow.Do(req)
	if err != nil {
		return identityHeaders{}, err
	}
	defer res.Body.Close()
	if res.StatusCode/100 != 2 {
		return identityHeaders{}, fmt.Errorf("/verify for %s answered %d", app, res.StatusCode)
	}
	h := identityHeaders{User: res.Header.Get("Remote-User"), Email: res.Header.Get("Remote-Email"),
		Roles: res.Header.Get("Remote-Roles"), Assertion: res.Header.Get("Remote-Assertion")}
	if h.Assertion == "" || h.Email == "" {
		return h, fmt.Errorf("/verify for %s gave no identity or assertion", app)
	}
	return h, nil
}

// tamperSignature changes one byte of the signature part.
func tamperSignature(tok string) string {
	parts := strings.Split(tok, ".")
	if len(parts) != 3 {
		return tok + "x"
	}
	sig, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil || len(sig) == 0 {
		return tok + "x"
	}
	sig[0] ^= 1
	parts[2] = base64.RawURLEncoding.EncodeToString(sig)
	return strings.Join(parts, ".")
}

// assertionCase is one request sent straight to the app.
type assertionCase struct {
	name   string
	path   string
	h      identityHeaders
	admit  bool // whether the handler may be reached with this identity
	public bool // the public route: the handler must see no identity
}

// assertions runs the cases and returns the number that broke the
// expectation. cookie is the member's at Drafts and otherCookie the
// member's at Noticeboard, since each address holds its own session. expectReject false turns it into the negative control's
// oracle: it then counts the wrong assertions that were admitted, and the
// caller expects at least one.
func assertions(gateway, app, cookie, otherCookie string, expectReject bool, waitExpiry bool) (int, error) {
	good, err := fetchAssertion(gateway, cookie, "drafts", "drafts.lab.example.invalid", "/probe/user/x")
	if err != nil {
		return 0, err
	}
	other, err := fetchAssertion(gateway, otherCookie, "noticeboard", "noticeboard.lab.example.invalid", "/notes")
	if err != nil {
		return 0, err
	}
	with := func(f func(*identityHeaders)) identityHeaders { h := good; f(&h); return h }
	cases := []assertionCase{
		{name: "valid assertion (positive control)", path: "/probe/user/x", h: good, admit: true},
		{name: "no assertion", path: "/probe/user/x", h: with(func(h *identityHeaders) { h.Assertion = "" })},
		{name: "an assertion that is not one", path: "/probe/user/x", h: with(func(h *identityHeaders) { h.Assertion = "forged" })},
		{name: "signature changed by one bit", path: "/probe/user/x", h: with(func(h *identityHeaders) { h.Assertion = tamperSignature(h.Assertion) })},
		{name: "assertion issued for another app (Noticeboard)", path: "/probe/user/x", h: with(func(h *identityHeaders) { h.Assertion = other.Assertion })},
		{name: "headers name another person", path: "/probe/user/x", h: with(func(h *identityHeaders) { h.Email = adminEmail; h.User = adminEmail })},
		{name: "headers claim more roles", path: "/probe/user/x", h: with(func(h *identityHeaders) { h.Roles = "admin,user" })},
		{name: "headers claim more roles, at the admin route", path: "/probe/admin/x", h: with(func(h *identityHeaders) { h.Roles = "admin,user" })},
		{name: "valid assertion at the public route", path: "/probe/public/x", h: good, admit: true, public: true},
	}
	if waitExpiry {
		cases = append(cases, assertionCase{name: "expired assertion", path: "/probe/user/x", h: good})
	}
	failed, wrongAdmitted := 0, 0
	for _, c := range cases {
		if c.name == "expired assertion" {
			fmt.Println("  ..    waiting 100 seconds for the valid assertion to expire")
			time.Sleep(100 * time.Second)
		}
		req, _ := http.NewRequest(http.MethodGet, app+c.path, nil)
		for k, v := range map[string]string{"Remote-User": c.h.User, "Remote-Email": c.h.Email, "Remote-Roles": c.h.Roles, "Remote-Assertion": c.h.Assertion} {
			if v != "" {
				req.Header.Set(k, v)
			}
		}
		res, err := http.DefaultClient.Do(req)
		if err != nil {
			return failed, err
		}
		body, _ := io.ReadAll(io.LimitReader(res.Body, 1<<16))
		res.Body.Close()
		var p probeReply
		reached := res.StatusCode == 200 && json.Unmarshal(body, &p) == nil && p.Handler != ""
		ok := true
		switch {
		case c.public:
			ok = reached && p.Email == "" && len(p.Roles) == 0
		case c.admit:
			ok = reached && p.Email == good.Email
		default:
			ok = !reached
			if reached {
				wrongAdmitted++
			}
		}
		what := fmt.Sprintf("%d", res.StatusCode)
		if reached {
			what += fmt.Sprintf(", handler %s as %q with roles %v", p.Handler, p.Email, p.Roles)
		}
		if expectReject {
			if ok {
				fmt.Printf("  ok    %s (%s)\n", c.name, what)
			} else {
				failed++
				fmt.Printf("  FAIL  %s (%s)\n", c.name, what)
			}
		} else {
			fmt.Printf("  ..    %s (%s)\n", c.name, what)
		}
	}
	if !expectReject {
		fmt.Printf("  the oracle saw %d wrong assertion(s) admitted\n", wrongAdmitted)
		if wrongAdmitted == 0 {
			return 1, nil
		}
		return 0, nil
	}
	return failed, nil
}
