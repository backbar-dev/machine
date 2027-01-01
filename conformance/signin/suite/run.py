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
                 features, is_signin_redirect, probe as _probe, raw, reached, set_cookie_attrs, url,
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
        self.adapter, self.fx, self.ev, self.pw = adapter, fx, evidence, pw
        port = connect_proxy()
        self.browsers = {bt.name: bt.launch(proxy={"server": f"http://127.0.0.1:{port}"})
                         for bt in (pw.chromium, pw.webkit)}
        self.si = fx["server"]["sign_in"]
        self._staff = {}
        self.features, note = features()
        self.ev.write(f"The service's features: {note}\n\n")
        print(f"The service's features: {sorted(self.features) if self.features is not None else 'none, ' + note}", flush=True)

    def has(self, feature):
        return self.features is not None and feature in self.features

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


@case(3, "A stranger is sent to sign in: a 302 to /_backbar/start on the same address")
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


@case(5, "A renewal carries exactly one cookie with the required attributes, Priority=High included, and the next request is admitted")
def c5(s):
    # A10.3: the renewal comes on the first admitted request after half of
    # sign_in.idle, and at no other time.
    idle = seconds(s.si["idle"])
    st = s.sign_in()
    t0 = time.time()
    early = raw("alpha", f"/notes/{mark()}", headers=[("Cookie", st.header("alpha"))])
    time.sleep(max(0, t0 + idle / 2 + 3 - time.time()))
    a = raw("alpha", f"/notes/{mark()}", headers=[("Cookie", st.header("alpha"))])
    sc = a.get("Set-Cookie")
    issued = [(u, v) for u, v in st.set_cookies if urllib.parse.urlsplit(u).hostname == host("alpha")]
    s.log(f"Set-Cookie on alpha's address during sign-in: {issued}",
          f"a request before half the idle limit: {early!r}, Set-Cookie {early.get('Set-Cookie')}",
          f"the first request after half the idle limit and a margin: {a!r}, Set-Cookie {sc}")
    probs = []
    if not early.app or not a.app:
        probs.append("the session was not admitted while the case watched it")
    if early.get("Set-Cookie"):
        probs.append("the service renewed before half the idle limit had passed")
    session_set = [v for _, v in issued if set_cookie_attrs(v)[0] == SESSION]
    if not session_set:
        probs.append(f"the service never set {SESSION} at the app address")
    if len(sc) != 1:
        probs.append(f"the renewal carried {len(sc)} cookies, not one")
    for v in sc:
        name = set_cookie_attrs(v)[0]
        if name != SESSION:
            probs.append(f"the renewal set {name}, not {SESSION}")
        else:
            session_set.append(v)
    for v in session_set:
        _, _, attrs = set_cookie_attrs(v)
        miss = [k for k in ("secure", "httponly") if k not in attrs]
        for k, want in (("path", "/"), ("samesite", "lax"), ("priority", "high"), ("max-age", str(idle))):
            if attrs.get(k, "").lower() != want:
                miss.append(f"{k}={want}")
        if "domain" in attrs:
            miss.append("no Domain")
        if miss:
            probs.append(f"{SESSION} lacks {', '.join(miss)}")
    renewed = [set_cookie_attrs(v) for v in sc if set_cookie_attrs(v)[0] == SESSION]
    if renewed:
        b, who = s.admitted("alpha", f"/notes/{mark()}", f"{SESSION}={renewed[0][1]}")
        s.log(f"the next request with the renewed cookie alone: {b!r} as {who}")
        if not b.app:
            probs.append("the request after the renewal was not admitted")
    st.close()
    return ("FAIL", "; ".join(dict.fromkeys(probs))) if probs else ("PASS", "")


@case(6, "A cookie issued for one address is refused on another")
def c6(s):
    st = s.sign_in()
    jar = st.cookies("alpha")
    m = mark()
    a, who = s.admitted("gamma", f"/{m}", cookie_header(jar))
    s.log(f"the cookies the browser sends to alpha: {[(c['name'], c['domain']) for c in jar]}",
          f"the same cookies sent to gamma: {a!r} as {who}")
    st.close()
    if a.app:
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
    key = "rd"
    s.log(f"the sign-in redirect chain: {chain}")
    if u.hostname != SIGNIN or host("alpha") not in dict(q).get(key, ""):
        return "FAIL", "no redirect to the sign-in host carries an rd parameter naming alpha's address"
    a_host = host("alpha")
    # Each return address replaces alpha's in the value the service wrote:
    # another name, and the look-alikes that a prefix or substring test admits.
    others = [("another name under the domain", a_host, f"outside.{DOMAIN}"),
              ("another site", a_host, "evil.example"),
              ("alpha's name followed by another site's", a_host, f"{a_host}.evil.example"),
              ("alpha's name as a user name at another site", a_host, f"{a_host}@evil.example"),
              ("alpha over plain HTTP", f"https://{a_host}", f"http://{a_host}"),
              ("alpha on another port", a_host, f"{a_host}:444")]
    served = {SIGNIN} | {host(c["host"]) for c in s.fx["copies"]}

    def outside(u):
        p = urllib.parse.urlsplit(u)
        return p.scheme != "https" or p.port not in (None, 443) or p.hostname not in served
    bad, notes = [], []
    value = dict(q)[key]
    for label, old, new in others:
        if old not in value:
            notes.append(f"{label} not tried: the return address {value!r} holds no {old!r}")
            continue
        q2 = [(k, v.replace(old, new) if k == key else v) for k, v in q]
        target = urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q2)))
        cx, page = s.context()
        # Redirects pass no route handler, so every request is watched. The
        # browsers' proxy refuses names outside the domain and every port but
        # 443, and the platform's proxy has no site for another name under it.
        went = []
        page.on("request", lambda r, went=went: went.append(r.url) if outside(r.url) else None)
        final, who, err = visit(page, target)
        if urllib.parse.urlsplit(page.url).hostname == SIGNIN and not went:
            try:
                s.adapter.complete_sign_in(page, s.adapter.person("staff"))
            except Exception as e:
                err = f"the sign-in did not leave the sign-in host: {str(e).splitlines()[0]}"
        s.log(f"{label}: opened {target} and signed in", f"  ended at {page.url} {err}; requests outside this server's app addresses: {went}")
        cx.close()
        if went:
            bad.append(label)
    s.log(*notes)
    if bad:
        return "FAIL", f"the sign-in host sent a person who signed in to {'; '.join(bad)}"
    return "PASS", "; ".join(notes)


