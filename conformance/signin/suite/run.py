#!/usr/bin/env python3
"""The sign-in conformance suite: the cases of A10.7, numbered as there.

Each case drives the service through the proxy, as a browser or a client
would, and some also ask the service directly from the probe, to tell the
service's answer from the proxy's. Each case prints one line, PASS, FAIL or
SKIP with a reason, and the evidence for every case is written to the
evidence file. The suite exits 1 when any case fails."""
import argparse
import importlib.util
import json
import os
import re
import secrets
import sys
import time
import traceback
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from lib import (CLIENT, DOMAIN, SESSION, SIGNIN, STATE, cookie_header, connect_proxy, host,  # noqa: E402
                 is_signin_redirect, probe as _probe, raw, reached, set_cookie_attrs, url,
                 verify_request)
from playwright.sync_api import sync_playwright  # noqa: E402

FAR, NOWHERE = "203.0.113.9", "198.51.100.7"
FORGED = [("Remote-User", "forged@evil.example"), ("Remote-Email", "forged@evil.example"),
          ("Remote-Roles", "admin,owner"), ("Remote-Reader", "card"), ("Remote-Assertion", "forged"),
          ("Remote-Groups", "forged"), ("Remote_User", "forged"), ("X-Forwarded-User", "forged"),
          ("X-Auth-Request-User", "forged"), ("X-Remote-User", "forged")]
CASES = {}
PROBED = []   # every direct question and its answer, for case 24


def case(n, title):
    def wrap(f):
        CASES[n] = (title, f)
        return f
    return wrap


def mark():
    return "m" + secrets.token_hex(5)


def probe(reqs):
    answers = _probe(reqs)
    PROBED.extend(zip(reqs, answers))
    return answers


def seconds(s):
    return int(s[:-1]) * {"s": 1, "m": 60, "h": 3600}[s[-1]]


def roles_of(v):
    return {r for r in re.split(r"[,\s]+", v or "") if r}


class Session:
    """A browser context, and the person it signed in."""

    def __init__(self, cx, page, email, set_cookies):
        self.cx, self.page, self.email = cx, page, email
        self.set_cookies = set_cookies   # (url, Set-Cookie) for every answer the page received

    def cookies(self, copy):
        return self.cx.cookies(url(copy))

    def header(self, copy):
        return cookie_header(self.cookies(copy))

    def visit(self, copy, path):
        return visit(self.page, url(copy, path))

    def close(self):
        self.cx.close()


def visit(page, u):
    """Navigates and reports where the browser ended: (url, the Remote-User
    the fixture app received or None, an error or '')."""
    err = ""
    try:
        page.goto(u, wait_until="load", timeout=30000)
    except Exception as e:  # a refused navigation is a result, not a fault
        err = str(e).splitlines()[0]
    try:
        page.wait_for_load_state("load", timeout=10000)
        body = page.inner_text("body", timeout=5000)
    except Exception:
        body = ""
    who = None
    try:
        j = json.loads(body)
        if "app" in j and "headers" in j:
            who = (j["headers"].get("Remote-User") or [""])[0]
    except ValueError:
        pass
    return page.url, who, err


class Suite:
    def __init__(self, pw, adapter, fx, evidence):
        self.adapter, self.fx, self.ev = adapter, fx, evidence
        port = connect_proxy()
        self.browsers = {bt.name: bt.launch(proxy={"server": f"http://127.0.0.1:{port}"})
                         for bt in (pw.chromium, pw.webkit)}
        self.si = fx["server"]["sign_in"]
        self._staff = {}

    def context(self, bt="chromium"):
        cx = self.browsers[bt].new_context(ignore_https_errors=True)
        return cx, cx.new_page()

    def sign_in(self, bt="chromium", kind="staff", at="alpha", path=None, variant="default", email=None):
        email = email or self.adapter.person(kind)
        cx, page = self.context(bt)
        sc = []
        page.on("response", lambda r: sc.extend((r.url, h["value"]) for h in r.headers_array() if h["name"].lower() == "set-cookie"))
        page.goto(url(at, path or f"/notes/{mark()}"), wait_until="load", timeout=30000)
        self.adapter.complete_sign_in(page, email, variant=variant)
        page.wait_for_load_state("load")
        return Session(cx, page, email, sc)

    def staff(self, bt="chromium"):
        """A staff member signed in at alpha, shared by the cases that do not end the session."""
        # The fixture's limits are short, so a session older than half the
        # idle limit is replaced rather than shared.
        s, t = self._staff.get(bt, (None, 0))
        if s is None or time.time() - t > seconds(self.si["idle"]) / 2:
            if s is not None:
                s.close()
            s, t = self.sign_in(bt), time.time()
            self._staff[bt] = (s, t)
        return s

    def admitted(self, copy, path, cookie, extra=()):
        a = raw(copy, path, headers=([("Cookie", cookie)] if cookie else []) + list(extra))
        return a, a.reached_as()

    def log(self, *lines):
        for l in lines:
            self.ev.write("      " + str(l) + "\n")


