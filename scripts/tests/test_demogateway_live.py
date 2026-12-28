#!/usr/bin/env python3
"""The standard and the demonstration gateway together, from generated files
(docs/07-auth.md, "A demonstration gateway beside the standard one").

    python3 -I scripts/tests/test_demogateway_live.py

Starts the server repo of test_demogateway.py with Docker Compose, in a
project of its own: the pinned Caddy, both builds of the sign-in gateway, and
an app behind each. The server's own check passes it first. A person then
signs in at each gateway, and the test shows that

  - each session opens its own app and is refused by the other gateway's
    guards and sign-in host;
  - of all the cookies set, a browser takes only the sign-out mark to the
    other gateway's sites.

Needs Docker, openssl and the pinned images, which it pulls.
"""
import html
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_demogateway as repo  # noqa: E402

SOURCES = repo.REPO / "scripts/containment/sources.tsv"
STAFF, CLUB, REQUESTS = "staff.demo.test", "club.show.demo.test", "requests.show.demo.test"
AUTH, DEMO = "auth.demo.test", "auth.show.demo.test"
SESSION = "__Host-backbar-session"
MARKS = {"__Secure-vps_signed_out", "vps_signed_out"}
PERSON = "member@example.invalid"

# What this computer needs and a server does not: ports of its own on the
# loopback address, and a mail server that the standard gateway trusts.
OVERRIDE = """services:
  caddy:
    ports: !override
      - "127.0.0.1::443"
  auth:
    environment:
      - SSL_CERT_FILE=/mail-ca.pem
    volumes:
      - ./mail/cert.pem:/mail-ca.pem:ro
    networks:
      mail: {}
  requests:
    platform: linux/amd64
  mailpit:
    image: axllent/mailpit:v1.35.1@sha256:1f1a10999bb1ff72519f4d2693b1e08d878dd90f3beeb6abb5ecf1889f960721
    user: "65532:65532"
    environment:
      - MP_SMTP_TLS_CERT=/cert.pem
      - MP_SMTP_TLS_KEY=/key.pem
      - MP_SMTP_REQUIRE_STARTTLS=true
      - MP_DISABLE_VERSION_CHECK=true
    volumes:
      - ./mail/cert.pem:/cert.pem:ro
      - ./mail/key.pem:/key.pem:ro
    healthcheck:
      test: ["CMD", "/mailpit", "readyz"]
      interval: 2s
      retries: 20
    networks:
      mail: {}
networks:
  mail:
    internal: true
"""


class Browser:
    """Keeps cookies as a browser does: by the host that set them, or by the
    domain they name."""

    def __init__(self, port):
        self.port, self.jar = port, {}

    def cookies(self, host):
        return {name: value for (name, at, wide), value in self.jar.items()
                if host == at or (wide and host.endswith("." + at))}

    def ask(self, method, url, form=None, cookies=None, site=None):
        u = urllib.parse.urlsplit(url)
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=20)
        c = http.client.HTTPSConnection(u.hostname, timeout=20)
        tls = ssl.create_default_context()
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.check_hostname, tls.verify_mode = False, ssl.CERT_NONE  # Caddy's local CA
        c.sock = tls.wrap_socket(raw, server_hostname=u.hostname)
        send = self.cookies(u.hostname) if cookies is None else cookies
        headers = {"Accept": "text/html"}
        if site:  # a page opened in the browser's window, from its address bar ("none") or by a link
            headers |= {"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        if send:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in send.items())
        if method == "POST":
            headers |= {"Content-Type": "application/x-www-form-urlencoded", "Origin": f"https://{u.hostname}",
                        "Sec-Fetch-Site": "same-origin"}
        try:
            c.request(method, (u.path or "/") + (f"?{u.query}" if u.query else ""),
                      urllib.parse.urlencode(form) if form is not None else None, headers)
            r = c.getresponse()
            body = r.read().decode(errors="replace")
        finally:
            c.close()
        if cookies is None:
            for line in r.headers.get_all("Set-Cookie") or []:
                self.keep(u.hostname, line)
        # Also reads a page that goes on at once.
        wait, _, onward = (r.headers.get("Refresh") or "").partition(";url=")
        return r.status, r.headers.get("Location") or (onward if wait == "0" and u.hostname in (AUTH, DEMO) else ""), body

    def keep(self, host, line):
        first, *rest = [x.strip() for x in line.split(";")]
        name, _, value = first.partition("=")
        attrs = {k.lower(): v for k, _, v in (x.partition("=") for x in rest)}
        domain = attrs.get("domain", "").lstrip(".").lower()
        if domain and not (host == domain or host.endswith("." + domain)):
            raise AssertionError(f"{host} set {name} for {domain}")
        if name.startswith("__Host-") and (domain or "secure" not in attrs or attrs.get("path") != "/"):
            raise AssertionError(f"a browser would refuse {name} from {host}")
        key = (name, domain or host, bool(domain))
        self.jar.pop(key, None)
        if value and attrs.get("max-age", "1").lstrip("-") != "0" and not attrs.get("max-age", "1").startswith("-"):
            self.jar[key] = value

    def open(self, url, cookies=None, site="none"):
        """GET, going on as a browser does: (status, last address, page, addresses)."""
        seen = []
        for _ in range(12):
            status, location, body = self.ask("GET", url, cookies=cookies, site=site)
            seen.append(url)
            if not location:
                return status, url, body, seen
            url = urllib.parse.urljoin(url, location)
        raise AssertionError(f"more than 12 redirects: {seen}")


def fields(page):
    return {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page)}