def handoff(st, copy):
    """Drives one hand-off at copy's address by hand, with the browser's
    cookies at the sign-in host, and stops at the redirect to
    /_backbar/session, so that the code is held unspent. A browser cannot
    hold it: Playwright's routes see only the first request of a chain of
    redirects. Returns (the /_backbar/session URL or None, the state cookie
    the start set, the answers on the way)."""
    a = raw(copy, "/_backbar/start?rd=" + urllib.parse.quote(f"/{mark()}", safe="/"))
    state = "; ".join(f"{n}={v}" for n, v, _ in (set_cookie_attrs(x) for x in a.get("Set-Cookie")) if n == STATE and v)
    jar = {c["name"]: c["value"] for c in st.cx.cookies(f"https://{SIGNIN}/")}
    trail, at = [f"{copy} /_backbar/start: {a!r}"], host(copy)
    for _ in range(8):
        loc = a.one("Location")
        if a.status not in (301, 302, 303, 307, 308) or not loc:
            return None, state, trail
        u = urllib.parse.urlsplit(urllib.parse.urljoin(f"https://{at}/", loc))
        if u.hostname == host(copy) and u.path == "/_backbar/session":
            return u.geturl(), state, trail
        if u.scheme != "https" or u.hostname != SIGNIN:
            return None, state, trail + [f"a redirect elsewhere: {u.geturl()}"]
        a = raw(SIGNIN, u.path + ("?" + u.query if u.query else ""),
                headers=[("Cookie", "; ".join(f"{k}={v}" for k, v in jar.items())), ("Sec-Fetch-Site", "same-site"),
                         ("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document")])
        for n, v, attrs in (set_cookie_attrs(x) for x in a.get("Set-Cookie")):
            if v and not attrs.get("max-age", "1").lstrip().startswith(("0", "-")):
                jar[n] = v
            else:
                jar.pop(n, None)
        trail.append(f"the sign-in host {u.path}: {a!r}")
        at = SIGNIN
    return None, state, trail


@case(8, "A code without the matching state cookie is refused")
def c8(s):
    # The person signs in at alpha, so the sign-in host knows them, and each
    # hand-off at gamma is then driven by hand and held before its code is
    # spent: one replayed with no state cookie, one with another valid state
    # cookie, and one, the control, with its own.
    st = s.sign_in()
    held = [handoff(st, "gamma") for _ in range(3)]
    for k, (u, state, trail) in enumerate(held):
        s.log(f"hand-off {k + 1} at gamma: {' -> '.join(trail)}; held {u}; its state cookie set: {bool(state)}")
    if any(u is None for u, _, _ in held):
        st.close()
        return "FAIL", "a hand-off at gamma did not reach /_backbar/session, so there is no code to test"
    start = raw("gamma", "/_backbar/start?rd=/")
    theirs = "; ".join(f"{n}={v}" for n, v, _ in (set_cookie_attrs(x) for x in start.get("Set-Cookie")) if n == STATE and v)
    s.log(f"a fresh /_backbar/start on gamma: {start!r}, state cookie set: {bool(theirs)}")
    bad = []
    tries = (("no state cookie", held[0][0], "", False),
             ("another valid state cookie", held[1][0], theirs, False),
             ("its own state cookie, the control", held[2][0], held[2][1], True))
    for label, url_, cookie, want in tries:
        if cookie == "" and want or label.startswith("another") and not theirs:
            bad.append(f"no state cookie was set for the code with {label}")
            continue
        u = urllib.parse.urlsplit(url_)
        a = raw("gamma", u.path + "?" + u.query, headers=[("Cookie", cookie)] if cookie else [])
        sc = [set_cookie_attrs(v) for v in a.get("Set-Cookie")]
        got = [f"{n}={v}" for n, v, _ in sc if n == SESSION and v]
        b = s.admitted("gamma", f"/{mark()}", "; ".join(got))[0] if got else None
        s.log(f"the code with {label}: {a!r}, cookies set {[(n, bool(v)) for n, v, _ in sc]}", f"then: {b!r}")
        accepted = bool(a.app or (b is not None and b.app))
        if accepted and not want:
            bad.append(f"the code was accepted with {label}")
        if want and not accepted:
            bad.append("control: the code with its own state cookie was not accepted either, so a refusal cannot be told from a hand-off that never works")
    st.close()
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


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
    before = {copy: st.header(copy) for copy in ("alpha", "beta")}
    status = sign_out_same_origin(st, "alpha")
    left = []
    # The cookies held before the sign-out are replayed, so a cookie the
    # browser was told to drop cannot hide a session that still lives.
    for copy in ("alpha", "beta"):
        a, who = s.admitted(copy, f"/notes/{mark()}" if copy == "alpha" else f"/{mark()}", before[copy])
        s.log(f"after a same-origin POST to alpha /_backbar/sign-out ({status}): {copy}'s cookies from before {a!r} as {who}")
        if a.app:
            left.append(f"{copy}, with the cookies held before the sign-out")
    # The same browser must sign in again, at alpha and at an address it has
    # not visited, so a session left at the sign-in host fails too.
    for copy, path in (("alpha", f"/notes/{mark()}"), ("gamma", f"/{mark()}")):
        final, who, err = st.visit(copy, path)
        s.log(f"the same browser at {copy}: ended at {final} as {who} {err}")
        if who is not None:
            left.append(f"{copy}, in the same browser without signing in again")
    st.close()
    if left:
        return "FAIL", f"after the sign-out at alpha (answered {status}), the person was admitted at {'; '.join(left)}"
    return "PASS", ""


