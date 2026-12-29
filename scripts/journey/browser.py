#!/usr/bin/env python3
"""browser.py -- what a person does in a browser during the journey.

  browser.py setup EMAIL          sign in for the first time; the setup code is on stdin
  browser.py signin EMAIL         sign in with the code from the email and the kept authenticator
  browser.py give APP ROLE EMAIL  give a person a role
  browser.py take APP ROLE EMAIL  take that role away again
  browser.py group NAME EMAIL...  make a group with these members
  browser.py leave NAME EMAIL     remove a member from a group
  browser.py suspend EMAIL        suspend a person's access
  browser.py visitor URL          a visitor without a session must reach the sign-in page
  browser.py save URL TEXT        save a note and read it back
  browser.py saves URL WORD FILE  save "WORD 1", "WORD 2" ... until FILE.stop exists, and
                                  write each number with its answer to FILE
  browser.py notes URL            print the notes that the page shows, one JSON string a line

DOMAIN is the server's domain, MAILBOX the mail stand-in's address, and CONTRACT
the version of the guard contract in the server's apps/auth/auth.caddy. The
session and the authenticator's secret stay in ~/browser. Codes, secrets and
cookies are never printed.
"""
import base64
import hashlib
import hmac
import html
import http.cookiejar
import json
import os
import re
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DOMAIN = os.environ["DOMAIN"]
AUTH, HOME = "https://auth." + DOMAIN, os.path.expanduser("~/browser")
SECRET, JAR, STEP = (os.path.join(HOME, n) for n in ("authenticator", "session", "last-step"))


def die(text):
    sys.exit("browser.py: ERROR: " + text)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


os.umask(0o077)
os.makedirs(HOME, exist_ok=True)
# A cookie without a domain goes back to its own host only, as in a browser.
POLICY = http.cookiejar.DefaultCookiePolicy(strict_ns_domain=http.cookiejar.DefaultCookiePolicy.DomainStrictNonDomain)
jar = http.cookiejar.LWPCookieJar(JAR, policy=POLICY)
if os.path.exists(JAR):
    jar.load(ignore_discard=True)
web = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context()), NoRedirect(),
                                  urllib.request.HTTPCookieProcessor(jar))