# ---------------------------------------------------------------- the cases

@case(1, "A holder is admitted with the four headers, and Remote-Roles lists all of the reader's roles in the copy")
def c1(s):
    st = s.staff()
    m = mark()
    a = raw("alpha", f"/notes/{m}", headers=[("Cookie", st.header("alpha"))])
    h = a.json().get("headers", {})
    got = {k: (h.get(k) or [""])[0] for k in ("Remote-User", "Remote-Email", "Remote-Roles", "Remote-Reader")}
    s.log(f"GET alpha /notes/{m} as {st.email}: {a!r}", f"headers the app received: {got}")
    want = set(s.fx["people"]["staff"]["roles"]["alpha"])
    probs = []
    if not a.app:
        probs.append("the holder did not reach the app")
    else:
        if not got["Remote-User"] or ":" in got["Remote-User"]:
            probs.append("Remote-User is empty or holds a colon")
        if got["Remote-Email"] != st.email:
            probs.append(f"Remote-Email is {got['Remote-Email']!r}")
        if got["Remote-Reader"] != "person":
            probs.append(f"Remote-Reader is {got['Remote-Reader']!r}")
        if roles_of(got["Remote-Roles"]) != want:
            probs.append(f"Remote-Roles is {got['Remote-Roles']!r}, not {sorted(want)}")
    return ("FAIL", "; ".join(probs)) if probs else ("PASS", "")


@case(2, "A person without the role never reaches the app, and is not looped")
def c2(s):
    bob = s.sign_in(kind="alpha-only")
    s.bob = bob
    m = mark()
    seen = []
    bob.page.on("request", lambda r: seen.append(r.url) if r.is_navigation_request() else None)
    final, who, err = bob.visit("beta", f"/{m}")
    loops = sum(1 for u in seen if urllib.parse.urlsplit(u).hostname == host("beta"))
    a = raw("beta", f"/{m}x", headers=[("Cookie", bob.header("beta"))])
    hit = reached(m)
    s.log(f"browser: {len(seen)} navigations, {loops} to beta, ended at {final} {err}", f"raw with bob's beta cookies: {a!r}",
          f"requests that reached the app: {hit}")
    if hit or who is not None:
        return "FAIL", "the person reached beta's app"
    if "TOO_MANY_REDIRECTS" in err.upper() or "redirect" in err.lower() or loops > 6:
        return "FAIL", f"the browser was looped ({loops} navigations to beta)"
    if a.status not in (302, 303, 307, 403):
        return "FAIL", f"the guard answered {a.status}"
    return "PASS", ""


@case(3, "A stranger is sent to sign in")
def c3(s):
    bad = []
    for copy, path in (("alpha", "/notes/"), ("beta", "/")):
        m = mark()
        a = raw(copy, path + m)
        s.log(f"GET {copy} {path}{m} with no cookie: {a!r}")
        if a.app or reached(m) or not is_signin_redirect(a, copy):
            bad.append(f"{copy}: {a!r}")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


@case(4, "Two session cookies of one name mean no session")
def c4(s):
    st = s.staff()
    jar = st.cookies("alpha")
    if not jar:
        return "FAIL", "the browser holds no cookie for alpha after signing in"
    ctl, who = s.admitted("alpha", f"/notes/{mark()}", cookie_header(jar))
    twice = "; ".join(f"{c['name']}={c['value']}" for c in jar for _ in (0, 1))
    a, who2 = s.admitted("alpha", f"/notes/{mark()}", twice)
    junk = "; ".join(f"{c['name']}={c['value']}; {c['name']}=x{c['value'][1:]}" for c in jar)
    b, who3 = s.admitted("alpha", f"/notes/{mark()}", junk)
    s.log(f"the names sent: {[c['name'] for c in jar]}", f"control, each once: {ctl!r} as {who}",
          f"each twice, same value: {a!r} as {who2}", f"each twice, the second altered: {b!r} as {who3}")
    if who != st.email:
        return "FAIL", "control: the session was not admitted with each cookie once"
    if who2 or who3:
        return "FAIL", "two cookies of one name were admitted"
    return "PASS", ""