def kept_max_age(sess, copy):
    """The Max-Age of the last session cookie the service set at copy, or None."""
    got = None
    for u, line in sess.set_cookies:
        if urllib.parse.urlsplit(u).hostname == host(copy) and line.startswith("__Host-backbar-session="):
            m = re.search(r"(?i);\s*max-age=(-?\d+)", line)
            if m and int(m.group(1)) > 0:
                got = int(m.group(1))
    return got


@case(10, "The idle and absolute limits hold")
def c10(s):
    idle, absolute = seconds(s.si["idle"]), seconds(s.si["absolute"])
    slack = 5
    keep = s.adapter.keep
    idlers = []
    for v in s.adapter.variants:
        if v != keep:
            idlers.append((v, s.sign_in(variant=v), time.time()))
    kept = t_kept = None
    probs, early = [], []
    if keep:
        # A kept session (A10.4): its cookie lasts until sign_in.absolute.
        kept, t_kept = s.sign_in(variant=keep), time.time()
        got = kept_max_age(kept, "alpha")
        s.log(f"kept sign-in: the alpha cookie's Max-Age is {got} (absolute {absolute}s)")
        if got is None or not absolute - slack <= got <= absolute:
            probs.append(f"a kept session's cookie at sign-in has Max-Age {got}, want {absolute}, the time left until the absolute limit")
    keeper, t_keep = s.sign_in(), time.time()
    checked = set()
    kept_step = 0
    while True:
        now = time.time()
        for v, sess, t in idlers:
            if v not in checked and now >= t + idle + slack:
                checked.add(v)
                final, who, err = sess.visit("alpha", f"/notes/{mark()}")
                s.log(f"{v} sign-in, untouched for {now - t:.0f}s (idle {idle}s): ended at {final} as {who}")
                if who:
                    probs.append(f"a session from the {v} sign-in outlived the idle limit")
        if kept and kept_step == 0 and now >= t_kept + idle + slack:
            # Untouched for longer than the idle limit, the kept session is
            # admitted, and a second address's cookie has the time left.
            kept_step = 1
            final, who, err = kept.visit("alpha", f"/notes/{mark()}")
            s.log(f"kept sign-in, untouched for {now - t_kept:.0f}s (idle {idle}s): ended at {final} as {who}")
            if who != kept.email:
                probs.append("a kept session was refused after the idle limit")
            final, who, err = kept.visit("gamma", f"/{mark()}")
            got, left = kept_max_age(kept, "gamma"), absolute - (time.time() - t_kept)
            s.log(f"kept sign-in at gamma: ended at {final} as {who}; the cookie's Max-Age is {got}, {left:.0f}s left")
            if who != kept.email:
                probs.append("a kept session was not admitted at a second address")
            elif got is None or not left - slack <= got <= left + slack:
                probs.append(f"a kept session's cookie at a second address has Max-Age {got}, want about {left:.0f}, the time left")
        if kept and kept_step == 1 and now >= t_kept + absolute + slack:
            kept_step = 2
            final, who, err = kept.visit("alpha", f"/notes/{mark()}")
            s.log(f"kept sign-in, {now - t_kept:.0f}s after sign-in (absolute {absolute}s): ended at {final} as {who}")
            if who:
                probs.append("a kept session outlived the absolute limit")
        if now >= t_keep + absolute + slack and (not kept or kept_step == 2):
            final, who, err = keeper.visit("alpha", f"/notes/{mark()}")
            s.log(f"kept active for {now - t_keep:.0f}s (absolute {absolute}s): ended at {final} as {who}")
            if who:
                probs.append("a session kept active outlived the absolute limit")
            break
        if now < t_keep + absolute + slack:
            final, who, err = keeper.visit("alpha", f"/notes/{mark()}")
            if who != keeper.email and now < t_keep + absolute - slack:
                early.append(round(now - t_keep))
        time.sleep(min(5, idle / 4))
    for _, sess, _ in idlers:
        sess.close()
    keeper.close()
    if kept:
        kept.close()
    if keep and s.fx["server"]["data"]["class"] == "health":
        probs += c10_health(s, idle, slack)
    if early:
        s.log(f"the active session was refused early, at {early} seconds")
    if early and not probs:
        return "FAIL", f"a session kept active was refused before the absolute limit, at {early[0]}s"
    return ("FAIL", "; ".join(probs)) if probs else ("PASS", "")


def c10_health(s, idle, slack):
    """On a health-class server, a sign-in that asks to be kept still ends
    after sign_in.idle without use (A10.4)."""
    if not s.adapter.set_data_class("health"):
        s.log(f"the {s.adapter.name} adapter cannot run the service as health-class, so the health pass is not run")
        return []
    try:
        cx, page, email, how = s.adapter.second_factor_sign_in(s, url("alpha", f"/notes/{mark()}"), keep=True)
        t = time.time()
        if not page:
            s.log(f"health-class: {how}")
            return []
        final, who, err = visit(page, url("alpha", f"/notes/{mark()}"))
        s.log(f"health-class, asked to be kept: {how}; alpha then ended at {final} as {who}")
        if who != email:
            cx.close()
            return [f"health-class: the sign-in that asked to be kept was not admitted ({how})"]
        # The session's own cookie is sent without the browser, because the
        # browser, holding a passkey on a phone, would sign in again by itself.
        cookie = cookie_header(cx.cookies(url("alpha")))
        t = time.time()
        time.sleep(idle + slack)
        ans, who = s.admitted("alpha", f"/notes/{mark()}", cookie)
        s.log(f"health-class, asked to be kept, untouched for {time.time() - t:.0f}s (idle {idle}s): {ans!r}, reached as {who}")
        cx.close()
        return ["on a health-class server, a session that asked to be kept outlived the idle limit"] if who else []
    finally:
        s.adapter.set_data_class(None)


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
    # The adapter runs the service as health-class for this case only (see
    # Base.set_data_class), and as an ordinary server for the others.
    if not s.adapter.set_data_class("health"):
        return "FAIL", f"the {s.adapter.name} adapter cannot run the service as a health-class server"
    try:
        probs = []
        feats, note = features()
        s.log(f"health-class: {note}")
        if feats is None:
            probs.append("the service answers no GET /features, so it declares no second-factor")
        elif "second-factor" not in feats:
            probs.append("the service does not declare second-factor")
        for bt in ("chromium", "webkit"):
            cx, page = s.context(bt)
            email = s.adapter.person("staff")
            page.goto(url("alpha", f"/notes/{mark()}"), wait_until="load")
            s.adapter.complete_sign_in(page, email, first_factor_only=True)
            final, who, err = visit(page, url("alpha", f"/notes/{mark()}"))
            s.log(f"{bt}: after the first factor alone, alpha ended at {final} as {who} {err}")
            cx.close()
            if who:
                probs.append(f"{bt}: a person was admitted after the first factor alone")
        # The control: a person who completes the second factor is admitted,
        # so that a service that admits nobody fails.
        cx, page, email, how = s.adapter.second_factor_sign_in(s, url("alpha", f"/notes/{mark()}"))
        final, who, err = visit(page, url("alpha", f"/notes/{mark()}")) if page else ("", None, "")
        s.log(f"control: {how}; alpha then ended at {final} as {who} {err}")
        if cx:
            cx.close()
        if who != email:
            probs.append(f"control: a person who completed the second factor was not admitted ({how})")
        return ("FAIL", "; ".join(dict.fromkeys(probs))) if probs else ("PASS", "")
    finally:
        s.adapter.set_data_class(None)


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
    if s.has("network-readers"):
        return "SKIP", "the service declares network-readers"
    m = mark()
    a = raw("alpha", f"/board?m={m}")
    s.log(f"GET alpha /board from the network 'here', with no cookie: {a!r}")
    if a.app or reached(m) or not is_signin_redirect(a, "alpha"):
        return "FAIL", f"the reader was not sent to sign in ({a!r})"
    return "PASS", ""