def ask(url, form=None, origin="null"):
    head = {"Origin": origin, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"} if form is not None else {}
    data = urllib.parse.urlencode(form, doseq=True).encode() if form is not None else None
    try:
        r = web.open(urllib.request.Request(url, data=data, headers=head), timeout=30)
    except urllib.error.HTTPError as e:
        r = e
    body = r.read().decode("utf-8", "replace")
    jar.save(ignore_discard=True)
    return r.status, r.headers.get("Location") or onward(url, r.headers.get("Refresh")), body


def onward(url, refresh):
    """Also reads a page that goes on at once: its address, or ""."""
    wait, _, to = (refresh or "").partition(";url=")
    return to if wait == "0" and url.startswith(AUTH + "/") else ""


def follow(url):
    for _ in range(8):  # the hand-off goes through /_backbar on both hosts
        status, to, body = ask(url)
        if not to:
            break
        url = urllib.parse.urljoin(url, to)
    return status, url, body


def hidden(body):
    return {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', body)}


def mailbox(path):
    with urllib.request.urlopen(os.environ["MAILBOX"] + "/api/v1/" + path, timeout=15) as r:
        return json.load(r)


def messages(email):
    """The IDs of the messages to this address, the newest first."""
    return [m["ID"] for m in mailbox("search?limit=200&query=" + urllib.parse.quote(f'to:"{email}"'))["messages"]]


def totp():
    """A code of a time step that this browser has not used, because the gateway refuses a repeat."""
    last = int(open(STEP).read()) if os.path.exists(STEP) else 0
    while int(time.time()) // 30 <= last:
        time.sleep(1)
    step, secret = int(time.time()) // 30, open(SECRET).read()
    with open(STEP, "w") as f:
        f.write(str(step))
    d = hmac.new(base64.b32decode(secret + "=" * (-len(secret) % 8)), struct.pack(">Q", step), hashlib.sha1).digest()
    return f"{(struct.unpack('>I', d[d[-1] & 15:][:4])[0] & 0x7fffffff) % 10**6:06d}"


def after_code(to):
    """The status of a right code that goes on to TO. From guard contract 7, a page and not a redirect leaves the sign-in
    host. For an address that the gateway does not serve, a redirect goes to the sign-in host's own welcome page."""
    leaves = not urllib.parse.urljoin(AUTH, to).startswith(AUTH + "/")
    return 200 if leaves and int(os.environ["CONTRACT"]) >= 7 else 302


def by_email(email):
    """Sign in with the emailed code, and return the page that asks for the authenticator."""
    jar.clear()
    status, at, body = follow(f"https://{DOMAIN}/signed-in")
    if status != 200 or not at.startswith(AUTH + "/login"):
        die(f"the sign-in page did not open (status {status} at {at.split('?')[0]})")
    before = set(messages(email))
    status, _, body = ask(AUTH + "/request", {**hidden(body), "email": email})
    if status != 200:
        die(f"asking for a code answered {status}")
    end = time.time() + 120
    while not (new := [m for m in messages(email) if m not in before]):
        if time.time() > end:
            die("no email with a sign-in code arrived within two minutes")
        time.sleep(2)
    code = re.search(r"(?<!\d)\d{6}(?!\d)", mailbox("message/" + new[0])["Text"])
    if not code:
        die("the email has no six-digit code")
    status, to, _ = ask(AUTH + "/verify-code", {**hidden(body), "code": code[0]})
    if not to or status != after_code(to):
        die(f"the code from the email answered {status} and goes on to {to.split('?')[0] or 'no page'}")
    status, door, _ = ask(AUTH + "/admin/")
    if status != 302 or not urllib.parse.urljoin(AUTH, door).startswith(AUTH + "/totp"):
        die(f"the administration page answered {status} and did not ask for the authenticator")
    return urllib.parse.urljoin(AUTH, door)


def opened():
    status, _, _ = ask(AUTH + "/admin/")
    if status != 200:
        die(f"the administration page answered {status}")
    print("signed in with both factors; the administration page is open")


def setup(email):
    code, door = sys.stdin.read().strip(), by_email(email)
    if not code:
        die("the setup code is empty")
    status, _, _ = ask(AUTH + "/totp/setup", {**hidden(ask(door)[2]), "code": code})
    if status != 303:
        die(f"the setup code answered {status}")
    body = ask(door)[2]
    key = re.search(r'<p class="setup-key">([A-Z2-7 ]+)</p>', body)
    if not key:
        die("the page after the setup code shows no key for the authenticator")
    with open(SECRET, "w") as f:
        f.write(key[1].replace(" ", ""))
    status, _, _ = ask(AUTH + "/totp/setup/confirm", {**hidden(body), "code": totp()})
    if status not in (200, 302):
        die(f"the authenticator's first code answered {status}")
    opened()


def signin(email):
    door = by_email(email)
    status, _, _ = ask(AUTH + "/totp", {**hidden(ask(door)[2]), "code": totp()})
    if status not in (200, 302):
        die(f"the authenticator's code answered {status}")
    opened()


def change(page, path, fields):
    """Send a form of the administration page, and return what the page shows afterwards."""
    status, _, body = ask(AUTH + page)
    if status != 200:
        die(f"the administration page {page} answered {status}")
    status, _, _ = ask(AUTH + path, {"csrf": hidden(body).get("csrf"), **fields}, AUTH)
    if status not in (302, 303):
        die(f"the form {path} answered {status}")
    return html.unescape(ask(AUTH + page)[2])


def give(app, role, email):
    if email not in change(f"/admin/apps/{app}", f"/admin/apps/{app}/save", {"c": f"give|{role}|person|{email}|0"}):
        die(f"{app} does not show {email} after the role {role} was given")
    print(f"{email} has the role {role} in {app}")


def take(app, role, email):
    if email in change(f"/admin/apps/{app}", f"/admin/apps/{app}/save", {"c": f"take|{role}|person|{email}|0"}):
        die(f"{app} still shows {email} after the role {role} was taken away")
    print(f"{email} no longer has the role {role} in {app}")


def group(name, *emails):
    change("/admin/groups/new", "/admin/groups", {"from": "new", "kind": "list", "label": name})
    page = f"/admin/groups/{name}"
    # Several addresses are added on a second page, which asks the administrator to confirm them.
    status, _, body = ask(f"{AUTH}{page}/members", {"csrf": hidden(ask(AUTH + page)[2]).get("csrf"), "emails": "\n".join(emails)}, AUTH)
    offered = [html.unescape(e) for e in re.findall(r'name="add" value="([^"]+)"', body)]
    if status != 200 or sorted(offered) != sorted(emails):
        die(f"the page that confirms the members of {name} answered {status} and offers {offered}")
    shown = change(page, f"{page}/members/confirm", {"add": offered})
    if missing := [e for e in emails if e not in shown]:
        die(f"the group {name} does not show {missing}")
    print(f"the group {name} has {len(emails)} members")


def leave(name, email):
    if email not in html.unescape(ask(f"{AUTH}/admin/groups/{name}")[2]):
        die(f"{email} is not in the group {name}")
    if email in change(f"/admin/groups/{name}", f"/admin/groups/{name}/members/delete", {"email": email}):
        die(f"the group {name} still shows {email}")
    print(f"{email} is no longer in the group {name}")


def suspend(email):
    if 'action="/admin/people/restore"' not in change("/admin/people?email=" + urllib.parse.quote(email), "/admin/people/suspend", {"email": email}):
        die(f"the page of {email} does not show the suspension")
    print(f"the access of {email} is suspended")


def visitor(url):
    global web
    web = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context()), NoRedirect(),
                                      urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar(POLICY)))
    status, at, _ = follow(url)
    if status != 200 or not at.startswith(AUTH + "/login"):
        die(f"a visitor got status {status} at {at.split('?')[0]}, not the sign-in page")
    print("a visitor is asked to sign in")


def post(url, text):
    return ask(url, {"body": text}, "https://" + urllib.parse.urlsplit(url).hostname)[0]


def page_notes(url):
    status, at, body = follow(url)
    if status != 200 or at.split("?")[0] != url:
        die(f"the signed-in person got status {status} at {at.split('?')[0]}")
    return body


def save(url, text):
    page_notes(url)
    status = post(url, text)
    if status != 303:
        die(f"saving a note answered {status}")
    if html.escape(text) not in page_notes(url):
        die("the saved note is not on the page")
    print("a note was saved and read back")


def saves(url, word, path):
    page_notes(url)
    n = 0
    with open(path, "w") as f:
        while not os.path.exists(path + ".stop"):
            n, begun = n + 1, time.time()
            try:
                answer = post(url, f"{word} {n}")
            except Exception as e:
                answer = type(e).__name__
            f.write(f"{n} {answer}\n")
            f.flush()
            time.sleep(max(0, 1 - (time.time() - begun)))
    print(f"{n} saves sent")


def notes(url):
    for t in re.findall(r'<p class="note-body">(.*?)</p>', page_notes(url), re.S):
        print(json.dumps(html.unescape(t)))


COMMANDS = {f.__name__: f for f in (setup, signin, give, take, group, leave, suspend, visitor, save, saves, notes)}
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    COMMANDS[sys.argv[1]](*sys.argv[2:])