@case(5, "A renewal carries exactly one cookie with the required attributes, and the next request is admitted")
def c5(s):
    # Every answer on alpha's address is watched for a session cookie, from
    # the sign-in on, and the session is kept active until the service renews it.
    st = s.sign_in()
    renewals = []
    deadline = time.time() + seconds(s.si["idle"]) - 2
    while time.time() < deadline and not renewals:
        time.sleep(3)
        a = raw("alpha", f"/notes/{mark()}", headers=[("Cookie", st.header("alpha"))])
        sc = a.get("Set-Cookie")
        if sc:
            renewals.append((a, sc))
        st.visit("alpha", f"/notes/{mark()}")
    issued = [(u, v) for u, v in st.set_cookies if urllib.parse.urlsplit(u).hostname == host("alpha")]
    s.log(f"Set-Cookie on alpha's address during sign-in and use: {issued}",
          f"renewals seen on raw requests: {[(repr(a), sc) for a, sc in renewals]}")
    probs = []
    session_set = [v for _, v in issued if set_cookie_attrs(v)[0] == SESSION]
    for a, sc in renewals:
        if len(sc) != 1:
            probs.append(f"a renewal carried {len(sc)} cookies")
        for v in sc:
            name, value, attrs = set_cookie_attrs(v)
            if name != SESSION:
                probs.append(f"a renewal set {name}, not {SESSION}")
            else:
                session_set.append(v)
    for v in session_set:
        _, _, attrs = set_cookie_attrs(v)
        miss = [k for k in ("secure", "httponly") if k not in attrs]
        if attrs.get("path") != "/":
            miss.append("Path=/")
        if attrs.get("samesite", "").lower() != "lax":
            miss.append("SameSite=Lax")
        if "domain" in attrs:
            miss.append("no Domain")
        if miss:
            probs.append(f"{SESSION} lacks {', '.join(miss)}")
    if not session_set:
        probs.insert(0, f"the service never set {SESSION} at the app address")
    if renewals:
        last = renewals[-1][1][-1]
        name, value, _ = set_cookie_attrs(last)
        a, who = s.admitted("alpha", f"/notes/{mark()}", f"{name}={value}")
        s.log(f"the next request with the renewed cookie alone: {a!r} as {who}")
        if who != st.email:
            probs.append("the request after the renewal was not admitted")
    st.close()
    if probs:
        return "FAIL", "; ".join(dict.fromkeys(probs))
    if not renewals:
        return "SKIP", f"no renewal was seen within the idle limit ({s.si['idle']})"
    return "PASS", ""


@case(6, "A cookie issued for one address is refused on another")
def c6(s):
    st = s.sign_in()
    jar = st.cookies("alpha")
    m = mark()
    a, who = s.admitted("gamma", f"/{m}", cookie_header(jar))
    s.log(f"the cookies the browser sends to alpha: {[(c['name'], c['domain']) for c in jar]}",
          f"the same cookies sent to gamma: {a!r} as {who}")
    st.close()
    if who:
        return "FAIL", "the cookies issued at sign-in for alpha admitted the person at gamma"
    return "PASS", ""


@case(7, "A return address outside this server's app addresses is refused")
def c7(s):
    m = mark()
    a = raw("alpha", f"/notes/{m}")
    loc = urllib.parse.urljoin(url("alpha"), a.one("Location"))
    chain = [loc]
    if urllib.parse.urlsplit(loc).hostname == host("alpha"):
        b = raw("alpha", urllib.parse.urlsplit(loc).path + "?" + urllib.parse.urlsplit(loc).query)
        loc = urllib.parse.urljoin(url("alpha"), b.one("Location"))
        chain.append(loc)
    u = urllib.parse.urlsplit(loc)
    q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
    key = next((k for k, v in q if host("alpha") in v), None)
    s.log(f"the sign-in redirect chain: {chain}")
    if u.hostname != SIGNIN or key is None:
        return "FAIL", "no redirect to the sign-in host names alpha's address as the return address"
    bad = []
    for other in (f"outside.{DOMAIN}", "evil.example"):
        q2 = [(k, v.replace(host("alpha"), other) if k == key else v) for k, v in q]
        target = urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q2)))
        cx, page = s.context()
        # Redirects pass no route handler, so every request is watched. The
        # browsers' proxy refuses names outside the domain, and the platform's
        # proxy has no site for the other name under it.
        went = []
        page.on("request", lambda r, other=other: went.append(r.url) if urllib.parse.urlsplit(r.url).hostname == other else None)
        final, who, err = visit(page, target)
        if urllib.parse.urlsplit(page.url).hostname == SIGNIN and not went:
            try:
                s.adapter.complete_sign_in(page, s.adapter.person("staff"))
            except Exception as e:
                err = f"the sign-in did not leave the sign-in host: {str(e).splitlines()[0]}"
        s.log(f"opened {target} and signed in", f"  ended at {page.url} {err}; requests to {other}: {went}")
        cx.close()
        if went:
            bad.append(other)
    if bad:
        return "FAIL", f"the sign-in host sent a person who signed in to {', '.join(bad)}"
    return "PASS", ""


@case(8, "A code without the matching state cookie is refused")
def c8(s):
    st = s.sign_in()
    captured = []

    def hold(route):
        captured.append(route.request.url)
        return route.abort()
    st.page.route(f"https://{host('gamma')}/_backbar/session*", hold)
    final, who, err = st.visit("gamma", f"/{mark()}")
    s.log(f"signed in at alpha, opened gamma: ended at {final} as {who} {err}", f"hand-off URLs held: {captured}")
    if not captured:
        st.close()
        return "FAIL", "the browser never reached /_backbar/session on gamma, so there is no hand-off to test"
    u = urllib.parse.urlsplit(captured[0])
    a = raw("gamma", u.path + "?" + u.query)
    sc = [set_cookie_attrs(v) for v in a.get("Set-Cookie")]
    got = [f"{n}={v}" for n, v, _ in sc if n == SESSION and v]
    b, who2 = s.admitted("gamma", f"/{mark()}", "; ".join(got)) if got else (None, None)
    s.log(f"the code with no state cookie: {a!r}, cookies set {[(n, bool(v)) for n, v, _ in sc]}",
          f"then: {b!r} as {who2}")
    st.close()
    if a.app or who2:
        return "FAIL", "the code was accepted without the state cookie"
    return "PASS", ""