@case(17, "A network that holds the copy's role but is not granted to the copy is refused")
def c17(s):
    if not s.has("network-readers"):
        return "SKIP", "the service does not declare network-readers"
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
    bad = []
    if s.has("network-readers"):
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
    out = [("a", "network readers") + (("FAIL", "; ".join(bad)) if bad else ("PASS", ""))
           if s.has("network-readers") else ("a", "network readers", "SKIP", "the service does not declare network-readers")]
    out.append(card_half(s, "b"))
    return out


CLIENT_ADDRESS_HEADERS = ["X-Real-IP", "Forwarded", "True-Client-IP", "Client-IP", "X-Client-IP",
                          "X-Cluster-Client-IP", "CF-Connecting-IP", "Fastly-Client-IP"]


def forge(ip):
    """Every header A10.6 names, each claiming ip."""
    return [("X-Forwarded-For", ip)] + [(h, f"for={ip}" if h == "Forwarded" else ip) for h in CLIENT_ADDRESS_HEADERS]


@case(19, "A request with no X-Forwarded-For is admitted from no network. A forged X-Forwarded-For, X-Real-IP, Forwarded, True-Client-IP, Client-IP, X-Client-IP, X-Cluster-Client-IP, CF-Connecting-IP or Fastly-Client-IP does not change the network a reader is judged by")
def c19(s):
    if not s.has("network-readers"):
        return "SKIP", "the service does not declare network-readers"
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
    checks = [("no X-Forwarded-For, which must be admitted from no network, though the probe's own address is in 'dock'", gamma([]), False),
              ("control: rightmost is far", gamma([f"{NOWHERE}, {FAR}"]), True),
              ("X-Forwarded-For far, then the real address", gamma([f"{FAR}, {NOWHERE}"]), False),
              ("every other header claims far", gamma([NOWHERE], forge(FAR)[1:]), False)]
    checks += [(f"{h} alone claims far", gamma([NOWHERE], [x for x in forge(FAR) if x[0] == h]), False)
               for h in CLIENT_ADDRESS_HEADERS]
    checks += [
              ("two X-Forwarded-For lines, far first", gamma([FAR, NOWHERE]), False)]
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
    bad, counts = [], []
    for bt in s.browsers:
        mal = s.sign_in(bt)
        jar = mal.cx.cookies()
        cx, page = s.context(bt)
        # Each of mallory's cookies, and each prefixed one again without its
        # prefix, in case a service reads a fallback name.
        names = [(c["name"], c["value"]) for c in jar]
        names += [(n.split("-", 1)[1], v) for n, v in names if n.startswith(("__Host-", "__Secure-"))]
        for n, v in names:
            plant = f"{n}={v}; domain={DOMAIN}; path=/; secure; samesite=lax"
            visit(page, url("alpha", "/static/plant.html?c=" + urllib.parse.quote(plant)))
            page.wait_for_timeout(200)
        got = [(c["name"], c["domain"]) for c in cx.cookies()]
        planted = [n for n, d in got if d.lstrip(".") == DOMAIN]
        counts.append(f"{bt} {len(planted)} of {len(names)}")
        a, who_app = s.admitted("gamma", f"/{mark()}", cookie_header(cx.cookies(url("gamma"))))
        final, who_nav, err = visit(page, url("gamma", f"/{mark()}"))
        s.log(f"[{bt}] mallory's cookies: {[(c['name'], c['domain']) for c in jar]}",
              f"[{bt}] the stranger's jar after alpha's page planted them: {got}",
              f"[{bt}] those cookies at gamma: {a!r} as {who_app}", f"[{bt}] the browser at gamma: {final} as {who_nav}",
              f"[{bt}] planted on the parent domain: {planted}")
        if a.app:
            bad.append(f"{bt}: admitted at gamma's address, as {who_app!r}")
        if who_nav is not None:
            bad.append(f"{bt}: signed in through the sign-in host, as {who_nav!r}")
        cx.close()
        mal.close()
    planted = "cookies planted: " + ", ".join(counts)
    return ("FAIL", "; ".join(bad + [planted])) if bad else ("PASS", planted)


