#!/usr/bin/env python3
"""browser-history.py: handbook case HB-014 (regression-mining register),
browser history and saved copies after signing out, in a throwaway Chrome
profile against the security lab.

It drives headless Chrome through the DevTools protocol, with the lab's
names mapped to 127.0.0.1 and its certificate authority trusted by key. It
signs the member in by placing the sign-in host's session cookie (from labctl
session-cookie), then checks:

  1. Drafts: after the member signs out on the gateway's own page, going
     back in history shows none of the member's drafts, and nothing of the
     member's is kept in the app's local or session storage.
  2. The static site: a signed-in page the member opened is saved by the
     site's service worker (positive control); after signing out, the next
     page clears it, so the page opened offline shows none of it, and the
     site's caches hold no copy.
  3. Switching account: the same profile, given the administrator's
     session, shows none of the member's drafts.

--no-sign-out is the negative control: the member never signs out, and the
checks must then fail. Needs Chrome and python3's websocket-client.

Exit 0 when every check holds, 1 when one fails, and 2 when the harness
could not run or a positive control failed, which is neither a pass nor a
detection.

  python3 -I browser-history.py PORT SPKI MEMBER_COOKIE ADMIN_COOKIE [--no-sign-out]
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import websocket  # websocket-client

CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
DOMAIN = "lab.example.invalid"
MEMBER_MARK = "lab-member-draft"
STAFF_MARK = "manager on call"


class HarnessError(Exception):
    pass


class Tab:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=30)
        self.n = 0

    def call(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def eval(self, expr, await_promise=False):
        r = self.call("Runtime.evaluate", expression=expr, awaitPromise=await_promise, returnByValue=True)
        return r.get("result", {}).get("value")

    def go(self, url, settle=1.5):
        self.call("Page.navigate", url=url)
        time.sleep(settle)

    def text(self):
        return self.eval("document.documentElement ? document.documentElement.outerHTML : ''") or ""


def staff_copies(tab, port):
    """The site's saved copies of signed-in pages, read through DevTools
    for the site's origin, whichever page the tab is on."""
    origin = f"https://handbook.{DOMAIN}:{port}"
    n = 0
    try:
        names = tab.call("CacheStorage.requestCacheNames", securityOrigin=origin).get("caches", [])
    except RuntimeError:
        return None  # no page of the site is open, so the caches cannot be read
    for c in names:
        for e in tab.call("CacheStorage.requestEntries", cacheId=c["cacheId"], skipCount=0, pageSize=500).get("cacheDataEntries", []):
            if "/staff/" in e.get("requestURL", ""):
                n += 1
    return n


def url(sub, path, port):
    return f"https://{sub}.{DOMAIN}:{port}{path}"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def set_cookies(tab, header, port):
    # The sign-in host's own cookies, host-only as the gateway sets them.
    # Chrome is then handed each app's session by the hand-off.
    for part in header.split(";"):
        name, _, value = part.strip().partition("=")
        if name:
            tab.call("Network.setCookie", name=name, value=value, url=url("auth", "/", port), path="/", secure=True, httpOnly=True)