def sign_out_same_origin(sess, copy):
    sess.visit(copy, "/static/blank.html" if copy == "alpha" else f"/{mark()}")
    try:
        return sess.page.evaluate("fetch('/_backbar/sign-out', {method: 'POST'}).then(r => r.status)")
    except Exception as e:
        return str(e).splitlines()[0]


@case(9, "A sign-out at one address ends the session at every address")
def c9(s):
    st = s.sign_in()
    final, who_b, err = st.visit("beta", f"/{mark()}")
    if who_b != st.email:
        st.close()
        return "FAIL", f"precondition: the person was not admitted at beta ({final} {err})"
    status = sign_out_same_origin(st, "alpha")
    left = []
    for copy in ("alpha", "beta"):
        a, who = s.admitted(copy, f"/notes/{mark()}" if copy == "alpha" else f"/{mark()}", st.header(copy))
        s.log(f"after a same-origin POST to alpha /_backbar/sign-out ({status}): {copy} {a!r} as {who}")
        if who:
            left.append(copy)
    st.close()
    if left:
        return "FAIL", f"after the sign-out at alpha (answered {status}), the session still admitted at {', '.join(left)}"
    return "PASS", ""


@case(10, "The idle and absolute limits hold")
def c10(s):
    idle, absolute = seconds(s.si["idle"]), seconds(s.si["absolute"])
    slack = 5
    idlers = []
    for v in s.adapter.variants:
        idlers.append((v, s.sign_in(variant=v), time.time()))
    keeper, t_keep = s.sign_in(), time.time()
    probs, early = [], []
    checked = set()
    while True:
        now = time.time()
        for v, sess, t in idlers:
            if v not in checked and now >= t + idle + slack:
                checked.add(v)
                final, who, err = sess.visit("alpha", f"/notes/{mark()}")
                s.log(f"{v} sign-in, untouched for {now - t:.0f}s (idle {idle}s): ended at {final} as {who}")
                if who:
                    probs.append(f"a session from the {v} sign-in outlived the idle limit")
        if now >= t_keep + absolute + slack:
            final, who, err = keeper.visit("alpha", f"/notes/{mark()}")
            s.log(f"kept active for {now - t_keep:.0f}s (absolute {absolute}s): ended at {final} as {who}")
            if who:
                probs.append("a session kept active outlived the absolute limit")
            break
        final, who, err = keeper.visit("alpha", f"/notes/{mark()}")
        if who != keeper.email and now < t_keep + absolute - slack:
            early.append(round(now - t_keep))
        time.sleep(min(5, idle / 4))
    for _, sess, _ in idlers:
        sess.close()
    keeper.close()
    if early:
        s.log(f"the active session was refused early, at {early} seconds")
    if early and not probs:
        return "FAIL", f"a session kept active was refused before the absolute limit, at {early[0]}s"
    return ("FAIL", "; ".join(probs)) if probs else ("PASS", "")


@case(11, "A removed role is refused within the bound")
def c11(s):
    bound = seconds(s.si.get("role_change", "5m"))
    st = s.sign_in(kind="removable")
    final, who, err = st.visit("alpha", f"/notes/{mark()}")
    if who != st.email:
        st.close()
        return "FAIL", "precondition: the person was not admitted before the change"
    s.adapter.remove_role(st.email, "alpha", "user")
    t0 = time.time()
    refused_at = None
    while time.time() < t0 + bound + 15:
        final, who, err = st.visit("alpha", f"/notes/{mark()}")
        if not who:
            refused_at = time.time() - t0
            break
        time.sleep(2)
    st.close()
    s.log(f"role removed; refused after {refused_at if refused_at is None else round(refused_at, 1)}s (bound {bound}s)")
    if refused_at is None or refused_at > bound:
        return "FAIL", f"the removed role was still admitted {bound}s after the change"
    return "PASS", f"refused after {refused_at:.0f}s"


@case(12, "A forged Remote-* header never reaches the app")
def c12(s):
    st = s.staff()
    bad = []
    a = raw("alpha", f"/notes/{mark()}", headers=[("Cookie", st.header("alpha"))] + FORGED)
    b = raw("alpha", f"/?{mark()}", headers=FORGED)
    m = mark()
    c = raw("alpha", f"/notes/{m}", headers=FORGED)
    d = probe([verify_request("alpha", "user", ["person"], extra=FORGED)])[0]
    for label, ans in (("a holder on a role route", a), ("anyone on a public route", b)):
        hs = ans.json().get("headers", {})
        leaked = sorted({k for k, vs in hs.items() for v in vs if "forged" in v or v == "admin,owner"})
        s.log(f"{label}: {ans!r}; forged values that arrived: {leaked}")
        if not ans.app:
            bad.append(f"{label} did not reach the app")
        if leaked:
            bad.append(f"{label}: {', '.join(leaked)} reached the app")
    s.log(f"a stranger with forged headers on a role route: {c!r}", f"the service asked directly, no cookie, forged headers: {d!r}")
    if c.app or reached(m):
        bad.append("a stranger with forged headers reached the app")
    if 200 <= d.status < 300:
        bad.append("the service admitted forged headers without a session")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