def download(url, waits=(5, 20, 60)):
    """The pinned file, asked for again while its host is busy. Its digest is checked."""
    for wait in (*waits, None):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except OSError as e:
            if wait is None or getattr(e, "code", 503) < 500:
                raise
            time.sleep(wait)


class Live(unittest.TestCase):
    requests = True

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.root, cls.project = cls.tmp / "server", f"demogateway-{os.getpid()}"
        catalogue = cls.tmp / "auth.caddy"
        _, url, digest = next(l.split() for l in SOURCES.read_text().splitlines() if l.startswith("apps/auth/auth.caddy"))
        text = download(url)
        import hashlib
        if hashlib.sha256(text).hexdigest() != digest:
            raise AssertionError("the gateway's catalogue is not the pinned one")
        catalogue.write_text("# scaffold-lint: public -- the sign-in pages\n" + text.decode())
        repo.assemble(cls.root, catalogue)
        cls.assembled()
        with (cls.root / "apps/auth/.env").open("a") as f:
            f.write(f"ADMIN_EMAILS=admin@example.invalid\nDEFAULT_REDIRECT=https://{STAFF}\nEMAIL_BACKEND=smtp\n"
                    "EMAIL_FROM=Sign-in <signin@example.invalid>\nSMTP_HOST=mailpit\nSMTP_PORT=1025\nTOTP_ENABLED=true\n"
                    f"TOTP_ISSUER=demo.test\nTOTP_SETUP_CODE={os.urandom(32).hex()}\nAUTH_SIGNING_KEY={os.urandom(32).hex()}\n")
        with (cls.root / "apps/auth-demo/.env").open("a") as f:
            f.write(f"DEFAULT_REDIRECT=https://{CLUB}\nAUTH_SIGNING_KEY={os.urandom(32).hex()}\n")
        # Requests, as its repository publishes it, checks each signed identity.
        image = next(l.split()[1] for l in (cls.root / "apps/auth-demo/docker-compose.yml").read_text().splitlines()
                     if l.strip().startswith("image:"))
        made = subprocess.run(["docker", "run", "--rm", image, "-gen-signing-key"], capture_output=True, text=True,
                              check=True).stdout
        key, public = [l for l in made.splitlines() if l.strip()][:2]
        demo_env = cls.root / "apps/auth-demo/.env"
        demo_env.write_text(re.sub(r"(?m)^AUTH_SIGNING_KEY=.*$", key if "=" in key else f"AUTH_SIGNING_KEY={key}",
                                   demo_env.read_text()))
        (cls.root / "apps/auth-demo/signing-keys.pub").write_text(public + "\n")
        if cls.requests:
            (cls.root / "apps/requests/.env").write_text(
                f"PUBLIC_URL=https://{REQUESTS}\nAUTH_URL=https://{DEMO}\nGATEWAY_ASSERTION=enforce\nEMAIL_BACKEND=off\n"
                "GATEWAY_SIGNING_KEYS_FILE=/etc/vps-auth/signing-keys.pub\nTIME_ZONE=Australia/Melbourne\n")
        r = repo.render(cls.root)
        if r.returncode:
            raise AssertionError(r.stderr)
        (cls.root / "mail").mkdir()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                        "-days", "2", "-subj", "/CN=mailpit", "-addext", "subjectAltName=DNS:mailpit",
                        "-keyout", cls.root / "mail/key.pem", "-out", cls.root / "mail/cert.pem"],
                       check=True, capture_output=True)
        (cls.root / "seed.json").write_text(json.dumps(
            {"people": [{"email": PERSON, "roles": [{"app": "staff", "role": "user"}]}]}))
        subprocess.run(["chmod", "-R", "go+rX", str(cls.tmp)], check=True)
        (cls.root / "test.yml").write_text(OVERRIDE)
        cls.addClassCleanup(cls.stop)
        cls.compose("pull", "--quiet", "--policy", "missing")
        cls.compose("up", "-d", "--wait", "--quiet-pull", "auth")
        cls.compose("stop", "auth")  # the seed needs the database to itself
        cls.compose("run", "--rm", "--no-deps", "-e", "SEED_ALLOW=lab", "-v", f"{cls.root}/seed.json:/seed.json:ro",
                    "auth", "-seed", "/seed.json")
        # The image of Requests runs on amd64 alone, as in CI. The check reads it anywhere.
        cls.requests = cls.requests and subprocess.run(["docker", "info", "--format", "{{.Architecture}}"], capture_output=True,
                                                       text=True).stdout.strip() in ("x86_64", "amd64")
        cls.compose("up", "-d", "--quiet-pull", *(["--scale", "requests=0"] if (cls.root / "apps/requests").exists() and not cls.requests else []))
        cls.port = int(cls.compose("port", "caddy", "443").rsplit(":", 1)[1])
        cls.wait()

    @classmethod
    def assembled(cls):
        """For test_demo_reset_live.py, before the routes are rendered."""

    @classmethod
    def compose(cls, *args):
        r = subprocess.run(["docker", "compose", "-p", cls.project, "-f", "docker-compose.yml", "-f", "test.yml", *args],
                           cwd=cls.root, capture_output=True, text=True, timeout=600)
        if r.returncode:
            logs = subprocess.run(["docker", "compose", "-p", cls.project, "-f", "docker-compose.yml", "-f", "test.yml",
                                   "logs", "--tail", "30"], cwd=cls.root, capture_output=True, text=True).stdout
            raise AssertionError(f"docker compose {args[0]}: {r.stderr[-3000:]}\n{logs[-6000:]}")
        return r.stdout.strip()

    @classmethod
    def stop(cls):
        subprocess.run(["docker", "compose", "-p", cls.project, "-f", "docker-compose.yml", "-f", "test.yml", "down",
                        "--volumes", "--timeout", "2"], cwd=cls.root, capture_output=True, timeout=300)

    @classmethod
    def wait(cls):
        b, last = Browser(cls.port), None
        for _ in range(90):
            try:
                last = [b.ask("GET", f"https://{h}", cookies={})[0]
                        for h in [f"{AUTH}/login", f"{DEMO}/login"] + [f"{REQUESTS}/healthz"] * cls.requests]
                if set(last) == {200}:
                    return
            except OSError as e:
                last = e
            time.sleep(1)
        raise AssertionError(f"the stack did not answer: {last}\n" + cls.compose("logs", "--tail", "40"))

    def demo_sign_in(self, b):
        """A visitor is let in as the member, and the app's link makes them the administrator."""
        status, at, page, _ = b.open(f"https://{CLUB}/")
        self.assertEqual((status, at), (200, f"https://{CLUB}/"), page[:300])
        switch = urllib.parse.urlencode({"as": "admin", "rd": f"https://{CLUB}/"})
        status, at, page, seen = b.open(f"https://{DEMO}/demo/switch?{switch}", site="same-site")
        # When the switch asks for a code, the same page shows it.
        if at.split("?")[0] == f"https://{DEMO}/demo/code":
            code = re.search(r'class="cm-code">(\d{6,10})<', page)[1]
            status, to, page = b.ask("POST", f"https://{DEMO}/verify-code", {**fields(page), "code": code})
            self.assertTrue(to, f"{status}: {page[:300]}")
            return b.open(urllib.parse.urljoin(at, to))
        return status, at, page, seen

    def standard_sign_in(self, b):
        status, at, page, _ = b.open(f"https://{STAFF}/")
        self.assertEqual((status, at.split("?")[0]), (200, f"https://{AUTH}/login"), page[:300])
        status, to, page = b.ask("POST", f"https://{AUTH}/request", {**fields(page), "email": PERSON})
        if status // 100 == 3:
            _, _, page, _ = b.open(urllib.parse.urljoin(f"https://{AUTH}/", to))
        for _ in range(60):
            mail = json.loads(self.compose("exec", "-T", "mailpit", "wget", "-qO-", "http://127.0.0.1:8025/api/v1/messages"))
            codes = [m.group(1) for x in mail["messages"] if (m := re.match(r"(\d{6,10}) is your sign-in code", x["Subject"]))]
            if codes:
                break
            time.sleep(0.5)
        status, to, body = b.ask("POST", f"https://{AUTH}/verify-code", {**fields(page), "code": codes[0]})
        self.assertTrue(to, f"{status}: {body[:300]}")
        return b.open(urllib.parse.urljoin(f"https://{AUTH}/", to))

    def test_the_two_stand_apart(self):
        b = Browser(self.port)  # one browser, signed in at both
        self.assertRegex(b.open(f"https://{CLUB}/")[2], r"(?m)^Remote-Roles: user\r?$")
        status, at, page, _ = self.demo_sign_in(b)
        self.assertEqual((status, at), (200, f"https://{CLUB}/"), page[:300])
        self.assertRegex(page, r"(?m)^Remote-Roles: .*admin")
        self.assertNotIn("backbar-session", page)
        if self.requests:
            status, at, page, _ = b.open(f"https://{REQUESTS}/admin")
            self.assertEqual((status, at), (200, f"https://{REQUESTS}/admin"), page[:300])
            self.assertEqual(b.ask("GET", f"https://{REQUESTS}/privacy", cookies={})[0], 200)
        demo_held = dict(b.jar)
        status, at, page, seen = b.open(f"https://{STAFF}/")
        self.assertEqual(at.split("?")[0], f"https://{AUTH}/login", "the demonstration's session opened the standard side")
        self.assertFalse([u for u in seen if urllib.parse.urlsplit(u).hostname in (DEMO, CLUB)])

        status, at, page, _ = self.standard_sign_in(b)
        self.assertEqual((status, at), (200, f"https://{STAFF}/"), page[:300])
        self.assertIn(f"Remote-Email: {PERSON}", page)
        self.assertNotIn("backbar-session", page)

        # Each session, planted by hand in the other side's own cookie.
        sessions = {host: b.cookies(host)[SESSION] for host in (AUTH, STAFF, DEMO, CLUB)}
        self.assertEqual(len(set(sessions.values())), 4)
        for host, end in ((STAFF, (200, f"https://{AUTH}/login")), (CLUB, (403, f"https://{DEMO}/demo/enter"))):
            mine = {AUTH, STAFF} if host == STAFF else {DEMO, CLUB}
            self.assertEqual(b.ask("GET", f"https://{host}/", cookies={SESSION: sessions[host]})[0], 200)
            for other in set(sessions) - mine:
                with self.subTest(host=host, session=other):
                    status, to, page = b.ask("GET", f"https://{host}/", cookies={SESSION: sessions[other]})
                    self.assertEqual((status, to.split("?")[0]), (302, f"https://{host}/_backbar/start"))
                    self.assertNotIn("Remote-", page)
                    # Nothing that is set is kept here, so the demonstration ends by asking for cookies.
                    status, at, page, _ = b.open(f"https://{host}/", cookies={SESSION: sessions[other]})
                    self.assertEqual((status, at.split("?")[0]), end, page[:300])

        # Signed out of both, the browser holds each side's sign-out mark too.
        everything = {**demo_held, **b.jar}
        for host in (STAFF, CLUB):
            status, _, body = b.ask("POST", f"https://{host}/_backbar/sign-out", {})
            self.assertEqual(status, 200, body[:300])
            self.assertNotIn(SESSION, b.cookies(host))
            everything |= b.jar
            if host == STAFF:
                # The standard side's sign-out leaves the other session alone.
                self.assertEqual(b.open(f"https://{CLUB}/")[:2], (200, f"https://{CLUB}/"))
        crossing = {}
        for (name, at, wide) in everything:
            theirs = (AUTH, STAFF) if at == "show.demo.test" or at.endswith(".show.demo.test") else (DEMO, CLUB)
            if any(host == at or (wide and host.endswith("." + at)) for host in theirs):
                crossing[name] = at
        self.assertTrue({(n, "show.demo.test", True) for n in MARKS} <= set(everything), sorted(k[:2] for k in everything))
        self.assertEqual(crossing, {n: "demo.test" for n in MARKS})
        self.assertIn((SESSION, STAFF, False), everything)
        self.assertIn((SESSION, CLUB, False), everything)

    def test_what_runs_says_its_side(self):
        """The deploy's own check, against these containers and volumes: the
        same release may follow, and one that takes the demonstration's names
        for the standard side may not, although no release declares any more."""
        def check(root):
            r = subprocess.run([sys.executable, "-I", repo.CHECK, "--root", ".", "--labels", "local", "--holds", "holds.tsv",
                                "--live", str(self.tmp / "gone")], cwd=root, capture_output=True, text=True,
                               env={**os.environ, "GITHUB_ACTIONS": "", "COMPOSE_PROJECT_NAME": self.project,
                                    "COMPOSE_FILE": "docker-compose.yml"})
            return r.returncode, r.stdout + r.stderr
        code, out = check(self.root)
        self.assertEqual(code, 0, out)
        # Somebody else's container, with a tab and a line break in its labels.
        image = json.loads(self.compose("config", "--format", "json"))["services"]["club"]["image"]
        other, network = f"{self.project}-by-hand", f"{self.project}_club_proxy"
        for networks, expected in ((["none"], 0), ([network], 2)):
            made = subprocess.run(["docker", "create", "--name", other, "--network", *networks,
                                   "--label", f"{repo.SIDE}=a\tb\nc", "--label", f"{repo.BUILD}=\t", image],
                                  capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            try:
                code, out = check(self.root)
            finally:
                subprocess.run(["docker", "rm", "-f", other], capture_output=True)
            self.assertEqual(code, expected, out)
            self.assertNotIn("Docker did not list", out)
            self.assertEqual(f"refused: {other}: A container of the standard side" in out, expected == 2, out)
        later = self.tmp / "later"
        shutil.copytree(self.root, later, symlinks=True)
        for f, old in (("ansible/inventory.yml", "      provision_demo_gateway: auth-demo\n"),
                       ("apps/club/club.caddy", "# scaffold-data-fictional")):
            text = (later / f).read_text()
            self.assertIn(old, text)
            (later / f).write_text(text.replace(old, "# no longer\n" if "caddy" not in f else "# no longer"))
        r = repo.render(later)
        self.assertEqual(r.returncode, 0, r.stderr)
        code, out = check(later)
        self.assertEqual(code, 2, out)
        for name in ("auth-demo: A container", "club: A container", f"{self.project}_club_data: A volume"):
            self.assertIn(f"refused: {name} of the demonstration side is still on the server", out)


if __name__ == "__main__":
    unittest.main()