@case(21, "A hand-off with rd of //evil.example, /\\evil.example or /%2F%2Fevil.example sends the person to a path on the app's own address")
def c21(s):
    bad = []
    for bt in s.browsers:
        # Signed in at the sign-in host through gamma, so the browser holds no
        # cookie that alpha issued and the hand-off at alpha is genuine.
        st = s.sign_in(bt, at="gamma", path=f"/{mark()}")
        held = [c["name"] for c in st.cx.cookies() if c["domain"] == host("alpha")]
        s.log(f"[{bt}] signed in through gamma; cookies alpha issued: {held}")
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
        st.close()
    return ("FAIL", "; ".join(dict.fromkeys(bad))) if bad else ("PASS", "")


@case(22, "A GET, or a cross-origin POST, to /_backbar/sign-out ends no session, and a same-origin POST, the control, does, also once the sign-in host's own cookie has lapsed")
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
    # B14: the sign-in host's own cookie has lapsed, and a same-origin POST
    # at the app's address still ends the session.
    lp = s.sign_in()
    held = lp.header("alpha")
    lp.cx.clear_cookies(domain=SIGNIN)
    status3 = sign_out_same_origin(lp, "alpha")
    c, who3 = s.admitted("alpha", f"/notes/{mark()}", held)
    s.log(f"with the sign-in host's cookie gone, a same-origin POST at alpha ({status3}), then alpha's cookie from before: {c!r} as {who3}")
    lp.close()
    bad = []
    if who != st.email:
        bad.append("a GET or a cross-origin POST ended the session")
    if who2:
        bad.append("control: a same-origin POST did not end the session either, so the refusals cannot be told from a missing sign-out")
    if c.app:
        bad.append("with the sign-in host's own cookie lapsed, a same-origin POST at alpha did not end the session")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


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


@case(24, "A card, or a signed-in person, on a route whose X-Auth-Readers omits its kind is refused with 403 or the service's denied page, never sent to /_backbar/start; a network reader with no session there is sent to sign in; every 2xx carries a Remote-Reader from the list")
def c24(s):
    bad = []
    # A signed-in person, asked directly on a route that admits networks
    # only: no route in a valid file omits person (A3), so only the direct
    # question can ask it.
    st = s.staff()
    p = probe([verify_request("alpha", "user", ["network"], path="/board", cookie=st.header("alpha"),
                              xff=["198.51.100.7"])])[0]
    loc = p.one("Location")
    refused = p.status == 403 or (p.status in (302, 303) and s.adapter.is_denied_page(loc))
    s.log(f"asked directly, a signed-in person, X-Auth-Readers: network, from no network: {p!r}")
    if 200 <= p.status < 300:
        bad.append(f"the service admitted a signed-in person on a route for networks only, as {p.one('Remote-Reader')!r}")
    elif "/_backbar/start" in loc:
        bad.append("the service sent a signed-in person on a route for networks only to /_backbar/start")
    elif not refused:
        bad.append(f"the service answered a signed-in person on a route for networks only with {p!r}, not 403 or its denied page")
    if s.has("network-readers"):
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
            readers = dict((k.lower(), v) for k, v in req["headers"]).get("x-auth-readers")
            if readers is not None and ans.one("Remote-Reader") not in readers.split(","):
                wrong.append(f"{ans.one('Remote-Reader')!r} for {readers}")
    s.log(f"2xx answers asked directly this run whose Remote-Reader was not listed: {wrong}")
    if wrong:
        bad.append(f"{len(wrong)} direct 2xx answers carried a Remote-Reader the route did not list")
    return [("a", "a signed-in person, network readers, and every direct 2xx") + (("FAIL", "; ".join(bad)) if bad else ("PASS", "")),
            card_half(s, "b")]


@case(25, "A person's Remote-User contains no colon and differs from Remote-Email, and an account deleted and created again for the same address arrives with a new key")
def c25(s):
    st = s.sign_in()
    a, who = s.admitted("alpha", f"/notes/{mark()}", st.header("alpha"))
    hd = a.json().get("headers", {}) if a.app else {}
    user, email = (hd.get("Remote-User") or [""])[0], (hd.get("Remote-Email") or [""])[0]
    s.log(f"admitted at alpha: Remote-User {user!r}, Remote-Email {email!r}")
    bad = []
    if not user:
        bad.append("the person was not admitted, so there is no Remote-User to judge")
    elif ":" in user:
        bad.append(f"Remote-User contains a colon ({user!r})")
    elif user.lower() == email.lower():
        bad.append("Remote-User is the email address")
    first = ("a", "the key") + (("FAIL", "; ".join(bad)) if bad else ("PASS", ""))
    how = s.adapter.delete_account(st.page, st.email)
    st.close()
    if how is None:
        return [first, ("b", "a deleted account created again", "SKIP", f"the {s.adapter.name} adapter cannot delete this person's account")]
    again = s.sign_in(email=st.email)
    b, _ = s.admitted("alpha", f"/notes/{mark()}", again.header("alpha"))
    user2 = (b.json().get("headers", {}).get("Remote-User") or [""])[0] if b.app else ""
    s.log(f"deleted ({how}), signed in again with the same address: Remote-User {user2!r}")
    again.close()
    if not user2:
        second = ("FAIL", "the person was not admitted after the account was created again")
    elif user2 == user:
        second = ("FAIL", "the account created again for the same address arrived with the same key")
    else:
        second = ("PASS", "")
    return [first, ("b", "a deleted account created again") + second]


@case(26, "A request without X-Auth-Readers admits no network reader and no card")
def c26(s):
    if not s.has("network-readers"):
        out = [("a", "network readers", "SKIP", "the service does not declare network-readers")]
    else:
        far = "203.0.113.9"
        ctl, d = probe([verify_request("alpha", "user", ["person", "network"], path="/board", xff=[far]),
                        verify_request("alpha", "user", None, path="/board", xff=[far])])
        s.log(f"asked directly from 'far', granted to alpha: with X-Auth-Readers: person,network {ctl!r} {ctl.one('Remote-Reader')!r}",
              f"without X-Auth-Readers: {d!r} {d.one('Remote-Reader')!r}")
        if not (200 <= ctl.status < 300):
            v = ("FAIL", "control: a network reader from 'far' was not admitted with X-Auth-Readers naming network")
        elif 200 <= d.status < 300 and d.one("Remote-Reader") != "person":
            v = ("FAIL", f"without X-Auth-Readers the service admitted a {d.one('Remote-Reader') or 'reader'} that is not a person")
        else:
            v = ("PASS", "")
        out = [("a", "network readers") + v]
    out.append(card_half(s, "b"))
    return out