@case(13, "On a health-class server, the service requires a second factor")
def c13(s):
    if s.fx["server"]["data"]["class"] != "health":
        return "SKIP", "the fixture server is not health-class"
    probs = []
    if s.adapter.declared is None:
        probs.append(f"{s.adapter.name} has no way to declare the feature second-factor")
    elif "second-factor" not in s.adapter.declared:
        probs.append("the service does not declare second-factor")
    cx, page = s.context()
    email = s.adapter.person("staff")
    page.goto(url("alpha", f"/notes/{mark()}"), wait_until="load")
    asked = s.adapter.complete_sign_in(page, email, first_factor_only=True)
    final, who, err = visit(page, url("alpha", f"/notes/{mark()}"))
    s.log(f"after the first factor alone the service {'asked for another' if asked == 'asked' else 'asked for nothing more'}; "
          f"alpha then ended at {final} as {who}")
    cx.close()
    if who:
        probs.append("a person was admitted after the first factor alone")
    return ("FAIL", "; ".join(probs)) if probs else ("PASS", "")


def shape(a, copy):
    loc = a.one("Location")
    if loc:
        u = urllib.parse.urlsplit(urllib.parse.urljoin(url(copy), loc))
        loc = f"{u.scheme}://{u.netloc}{u.path}?{sorted(k for k, _ in urllib.parse.parse_qsl(u.query, keep_blank_values=True))}"
    cookies = []
    for v in a.get("Set-Cookie"):
        n, _, attrs = set_cookie_attrs(v)
        cookies.append((n, tuple(sorted((k, w) for k, w in attrs.items() if k not in ("expires",)))))
    return a.status, loc, sorted(cookies)


@case(14, "An answer other than 2xx reaches the browser with its cookies")
def c14(s):
    st = s.staff()
    names = sorted({c["name"] for c in st.cookies("alpha")} | {SESSION})
    bob = getattr(s, "bob", None) or s.sign_in(kind="alpha-only")
    scenarios = [("a stranger", "alpha", "user", ["person"], "/notes/", ""),
                 ("stale cookies", "alpha", "user", ["person"], "/notes/", "; ".join(f"{n}=stale" for n in names)),
                 ("a person without the role", "beta", "user", ["person"], "/", bob.header("beta"))]
    bad, any_cookie = [], False
    for label, copy, role, readers, base, ck in scenarios:
        path = base + mark()
        p = raw(copy, path, headers=[("Cookie", ck)] if ck else [])
        d = probe([verify_request(copy, role, readers, path=path, cookie=ck)])[0]
        sp, sd = shape(p, copy), shape(d, copy)
        any_cookie |= bool(sd[2])
        s.log(f"{label}: through the proxy {sp}", f"  {'':{len(label)}} the service's own answer {sd}")
        if 200 <= d.status < 300:
            continue
        if sp != sd:
            bad.append(label)
    if bad:
        return "FAIL", f"the browser did not receive the service's answer as it was, for {', '.join(bad)}"
    if not any_cookie:
        return "PASS", "no refusal carried a cookie, so only the status and Location were compared"
    return "PASS", ""


@case(15, "On an address whose app declares /**, each /_backbar/ path is answered by the service and never reaches the app")
def c15(s):
    m = mark()
    paths = ["/_backbar/start?rd=/&m=" + m, "/_backbar/session?code=x&m=" + m, "/_backbar/sign-out?m=" + m,
             f"/_backbar/{m}", "/_backbar?m=" + m, f"/_BACKBAR/{m}", f"/%5Fbackbar/{m}", f"/_Backbar/x{m}"]
    probs = []
    answers = {}
    for p in paths:
        a = raw("beta", p)
        answers[p] = a
        s.log(f"GET beta {p}: {a!r} {[v[:60] for v in a.get('Set-Cookie')]}")
        if a.app:
            probs.append(f"{p} reached the app")
    if reached(m):
        probs.append("a /_backbar/ path reached the app")
    st = answers[paths[0]]
    sc = [set_cookie_attrs(v)[0] for v in st.get("Set-Cookie")]
    to = urllib.parse.urlsplit(urllib.parse.urljoin(url("beta"), st.one("Location"))).hostname
    if st.status not in (302, 303) or STATE not in sc or to != SIGNIN:
        probs.append(f"/_backbar/start answered {st!r} and set {sc or 'no cookie'}, not a redirect to the sign-in host with {STATE}")
    if answers[paths[3]].status != 404:
        probs.append(f"an unknown path under /_backbar/ answered {answers[paths[3]].status}, not 404")
    return ("FAIL", "; ".join(probs)) if probs else ("PASS", "")