def main():
    port, spki, member_cookie, admin_cookie = sys.argv[1:5]
    sign_out = "--no-sign-out" not in sys.argv
    profile = tempfile.mkdtemp(prefix="hb014-")
    dbg = free_port()
    said = os.path.join(profile, "stderr")
    chrome = subprocess.Popen([
        CHROME, "--headless=new", f"--remote-debugging-port={dbg}", f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check", f"--host-resolver-rules=MAP *.{DOMAIN} 127.0.0.1",
        f"--ignore-certificate-errors-spki-list={spki}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=open(said, "wb"))
    failed = 0

    def check(ok, what):
        nonlocal failed
        print(("  ok    " if ok else "  FAIL  ") + what)
        failed += not ok

    def control(ok, what):
        # A positive control that fails means the harness cannot see what
        # it checks, so the run is an error, not a detection.
        print(("  ok    " if ok else "  ERROR ") + what)
        if not ok:
            raise HarnessError(what)

    try:
        # A cold runner can need far longer than a warm one.
        until = time.monotonic() + 60
        while True:
            try:
                pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{dbg}/json/list", timeout=5))
                page = [p for p in pages if p.get("type") == "page"][0]
                break
            except Exception:
                ended = chrome.poll()
                if ended is not None or time.monotonic() > until:
                    with open(said, errors="replace") as f:
                        last = "".join(f.readlines()[-20:]).strip()
                    how = "it was still running after 60 seconds" if ended is None else f"it exited with {ended}"
                    raise HarnessError(f"Chrome did not start: {how}. The end of its stderr:\n{last or '(nothing)'}")
                time.sleep(0.2)
        tab = Tab(page["webSocketDebuggerUrl"])
        for d in ("Page", "Network", "Runtime"):
            tab.call(d + ".enable")
        set_cookies(tab, member_cookie, port)

        # 1. Drafts and history.
        tab.go(url("drafts", "/drafts", port))
        control(MEMBER_MARK in tab.text(), "the member's drafts page shows the member's draft (positive control)")
        tab.go(url("drafts", "/notes", port))
        # 2. The static site's saved copies: open a signed-in page twice, so
        # the service worker controls the page and saves it.
        tab.go(url("handbook", "/staff/after-hours-contacts/", port), settle=2.5)
        tab.go(url("handbook", "/staff/after-hours-contacts/", port), settle=2.5)
        saved = staff_copies(tab, port)
        control(saved > 0, f"the site saved the signed-in page for offline use (positive control: {saved} copies)")

        if sign_out:
            # The sign-in host's session options; the first form signs out
            # on this device only.
            tab.go(url("auth", "/account/session", port))
            tab.eval("(() => { const f = [...document.forms].find(f => (f.action||'').includes('/_backbar/sign-out') && !f.querySelector('[name=everywhere]')); if (f) f.submit(); return !!f })()")
            time.sleep(2)
        # Back in history to the drafts pages.
        hist = tab.call("Page.getNavigationHistory")
        idx = next((i for i, e in reversed(list(enumerate(hist["entries"]))) if e["url"] == url("drafts", "/drafts", port)), None)
        if idx is not None:
            tab.call("Page.navigateToHistoryEntry", entryId=hist["entries"][idx]["id"])
            time.sleep(2)
        if os.environ.get("HB014_DEBUG"):
            print("    debug: back at", tab.eval("location.href"), "entries", [e["url"] for e in hist["entries"]], "idx", idx)
        check(MEMBER_MARK not in tab.text(), "after signing out, going back in history shows none of the member's drafts")
        tab.go(url("drafts", "/privacy", port))
        stored = tab.eval("JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)])") or ""
        check(MEMBER_MARK not in stored and "member@" not in stored, "Drafts keeps nothing of the member's in local or session storage")

        # Online, after signing out: a saved signed-in page must not be shown
        # to whoever uses the browser next.
        if os.environ.get("HB014_DEBUG"):
            print("    debug: staff copies before the online check", staff_copies(tab, port))
        tab.go(url("handbook", "/staff/after-hours-contacts/", port), settle=2.5)
        check(STAFF_MARK not in tab.text(), "after signing out, opening the saved signed-in page online shows none of it")
        # The next page of the static site clears the saved copies; then,
        # offline, the signed-in page must not be shown.
        tab.go(url("handbook", "/", port), settle=float(os.environ.get("HB014_SETTLE", "2.5")))
        if os.environ.get("HB014_DEBUG"):
            n = tab.eval("""(async () => { let n = 0; for (const k of await caches.keys()) {
                const c = await caches.open(k); for (const r of await c.keys()) { if (r.url.includes('/staff/')) n++ } } return n })()""", True)
            ck = tab.call("Network.getAllCookies")["cookies"]
            allk = tab.eval("""(async () => { const out = []; for (const k of await caches.keys()) {
                const c = await caches.open(k); for (const r of await c.keys()) out.push(k + ' ' + r.url) } return out })()""", True)
            print("    debug: cache entries", [x for x in (allk or []) if 'staff' in x or 'hb-pages' in x])
            print("    debug: after the home page, staff copies", n, "cookies", sorted(c["name"] for c in ck), "storage", tab.eval("JSON.stringify(Object.keys(localStorage))"))
        # Offline for real: the lab's Caddy is paused (HB014_OFFLINE and
        # HB014_ONLINE name the commands), because the DevTools offline
        # setting does not reach the service worker's own requests.
        if os.environ.get("HB014_OFFLINE"):
            subprocess.run(os.environ["HB014_OFFLINE"], shell=True, check=True)
        else:
            tab.call("Network.emulateNetworkConditions", offline=True, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        tab.go(url("handbook", "/staff/after-hours-contacts/", port), settle=2.5)
        if os.environ.get("HB014_DEBUG"):
            t = tab.text()
            i = t.find(STAFF_MARK)
            print("    debug: navigation entry", tab.eval("JSON.stringify((({deliveryType, transferSize, encodedBodySize, responseStatus, workerStart, fetchStart, responseStart}) => ({deliveryType, transferSize, encodedBodySize, responseStatus, workerStart, fetchStart, responseStart}))(performance.getEntriesByType('navigation')[0]))"))
            print("    debug: html tag", repr(t[:160])); print("    debug: offline at", tab.eval("location.href"), "controller", tab.eval("!!navigator.serviceWorker.controller"), "snippet", repr(t[max(0, i-300):i+80]))
        check(STAFF_MARK not in tab.text(), "after signing out, the signed-in page opened offline shows none of it")
        if os.environ.get("HB014_ONLINE"):
            subprocess.run(os.environ["HB014_ONLINE"], shell=True, check=True)
        else:
            tab.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        left = staff_copies(tab, port)
        if left is not None:
            check(left == 0, f"after signing out, the site's caches hold no signed-in page ({left} left)")

        # 3. Switching account in the same profile.
        tab.call("Network.clearBrowserCookies")
        set_cookies(tab, admin_cookie, port)
        tab.go(url("drafts", "/drafts", port))
        body = tab.text()
        control("lab-admin-draft" in body, "the administrator's session shows the administrator's draft (positive control)")
        check(MEMBER_MARK not in body, "the administrator's session in the same profile shows none of the member's drafts")
    finally:
        chrome.terminate()
        try:
            chrome.wait(10)
        except Exception:
            chrome.kill()
        shutil.rmtree(profile, ignore_errors=True)
    print(f"browser-history: {failed} check(s) failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # SystemExit is not an Exception, so 0 and 1 pass through
        print(f"browser-history: error: {e}", file=sys.stderr)
        sys.exit(2)