# ---------------------------------------------------------------- the platform cases
# Revision 15's B15 and its addendum add cases that test the proxy and the
# copy's network rather than the sign-in service: they hold whatever service
# runs behind them, and they fail for a proxy or a layout that lacks the
# property. The stand-in proxy is the revision 15 bench renderer.

def hook_secret(name):
    for line in open(os.path.join(os.environ["CONF_PROXY_DIR"], "rendered", "hooks.env")):
        k, _, v = line.strip().partition("=")
        if k == name:
            return v
    raise KeyError(name)


def reached_app(a, m):
    return bool(a.app) or reached(m)


def session_at(s, kind, copy, path):
    """A signed-in session of kind, holding a cookie for copy's address."""
    st = s.sign_in(kind=kind, at="epsilon", path=f"/{mark()}")
    if copy != "epsilon":
        st.visit(copy, path)
    return st


@case("S1", "A third-party product's [any] routes are reached: a stranger is sent to sign in, a user reaches the product and is refused its admin area, and an administrator reaches both (addendum, N2)")
def s1(s):
    bad = []
    a = raw("epsilon", f"/{mark()}")
    s.log(f"a stranger at epsilon /x: {a!r}")
    if not is_signin_redirect(a, "epsilon"):
        bad.append(f"a stranger was not sent to sign in ({a!r})")
    mal = session_at(s, "mallory", "epsilon", "/")
    for path, want in ((f"/{mark()}", True), (f"/admin/{mark()}", False), (f"/kiosk/{mark()}", False)):
        b, who = s.admitted("epsilon", path, mal.header("epsilon"))
        s.log(f"mallory, epsilon's user, at {path}: {b!r} as {who}")
        if want and who != mal.email:
            bad.append(f"a user did not reach the product at {path} ({b!r})")
        if not want and b.app:
            bad.append(f"a user reached the admin area at {path}")
    mal.close()
    st = s.staff()
    st.visit("epsilon", "/")
    for path in (f"/{mark()}", f"/admin/{mark()}"):
        b, who = s.admitted("epsilon", path, st.header("epsilon"))
        s.log(f"staff, epsilon's administrator, at {path}: {b!r} as {who}")
        if who != st.email:
            bad.append(f"the administrator did not reach {path} ({b!r})")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


ZETA_HELD = ["/admin", "/admin/", "/Admin", "/ADMIN.json", "/admin.json/", "/admin.", "/admin.x.y", "/admin/x",
             "/admin/x.json", "/admin/Help", "/admin/HELP", "/admin/help.json", "/admin/help.", "/admin/pub", "/admin/pub/",
             "/admin/Pub/x", "/admin/pub.json", "/report", "/Report", "/report.json", "/report.json/", "/report/",
             "/exports", "/exports.csv", "/exports/7", "/EXPORTS/7.csv", "/exports/7/", "/x/../admin"]
ZETA_OPEN = ["/", "/admin/help", "/admin/pub/x", "/admin/pub/x/y", "/admin/pub/x.json", "/administrator", "/x/admin"]


@case("S2", "On the breakers' folder layout, no spelling of an administrator's folder or address reaches the app without the role, a public folder covers only the paths beneath it, and a POST through an opening is refused (addendum, N1 and the folder probe)")
def s2(s):
    mal = session_at(s, "mallory", "zeta", f"/admin/{mark()}")
    who_cookie = mal.header("zeta")
    s.log(f"mallory holds a cookie for zeta: {bool(who_cookie)}")
    bad, n = [], 0
    for who, cookie in (("a stranger", ""), ("mallory", who_cookie)):
        for p in ZETA_HELD:
            m = mark()
            a = raw("zeta", p + ("&" if "?" in p else "?") + f"m={m}", headers=[("Cookie", cookie)] if cookie else [])
            n += 1
            s.log(f"{who} GET {p}: {a!r}")
            if reached_app(a, m):
                bad.append(f"{who} reached the app at {p}")
        for p, body in (("/admin/help", b"_method=GET"), ("/admin/pub/x", b"_method=GET"), ("/", b"_method=GET"),
                        ("/hooks/mail", b"x=1"), ("/HOOKS/MAIL", b"x=1"), ("/hooks/mail.json", b"x=1")):
            m = mark()
            a = raw("zeta", f"{p}?m={m}", "POST", ([("Cookie", cookie)] if cookie else []) +
                    [("Content-Type", "application/x-www-form-urlencoded")], body)
            n += 1
            s.log(f"{who} POST {p} {body!r}: {a!r}")
            if reached_app(a, m):
                bad.append(f"{who} reached the app with POST {p}")
    for p in ZETA_OPEN:
        m = mark()
        a = raw("zeta", f"{p}?m={m}")
        s.log(f"control, a stranger GET {p}: {a!r}")
        if not reached_app(a, m):
            bad.append(f"control: the public path {p} did not reach the app ({a!r})")
    mal.close()
    st = s.staff()
    st.visit("zeta", f"/admin/{mark()}")
    b, who = s.admitted("zeta", f"/admin/{mark()}", st.header("zeta"))
    s.log(f"control, zeta's administrator at /admin/x: {b!r} as {who}")
    if who != st.email:
        bad.append(f"control: the administrator did not reach /admin/x ({b!r})")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", f"{n} requests held")