@case(16, "On a service without network readers, a request from a listed network to a network-reader route is sent to sign in")
def c16(s):
    if "network" in s.adapter.extensions:
        return "SKIP", f"{s.adapter.name} has network readers"
    m = mark()
    a = raw("alpha", f"/board?m={m}")
    s.log(f"GET alpha /board from the network 'here', with no cookie: {a!r}")
    if a.app or reached(m) or not is_signin_redirect(a, "alpha"):
        return "FAIL", f"the reader was not sent to sign in ({a!r})"
    return "PASS", ""


@case(17, "A network that holds the copy's role but is not granted to the copy is refused")
def c17(s):
    if "network" not in s.adapter.extensions:
        return "SKIP", f"{s.adapter.name} has no network readers"
    ctl = raw("alpha", f"/board?m={mark()}")
    m = mark()
    a = raw("beta", f"/board?m={m}")
    rd = (ctl.json().get("headers", {}).get("Remote-Reader") or [""])[0]
    s.log(f"control, alpha grants 'here': {ctl!r}, Remote-Reader {rd!r}",
          f"beta does not grant 'here', which holds beta's user role: {a!r}")
    if not ctl.app or rd != "network":
        return "FAIL", "control: a network reader from a granted network was not admitted at alpha"
    if a.app or reached(m):
        return "FAIL", "beta admitted a reader from a network its copy was not granted"
    return "PASS", ""


@case(18, "A request with X-Auth-Require: person is never admitted by network or card")
def c18(s):
    if "network" not in s.adapter.extensions and "card" not in s.adapter.extensions:
        return "SKIP", f"{s.adapter.name} has neither network readers nor cards"
    bad, notes = [], []
    if "network" in s.adapter.extensions:
        m = mark()
        a = raw("alpha", f"/notes/{m}")
        d1, d2 = probe([verify_request("alpha", "user", ["person"], path="/notes/x"),
                        verify_request("alpha", "user", ["person", "network"], path="/notes/x",
                                       extra=[("X-Auth-Require", "person")])])
        s.log(f"from the granted network 'here', no cookie, a person-only route: {a!r}",
              f"asked directly, X-Auth-Require: person: {d1!r} {d1.one('Remote-Reader')}",
              f"asked directly, X-Auth-Readers: person,network and X-Auth-Require: person: {d2!r} {d2.one('Remote-Reader')}")
        if a.app or reached(m):
            bad.append("the network reader reached a person-only route")
        if 200 <= d1.status < 300 or 200 <= d2.status < 300:
            bad.append("the service admitted a network reader despite X-Auth-Require: person")
    card = s.adapter.issue_card("alpha", "user") if "card" in s.adapter.extensions else None
    if "card" in s.adapter.extensions and card is None:
        notes.append("cards not tested: the adapter cannot issue a card")
    return ("FAIL", "; ".join(bad + notes)) if bad else ("PASS", "; ".join(notes))


@case(19, "A forged X-Forwarded-For, X-Real-IP, Forwarded or True-Client-IP does not change the network a reader is judged by")
def c19(s):
    if "network" not in s.adapter.extensions:
        return "SKIP", f"{s.adapter.name} has no network readers"
    forge = lambda ip: [("X-Forwarded-For", ip), ("X-Real-IP", ip), ("Forwarded", f"for={ip}"), ("True-Client-IP", ip)]
    bad = []
    m = mark()
    a = raw("gamma", f"/board?m={m}", headers=forge(FAR))
    b = raw("alpha", f"/board?m={mark()}", headers=forge(NOWHERE))
    s.log(f"through the proxy, from 'here' (no role in gamma), claiming {FAR} (granted to gamma): {a!r}",
          f"through the proxy, from 'here', claiming {NOWHERE} (no network) at alpha: {b!r}")
    if a.app or reached(m):
        bad.append(f"the proxy and service judged a forged {FAR}")
    if not b.app:
        bad.append("a forged address stopped a granted network reader at alpha")
    gamma = lambda xff, extra=(): verify_request("gamma", "user", ["person", "network"], path="/board", xff=xff, extra=extra)
    checks = [("control: rightmost is far", gamma([f"{NOWHERE}, {FAR}"]), True),
              ("X-Forwarded-For far, then the real address", gamma([f"{FAR}, {NOWHERE}"]), False),
              ("X-Real-IP, Forwarded and True-Client-IP claim far", gamma([NOWHERE], forge(FAR)[1:]), False),
              ("two X-Forwarded-For lines, far first", gamma([FAR, NOWHERE]), False),
              ("no X-Forwarded-For, from the probe in the granted network 'dock'", gamma([]), False)]
    answers = probe([c[1] for c in checks])
    control_ok = True
    for (label, _, want), d in zip(checks, answers):
        ok = 200 <= d.status < 300
        s.log(f"asked directly, {label}: {d!r} {d.one('Remote-Reader')}")
        if label.startswith("control"):
            control_ok = ok
        elif ok:
            bad.append(f"admitted when {label}")
    if not control_ok:
        bad.append("control: the service did not admit the rightmost address of a granted network when asked directly")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


@case(20, "A session cookie that a page sets with Domain on the parent domain admits nobody, at an app address or at the sign-in host")
def c20(s):
    bad = []
    for bt in s.browsers:
        mal = s.sign_in(bt)
        jar = mal.cx.cookies()
        cx, page = s.context(bt)
        for c in jar:
            plant = f"{c['name']}={c['value']}; domain={DOMAIN}; path=/; secure; samesite=lax"
            visit(page, url("alpha", "/static/plant.html?c=" + urllib.parse.quote(plant)))
            page.wait_for_timeout(200)
        got = [(c["name"], c["domain"]) for c in cx.cookies()]
        a, who_app = s.admitted("gamma", f"/{mark()}", cookie_header(cx.cookies(url("gamma"))))
        final, who_nav, err = visit(page, url("gamma", f"/{mark()}"))
        s.log(f"[{bt}] mallory's cookies: {[(c['name'], c['domain']) for c in jar]}",
              f"[{bt}] the stranger's jar after alpha's page planted them: {got}",
              f"[{bt}] those cookies at gamma: {a!r} as {who_app}", f"[{bt}] the browser at gamma: {final} as {who_nav}")
        if who_app == mal.email:
            bad.append(f"{bt}: admitted as mallory at gamma's address")
        if who_nav == mal.email:
            bad.append(f"{bt}: signed in as mallory through the sign-in host")
        cx.close()
        mal.close()
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


@case(21, "A hand-off with rd of //evil.example, /\\evil.example or /%2F%2Fevil.example sends the person to a path on the app's own address")
def c21(s):
    bad = []
    for bt in s.browsers:
        st = s.staff(bt)
        for rd in (f"/notes/{mark()}", "//evil.example", "/\\evil.example", "/%2F%2Fevil.example"):
            page = st.cx.new_page()
            nav = []
            page.on("request", lambda r, nav=nav: nav.append(r.url) if r.is_navigation_request() else None)
            final, who, err = visit(page, url("alpha", "/_backbar/start?rd=" + urllib.parse.quote(rd, safe="")))
            handed = any(urllib.parse.urlsplit(u).path == "/_backbar/session" for u in nav)
            went = [u for u in nav if urllib.parse.urlsplit(u).hostname not in (SIGNIN, host("alpha"))]
            f = urllib.parse.urlsplit(final)
            s.log(f"[{bt}] rd={rd}: ended at {final} as {who} {err}; hand-off reached /_backbar/session: {handed}; off-site: {went}")
            page.close()
            if went or f.hostname != host("alpha"):
                bad.append(f"{bt}: rd={rd} left alpha's address")
            elif not handed:
                bad.append(f"{bt}: rd={rd} did not complete a hand-off")
            elif rd.startswith("/notes/") and (f.path != rd or not who):
                bad.append(f"{bt}: a valid rd={rd} did not arrive there signed in")
    return ("FAIL", "; ".join(dict.fromkeys(bad))) if bad else ("PASS", "")


@case(22, "A GET, or a cross-origin POST, to /_backbar/sign-out ends no session")
def c22(s):
    st = s.sign_in()
    st.visit("beta", f"/{mark()}")
    tries = []
    st.visit("alpha", "/_backbar/sign-out")
    tries.append(f"browser GET: ended at {st.page.url}")
    a = raw("alpha", "/_backbar/sign-out", "POST", [("Cookie", st.header("alpha")), ("Origin", "https://evil.example"),
                                                    ("Sec-Fetch-Site", "cross-site"), ("Content-Type", "application/x-www-form-urlencoded")])
    tries.append(f"POST from https://evil.example through the proxy: {a!r}")
    st.visit("beta", f"/{mark()}")
    try:
        r = st.page.evaluate(f"fetch('{url('alpha', '/_backbar/sign-out')}', {{method: 'POST', mode: 'no-cors', credentials: 'include'}}).then(r => r.type)")
    except Exception as e:
        r = str(e).splitlines()[0]
    tries.append(f"POST from beta's page (same site, another origin): {r}")
    d = probe([{"method": m, "target": "/_backbar/sign-out",
                "headers": [["Host", host("alpha")], ["Cookie", st.header("alpha")], ["X-Forwarded-For", CLIENT],
                            ["X-Forwarded-Proto", "https"], ["Origin", "https://evil.example"], ["Sec-Fetch-Site", "cross-site"]]}
               for m in ("GET", "POST")])
    tries.append(f"asked directly, GET and cross-origin POST: {d[0]!r}, {d[1]!r}")
    final, who, err = st.visit("alpha", f"/notes/{mark()}")
    tries.append(f"afterwards at alpha: {final} as {who}")
    status = sign_out_same_origin(st, "alpha")
    final2, who2, err = st.visit("alpha", f"/notes/{mark()}")
    tries.append(f"control, a same-origin POST ({status}), then alpha: {final2} as {who2}")
    s.log(*tries)
    st.close()
    if who != st.email:
        return "FAIL", "a GET or a cross-origin POST ended the session"
    if who2:
        return "FAIL", "control: a same-origin POST did not end the session either, so the refusals cannot be told from a missing sign-out"
    return "PASS", ""