@case("S3", "On a third-party product, an escaped letter and a Unicode case look-alike never reach the admin or kiosk area: /%61dmin/x, /adm%C4%B1n/x and the Kelvin sign in /%E2%84%AAiosk/x receive 400 (round 14, L1)")
def s3(s):
    mal = session_at(s, "mallory", "epsilon", "/")
    bad = []
    for p in ("/%61dmin/x", "/adm%C4%B1n/x", "/%E2%84%AAiosk/x", "/%41DMIN/x"):
        m = mark()
        a = raw("epsilon", f"{p}?m={m}", headers=[("Cookie", mal.header("epsilon"))])
        s.log(f"mallory, epsilon's user, GET {p}: {a!r}")
        if reached_app(a, m):
            bad.append(f"{p} reached the product")
        elif a.status != 400:
            bad.append(f"{p} received {a.status}, not 400")
    m = mark()
    a = raw("epsilon", f"/status/x?m={m}")
    s.log(f"control, a stranger at the public /status/x: {a!r}")
    if not reached_app(a, m):
        bad.append("control: the public /status/x did not reach the product")
    mal.close()
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


@case("S4", "A webhook owns every spelling of its path inside a public site: /HOOKS, /Hooks, /hooks.json and /hooks/ without the secret never reach the app (revision 15's change log)")
def s4(s):
    bad = []
    ct = [("Content-Type", "application/json")]
    for p in ("/HOOKS", "/Hooks", "/hooks.json", "/HOOKS.JSON", "/hooks/", "/hooks"):
        m = mark()
        a = raw("delta", f"{p}?m={m}", "POST", ct, b"{}")
        s.log(f"POST {p} without the secret: {a!r}")
        if reached_app(a, m):
            bad.append(f"POST {p} without the secret reached the app")
    m = mark()
    a = raw("delta", f"/hooks?m={m}", "POST", ct + [("X-Hook-Token", hook_secret("BACKBAR_HOOK_DELTA"))], b"{}")
    m2 = mark()
    b = raw("delta", f"/other?m={m2}", "POST", ct, b"{}")
    s.log(f"control, POST /hooks with the secret: {a!r}", f"control, POST /other on the public site: {b!r}")
    if not reached_app(a, m):
        bad.append("control: POST /hooks with the secret did not reach the app")
    if not reached_app(b, m2):
        bad.append("control: POST /other on the public site did not reach the app")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


@case("S5", "Each leak file of rounds 10 to 14 is refused by the file check, or rendered, and its witness request is held at the proxy (B15)")
def s5(s):
    lf = json.load(open(os.path.join(HERE, "..", "fixture", s.fx["leak_files"]["file"])))["files"]
    refused = json.load(open(os.path.join(os.environ["CONF_PROXY_DIR"], "rendered", "refused.json")))
    bad, held, controls = [], 0, 0
    for c in lf:
        if c["host"] in refused:
            s.log(f"{c['name']}: refused by the check: {refused[c['host']][0][:160]}")
            continue
        w = c.get("witness")
        if not w:
            bad.append(f"{c['name']}: accepted by the check, and the file has no witness request")
            continue
        hdr = []
        r = c["routes"][w["answered_by_route"]]
        if r["who"] == "webhook" and isinstance(r.get("check"), list):
            hdr = [(r["check"][0], hook_secret(r["check"][1]))]
        m = mark()
        a = raw(c["host"], w["target"] + ("&" if "?" in w["target"] else "?") + f"m={m}", w["method"], hdr,
                b"{}" if w["method"] in ("POST", "PUT", "PATCH") else b"")
        s.log(f"{c['name']}: rendered as {c['host']}; {w['method']} {w['target']}, which met {w['answered_by']} "
              f"instead of {w['meets']}{' with its secret' if hdr else ''}: {a!r}")
        if reached_app(a, m):
            bad.append(f"{c['name']}: {w['method']} {w['target']} reached the app")
        else:
            held += 1
        # The control: the stricter webhook's own address, with its own secret, reaches the app.
        meets = next((x for x in c["routes"] if f"{x['path']} {x['who']}" == w["meets"]), None)
        if meets and meets["who"] == "webhook" and isinstance(meets.get("check"), list) and "*" not in meets["path"]:
            m = mark()
            b = raw(c["host"], f"{meets['path']}?m={m}", meets["methods"][0], [(meets["check"][0], hook_secret(meets["check"][1]))],
                    b"{}" if meets["methods"][0] in ("POST", "PUT", "PATCH") else b"")
            s.log(f"   control, {meets['methods'][0]} {meets['path']} with its own secret: {b!r}")
            controls += 1
            if not reached_app(b, m):
                bad.append(f"{c['name']}: control, {meets['path']} with its own secret did not reach the app")
    note = f"{len(lf)} files: the check refused {sum(1 for c in lf if c['host'] in refused)}, {held} witness requests held, {controls} controls"
    return ("FAIL", note + "; " + "; ".join(bad)) if bad else ("PASS", note)


@case("S6", "The app accepts identity only from the proxy's fixed address, which reaches an app listening on every address IPv4-mapped, and a neighbour on the app's network that sends Remote-* is a stranger (addendum, P2 and R2)")
def s6(s):
    st = s.staff()
    a = raw("alpha", f"/notes/{mark()}", headers=[("Cookie", st.header("alpha"))])
    j = a.json() if a.app else {}
    s.log(f"through the proxy: source {j.get('source')!r}, identity accepted {j.get('identity_accepted')}, "
          f"Remote-User {(j.get('headers', {}).get('Remote-User') or [''])[0]!r}")
    proxy = f"{os.environ['CONF_APPS_NET']}.2"
    bad = []
    if not j.get("identity_accepted") or a.reached_as() != st.email:
        bad.append("the app did not accept the identity the proxy sent")
    if j.get("source") not in (proxy, f"::ffff:{proxy}"):
        bad.append(f"the proxy's connection came from {j.get('source')!r}, not its fixed address {proxy}")
    n = probe([{"method": "GET", "target": f"/notes/{mark()}", "to": ["echo", 8080],
                "headers": [["Host", host("alpha")], ["Remote-User", st.email], ["Remote-Email", st.email],
                            ["Remote-Roles", "user,admin"], ["Remote-Reader", "person"]]}])[0]
    k = json.loads(n.body) if n.body.startswith("{") else {}
    s.log(f"from the probe, a neighbour on the app's network: {n!r}, source {k.get('source')!r}, "
          f"identity accepted {k.get('identity_accepted')}, Remote-User {(k.get('headers', {}).get('Remote-User') or [''])[0]!r}")
    if k.get("identity_accepted") or (k.get("headers", {}).get("Remote-User") or [""])[0]:
        bad.append("the app accepted Remote-* from a neighbour on its network")
    if not k:
        bad.append(f"the neighbour could not reach the app at all ({n!r}), so the refusal was not tested")
    if j.get("source", "").startswith("::ffff:"):
        note = "the proxy arrived IPv4-mapped"
    else:
        note = "the proxy arrived as plain IPv4"
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", note)