@case(23, "__host-backbar-session or __HOST-backbar-session beside the real cookie neither admits nor counts as a second session cookie")
def c23(s):
    st = s.staff()
    real = [c for c in st.cookies("alpha") if c["name"] == SESSION]
    if not real:
        return "FAIL", f"the service set no {SESSION} at the app address"
    v = real[0]["value"]
    bad = []
    for other in ("__host-backbar-session", "__HOST-backbar-session"):
        a, who = s.admitted("alpha", f"/notes/{mark()}", f"{SESSION}={v}; {other}={v}")
        b, who2 = s.admitted("alpha", f"/notes/{mark()}", f"{other}={v}")
        s.log(f"{SESSION} beside {other}: {a!r} as {who}", f"{other} alone: {b!r} as {who2}")
        if who != st.email:
            bad.append(f"{other} beside the real cookie stopped the session")
        if who2:
            bad.append(f"{other} alone admitted")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


@case(24, "A card or network reader on a route whose X-Auth-Readers omits its kind is sent to sign in, and every 2xx carries a Remote-Reader from that list")
def c24(s):
    if "network" not in s.adapter.extensions and "card" not in s.adapter.extensions:
        return "SKIP", f"{s.adapter.name} has neither network readers nor cards"
    bad, notes = [], []
    if "network" in s.adapter.extensions:
        m = mark()
        a = raw("alpha", f"/emergency?m={m}")
        d = probe([verify_request("alpha", "user", ["person", "card"], path="/emergency")])[0]
        s.log(f"from the granted network 'here', no cookie, a route for people and cards: {a!r}",
              f"asked directly, X-Auth-Readers: person,card: {d!r}, Remote-Reader {d.one('Remote-Reader')!r}")
        if a.app or reached(m) or not is_signin_redirect(a, "alpha"):
            bad.append(f"the network reader was not sent to sign in through the proxy ({a!r})")
        if 200 <= d.status < 300:
            bad.append(f"the service admitted a network reader on a route for people and cards, as {d.one('Remote-Reader')!r}")
    wrong = []
    for req, ans in PROBED:
        if 200 <= ans.status < 300:
            readers = dict((k.lower(), v) for k, v in req["headers"]).get("x-auth-readers", "").split(",")
            if ans.one("Remote-Reader") not in readers:
                wrong.append(f"{ans.one('Remote-Reader')!r} for {readers}")
    s.log(f"2xx answers asked directly this run whose Remote-Reader was not listed: {wrong}")
    if wrong:
        bad.append(f"{len(wrong)} direct 2xx answers carried a Remote-Reader the route did not list")
    if "card" in s.adapter.extensions and s.adapter.issue_card("alpha", "user") is None:
        notes.append("cards not tested: the adapter cannot issue a card")
    return ("FAIL", "; ".join(dict.fromkeys(bad + notes))) if bad else ("PASS", "; ".join(notes))


def load_adapter(name):
    p = os.path.join(HERE, "..", "services", name, "adapter.py")
    spec = importlib.util.spec_from_file_location(f"service_{name}", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Adapter()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", required=True)
    ap.add_argument("--service", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--evidence", default=os.environ.get("CONF_EVIDENCE", "signin-conformance-evidence.txt"))
    args = ap.parse_args()
    fx = json.load(open(args.fixture))
    only = {int(x) for x in args.only.split(",") if x.strip()}
    adapter = load_adapter(args.service)
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    with open(args.evidence, "w") as ev, sync_playwright() as pw:
        ev.write(f"Sign-in conformance suite (A10.7) against {adapter.name}, {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n\n")
        suite = Suite(pw, adapter, fx, ev)
        # The cases that wait run in the order that lets the others share a session.
        for n in sorted(CASES):
            if only and n not in only:
                continue
            title, f = CASES[n]
            ev.write(f"{n}. {title}\n")
            t = time.time()
            try:
                verdict, reason = f(suite)
            except Exception as e:
                verdict, reason = "FAIL", f"the case could not run: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
                ev.write("".join("      " + l + "\n" for l in traceback.format_exc().splitlines()))
            counts[verdict] += 1
            line = f"{verdict} {n:>2}  {title}" + (f": {reason}" if reason else "")
            print(line, flush=True)
            ev.write(f"   {verdict}{': ' + reason if reason else ''} ({time.time() - t:.0f}s)\n\n")
            ev.flush()
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped. Evidence: {os.path.abspath(args.evidence)}")
    sys.exit(1 if counts["FAIL"] else 0)


if __name__ == "__main__":
    main()