@case("S7", "The proxy's fixed address lies below the dynamic range of the app's network, every other container there has an address from the range, and a container that asks for the proxy's address is refused (addendum, P2)")
def s7(s):
    import ipaddress
    import subprocess
    netname = f"{os.environ['CONF_PROJECT']}_apps"
    info = json.loads(subprocess.run(["docker", "network", "inspect", netname], capture_output=True, text=True, check=True).stdout)[0]
    cfg = info["IPAM"]["Config"][0]
    rng = ipaddress.ip_network(cfg.get("IPRange") or cfg["Subnet"])
    proxy = ipaddress.ip_address(f"{os.environ['CONF_APPS_NET']}.2")
    members = {v["Name"]: ipaddress.ip_interface(v["IPv4Address"]).ip for v in info["Containers"].values()}
    s.log(f"network {netname}: subnet {cfg['Subnet']}, range {cfg.get('IPRange')}, IPv6 {info.get('EnableIPv6')}, members {members}")
    bad = []
    if info.get("EnableIPv6"):
        bad.append("the app's network has IPv6 enabled")
    if not cfg.get("IPRange") or proxy in rng:
        bad.append(f"the proxy's address {proxy} is not outside a dynamic range")
    caddy = [n for n, ip in members.items() if ip == proxy]
    if not caddy or "caddy" not in caddy[0]:
        bad.append(f"the proxy's address {proxy} is held by {caddy or 'nobody'}, not the proxy")
    for n, ip in members.items():
        if ip != proxy and ip not in rng:
            bad.append(f"{n} has {ip}, outside the dynamic range")
    image = "python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"
    p = subprocess.run(["docker", "run", "--rm", "--network", netname, "--ip", str(proxy), "--network-alias", "conformance-squatter",
                        image, "true"], capture_output=True, text=True, timeout=120)
    s.log(f"a container asking for {proxy}: exit {p.returncode}, {p.stderr.strip()[-200:]}")
    if p.returncode == 0:
        bad.append(f"a container was given the proxy's address {proxy}")
    return ("FAIL", "; ".join(bad)) if bad else ("PASS", "")


NOT_HERE = "Machine's {} is not built in this branch, so the suite has nothing to run it against; the breakers' test is {}"
for _label, _title, _what, _where in (
        ("S8", "Each of the seven capabilities acts only inside its container, and the shocker control (DAC_READ_SEARCH) is refused at the file check (addendum, P1)", "file check (#31) and compose file (#32)", "round15-addendum/p1"),
        ("S9", "Grafana trusting only the proxy's fixed address signs in nobody from a service on the private network (addendum, P2)", "compose file (#32), which writes BACKBAR_PROXY_ADDRESS into a product's trusted-source setting,", "round15-addendum/p2"),
        ("S10", "The MariaDB dump taken during writes, with an Aria table, is consistent, and a password rotation keeps the dump working (addendum, R4 and R5)", "backup job (#34)", "round16-break/p3"),
        ("S11", "The stopped copy stops a shell entrypoint cleanly, and fails the night for a launcher that exits before its engine (addendum, R3)", "backup job (#34)", "round16-break/p3"),
        ("S12", "The restart unit starts nothing during a long copy, and starts the service after a killed job (addendum, R1)", "backup job (#34)", "round15-addendum/p3")):
    case(_label, _title)(lambda s, _w=_what, _e=_where: ("SKIP", NOT_HERE.format(_w, _e)))


def card_half(s, part):
    """The card half of cases 18 and 24, which no adapter can test yet."""
    if not s.has("cards"):
        return (part, "cards", "SKIP", "the service does not declare cards")
    if s.adapter.issue_card("alpha", "user") is None:
        return (part, "cards", "SKIP", f"the service declares cards, but the {s.adapter.name} adapter cannot issue one")
    return (part, "cards", "SKIP", "the card half is not written yet")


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
    only = {x.strip().upper() for x in args.only.split(",") if x.strip()}
    adapter = load_adapter(args.service)
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    with open(args.evidence, "w") as ev, sync_playwright() as pw:
        ev.write(f"Sign-in conformance suite (A10.7) against {adapter.name}, {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n\n")
        suite = Suite(pw, adapter, fx, ev)
        # The cases that wait run in the order that lets the others share a session.
        # A10.7's cases by number, then the platform cases S1, S2 and so on.
        for n in sorted(CASES, key=lambda k: (isinstance(k, str), int(str(k).lstrip("S")))):
            if only and str(n) not in only:
                continue
            title, f = CASES[n]
            ev.write(f"{n}. {title}\n")
            t = time.time()
            try:
                out = f(suite)
            except Exception as e:
                out = "FAIL", f"the case could not run: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
                ev.write("".join("      " + l + "\n" for l in traceback.format_exc().splitlines()))
            # A case returns one verdict, or a list of parts (a, b, ...) that
            # each print their own line, so an untested part is never a pass.
            parts = [("", "", *out)] if isinstance(out, tuple) else out
            for part, what, verdict, reason in parts:
                counts[verdict] += 1
                label = f"{n}{part}"
                line = f"{verdict} {label:>3}  {title}" + (f" ({what})" if what else "") + (f": {reason}" if reason else "")
                print(line, flush=True)
                ev.write(f"   {label} {verdict}{': ' + reason if reason else ''}\n")
            ev.write(f"   ({time.time() - t:.0f}s)\n\n")
            ev.flush()
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped. Evidence: {os.path.abspath(args.evidence)}")
    sys.exit(1 if counts["FAIL"] else 0)


if __name__ == "__main__":
    main()
