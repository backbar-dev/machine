#!/usr/bin/env python3
"""Live tests of what the proxy promises (spec A9, "What the proxy does").

    python3 scripts/tests/test_backbar_proxy_live.py

test_backbar_proxy.py reads the Caddy text the renderer writes. This file runs
it. The harness renders fixture copies with the real pipeline
(render-backbar-compose.py, then render-caddy-routes.sh), starts the pinned
Caddy image on run-caddy.sh as production does (non-root, read-only, no
capabilities, local CA), and puts two stand-ins behind it on a Docker network
(scripts/tests/live_proxy_stub.py): an app that records every request and
answers as it is told, and a sign-in service that answers /verify as A10.2
says. Each test then sends a real request over TLS and asserts the status,
the headers and what the app and the sign-in service recorded.

Each test is named for its promise in the survey (P12, P19 and so on) and
the A9 sentence it proves. Where Caddy's behaviour disagrees with the spec the
test is marked expectedFailure, with the finding written beside it: the
renderer and the spec are not changed here. When an expected failure starts to
pass, unittest reports an unexpected success and the mark must go.

Docker is required. Without it the tests are skipped, unless
BACKBAR_LIVE_REQUIRE=1 is set, as it is in CI, when they fail instead.
"""
from __future__ import annotations

import atexit
import http.client
import importlib.util
import itertools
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
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "spec" / "backbar-yaml" / "v1" / "examples" / "valid"
STUB = REPO / "scripts" / "tests" / "live_proxy_stub.py"
DOMAIN = "example.org"
# The same image caddy.base.yml runs, read from it so the two cannot drift.
CADDY = re.search(r"image: (caddy:\S+@sha256:[0-9a-f]{64})", (REPO / "docker" / "caddy.base.yml").read_text()).group(1)
PYTHON = os.environ.get("BACKBAR_LIVE_PYTHON_IMAGE",
                        "python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3")
DIGEST = "sha256:8d8cddd5de713a9add23847bea904512eb20261335c6507f14dcb20216ffd586"
# A2.5, the policy of a copy with no browser.
DEFAULT_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
                  "connect-src 'self'; object-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
HSTS = "max-age=31536000; includeSubDomains"
SECRET = "hook-secret-1"


def load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / "server" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PROXY = load("backbarproxy")

# The copies. Each is a folder under apps/ in the fixture server; the name is
# the folder, the host is <subdomain>.example.org, the stand-in app answers to
# every name on one Docker network.
COPIES = {
    # The A2.4 example: public, user, admin, max_body, download, websocket and
    # webhook routes, a browser grant and framing by frontdesk.
    "requests": ("example", "complete"),
    # A copy with no browser grant, and a platform route (A3).
    "plain": ("text", """backbar: 1
name: plain
title: Plain
site:
  port: 8080
  health: { command: [CMD, /app/healthcheck] }
data: { class: none }
routes:
  - { path: /platform/**, methods: [GET, POST, PUT, PATCH, DELETE], who: platform }
  - { path: /**, methods: [GET, POST], who: user }
"""),
    # The copy that frontdesk-framed requests is shown inside.
    "frontdesk": ("text", """backbar: 1
name: frontdesk
title: Front desk
site:
  port: 8080
  health: { command: [CMD, /app/healthcheck] }
data: { class: none }
routes:
  - { path: /**, methods: [GET], who: user }
"""),
    # No /** folder: an undeclared path meets the fallback (A3 health check, A9).
    "rosters": ("text", """backbar: 1
name: rosters
title: Rosters
site:
  health: { command: [CMD, /app/healthcheck] }
data: { class: none }
roles: [{ name: admin, label: Administrator }]
routes:
  - { path: /admin/**, methods: [GET, POST], who: admin }
  - { path: /admin/team, methods: [GET], who: user }
  - { path: /admin/team/**, methods: [GET], who: user }
"""),
    # A third-party product: one role for the whole site, one public part,
    # WebSocket allowed on the part that is not public (A4).
    "wiki": ("example", "third-party"),
}
SUB = {"requests": "requests-north"}


def host_of(copy):
    return f"{SUB.get(copy, copy)}.{DOMAIN}"


def build_server(root: Path):
    """A fixture server repository holding the copies, rendered and bundled
    by the real tools. Returns the webhook secret variables."""
    (root / "ansible").mkdir()
    (root / "ansible" / "inventory.yml").write_text("all:\n  vars:\n    provision_data_class: health\n")
    shutil.copytree(REPO / "docker/tests/fixtures/server-shapes/server1/apps/auth", root / "apps" / "auth")
    inc = ["include:", "  - apps/auth/docker-compose.yml"]
    env = {}
    for copy, (kind, what) in COPIES.items():
        d = root / "apps" / copy
        d.mkdir(parents=True)
        if kind == "example":
            shutil.copy(EXAMPLES / f"{what}.backbar.yaml", d / "backbar.yaml")
            shutil.copy(EXAMPLES / f"{what}.backbar-decisions.yaml", d / "backbar-decisions.yaml")
        else:
            (d / "backbar.yaml").write_text(what)
            (d / "backbar-decisions.yaml").write_text(
                f"backbar-decisions: 1\nimage: ghcr.io/backbar-dev/{copy}:main@{DIGEST}\n" )
        inc.append(f"  - apps/{copy}/docker-compose.yml")
    # requests declares frontdesk as the copy that may frame it; the file is
    # the example's own, whose subdomain is requests-north.
    (root / "docker-compose.yml").write_text("\n".join(inc) + "\n")
    for cmd in ([sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(root)],
                ["bash", str(REPO / "docker/render-caddy-routes.sh"), str(root)]):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{cmd[1]}: {r.stdout[-1500:]}{r.stderr[-1500:]}")
    env[PROXY.hook_variable("requests", "/hooks/mail")] = SECRET
    (root / "Caddyfile").write_text("{\n\tlocal_certs\n\tservers {\n\t\tstrict_sni_host on\n\t}\n}\n")
    return env


def docker(*args, check=True, **kw):
    kw.setdefault("timeout", 180)
    r = subprocess.run(["docker", *args], capture_output=True, text=True, **kw)
    if check and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])}: {r.stderr.strip()[-1500:]}")
    return r.stdout.strip()


def docker_ready():
    try:
        return shutil.which("docker") is not None and subprocess.run(["docker", "info"], capture_output=True, timeout=60).returncode == 0
    except subprocess.TimeoutExpired:
        return False


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def all(self, name):
        return [v for k, v in self.headers if k.lower() == name.lower()]

    def one(self, name):
        v = self.all(name)
        return v[0] if v else None

    def __repr__(self):
        return f"Reply({self.status}, {self.headers}, {self.body[:80]!r})"


def dechunk(b):
    out = b""
    while b:
        line, _, rest = b.partition(b"\r\n")
        try:
            n = int(line.split(b";")[0], 16)
        except ValueError:
            return out
        if n == 0:
            break
        out, b = out + rest[:n], rest[n + 2:]
    return out


def csp_of(value):
    return {p.split()[0]: p.split()[1:] for p in (x.strip() for x in value.split(";")) if p}


def header_values(record, name):
    return [v for k, v in record["headers"] if k.lower() == name.lower()]


STACK = {}


class LiveCase(unittest.TestCase):
    """Starts the stack once for all the tests in the module."""

    port = None
    tmp = None
    names = []

    @classmethod
    def setUpClass(cls):
        # One stack serves every class in the run.
        if STACK:
            for k, v in STACK.items():
                setattr(cls, k, v)
            return
        if not docker_ready():
            if os.environ.get("BACKBAR_LIVE_REQUIRE") == "1":
                raise RuntimeError("docker is required (BACKBAR_LIVE_REQUIRE=1)")
            raise unittest.SkipTest("docker is not running")
        atexit.register(LiveCase.cleanup_stack)
        try:
            cls._start()
        except BaseException:
            # Whatever was made before the fault goes, so a failed setup leaves
            # no container, network or folder behind.
            LiveCase.cleanup_stack()
            raise

    @classmethod
    def _start(cls):
        cls.tmp = tempfile.mkdtemp(prefix="backbar-live-")
        STACK["tmp"] = cls.tmp
        root = Path(cls.tmp)
        env = build_server(root)
        tag = "bblive-" + uuid.uuid4().hex[:8]
        cls.tag = STACK["tag"] = tag
        cls.names = STACK["names"] = [tag + "-caddy", tag + "-app", tag + "-gate"]
        docker("network", "create", tag)
        stub = ["python3", "/stub/live_proxy_stub.py"]
        common = ["--network", tag, "--read-only", "--tmpfs", "/tmp", "-v", f"{STUB}:/stub/live_proxy_stub.py:ro",
                  "-p", "127.0.0.1::9000"]
        aliases = []
        for c in COPIES:
            aliases += ["--network-alias", c]
        docker("run", "-d", "--name", cls.names[1], *common, *aliases, PYTHON, *stub, "echo", "8080", "3000")
        docker("run", "-d", "--name", cls.names[2], *common, "--network-alias", "auth", PYTHON, *stub, "gate", "8080")
        cls.app_ctl = int(docker("port", cls.names[1], "9000/tcp").split(":")[-1].splitlines()[0])
        cls.gate_ctl = int(docker("port", cls.names[2], "9000/tcp").split(":")[-1].splitlines()[0])
        STACK["env"] = env
        for k in ("tmp", "names", "tag", "app_ctl", "gate_ctl"):
            STACK[k] = getattr(cls, k)
        cls.port = STACK["port"] = cls.start_caddy(cls.names[0], root / "Caddyfile")

    @classmethod
    def start_caddy(cls, name, caddyfile):
        """The pinned Caddy, run as production runs it, on the fixture
        server's bundle and the given global options. Returns its port."""
        root = Path(STACK["tmp"])
        # Production's own settings, as caddy.base.yml gives them.
        envs = []
        for k, v in {"DOMAIN": DOMAIN, "VAR_5": DOMAIN, "ACME_EMAIL": "", **STACK["env"]}.items():
            envs += ["-e", f"{k}={v}"]
        uid = "uid=65531,gid=65531"
        if name not in STACK["names"]:
            STACK["names"].append(name)
        docker("run", "-d", "--name", name, "--network", STACK["tag"], "-p", "127.0.0.1::443",
               "--user", "65531:65531", "--cap-drop", "ALL", "--cap-add", "NET_BIND_SERVICE",
               "--security-opt", "no-new-privileges:true", "--read-only", "--init",
               "--tmpfs", "/tmp", "--tmpfs", f"/run/caddy-admin:mode=0700,{uid}",
               "--tmpfs", f"/data:{uid}", "--tmpfs", f"/config:{uid}", "--tmpfs", f"/var/log/caddy:{uid}",
               "-v", f"{caddyfile}:/etc/caddy/Caddyfile:ro",
               "-v", f"{root}/.generated/caddy/apps.caddy:/etc/caddy/apps.caddy:ro",
               "-v", f"{REPO}/docker/run-caddy.sh:/usr/local/bin/run-caddy.sh:ro",
               *envs, CADDY, "/bin/sh", "/usr/local/bin/run-caddy.sh")
        port = int(docker("port", name, "443/tcp").splitlines()[0].split(":")[-1])
        deadline = time.time() + 60
        while True:
            try:
                cls.send("GET", "/", host=host_of("requests"), port=port)
                return port
            except Exception as e:
                if time.time() > deadline:
                    raise RuntimeError(f"caddy did not answer: {e}\n" + docker("logs", name, check=False, stderr=None)[-3000:])
                time.sleep(0.5)

    @staticmethod
    def cleanup_stack():
        for n in STACK.get("names", []):
            subprocess.run(["docker", "rm", "-f", n], capture_output=True, timeout=60)
        if STACK.get("tag"):
            subprocess.run(["docker", "network", "rm", STACK["tag"]], capture_output=True, timeout=60)
        if STACK.get("tmp"):
            shutil.rmtree(STACK["tmp"], ignore_errors=True)
        STACK.clear()

    def setUp(self):
        self.ctl("app", "POST", "/reset")
        self.ctl("gate", "POST", "/reset")
        self.ctl("app", "POST", "/up")

    # -- the stand-ins

    def ctl(self, which, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.app_ctl if which == "app" else self.gate_ctl, timeout=10)
        c.request(method, path, json.dumps(body) if body is not None else None)
        data = c.getresponse().read()
        c.close()
        return json.loads(data)

    def app_log(self):
        return self.ctl("app", "GET", "/log")

    def gate_log(self):
        return [r for r in self.ctl("gate", "GET", "/log") if r["target"].startswith("/verify")]

    def app_says(self, headers=(), status=200, text="echo"):
        self.ctl("app", "POST", "/config", {"headers": [list(h) for h in headers], "status": status, "text": text})

    # -- the client

    @classmethod
    def send(cls, method, target, headers=(), body=b"", host=None, declared=None, host_header="", timeout=15, port=None):
        """One request over TLS, written byte for byte, so that a target, a
        repeated header or a declared length is exactly as given."""
        host = host or host_header
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        raw = socket.create_connection(("127.0.0.1", port or cls.port), timeout=timeout)
        s = ctx.wrap_socket(raw, server_hostname=host.split(":")[0])
        lines = [f"{method} {target} HTTP/1.1"]
        if host_header != "-":
            lines.append(f"Host: {host_header or host}")
        lines += [f"{k}: {v}" for k, v in headers]
        n = len(body) if declared is None else declared
        if body or declared is not None:
            lines.append(f"Content-Length: {n}")
        if not any(k.lower() == "connection" for k, _ in headers):
            lines.append("Connection: close")
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        try:
            if body:
                s.sendall(body)
        except OSError:
            pass
        buf = b""

        def more():
            nonlocal buf
            try:
                chunk = s.recv(65536)
            except (socket.timeout, ConnectionResetError, ssl.SSLError, OSError):
                return False
            buf += chunk
            return bool(chunk)

        while b"\r\n\r\n" not in buf and more():
            pass
        head, _, rest = buf.partition(b"\r\n\r\n")
        if not head:
            raise ConnectionError("no answer")
        first, *hs = head.decode("latin-1").split("\r\n")
        headers_out = [(h.split(":", 1)[0], h.split(":", 1)[1].strip()) for h in hs if ":" in h]
        status = int(first.split()[1])
        low = {k.lower(): v for k, v in headers_out}
        # Read the body as the answer frames it, so a kept-alive connection does not stall.
        if status == 101 or method == "HEAD" or status in (204, 304):
            pass
        elif "content-length" in low:
            while len(buf) - len(head) - 4 < int(low["content-length"]) and more():
                pass
        elif low.get("transfer-encoding", "").lower() == "chunked":
            while not buf.endswith(b"0\r\n\r\n") and more():
                pass
        else:
            while more():
                pass
        rest = buf.partition(b"\r\n\r\n")[2]
        s.close()
        r = Reply(status, headers_out, rest)
        if (r.one("Transfer-Encoding") or "").lower() == "chunked":
            r.body = dechunk(rest)
        return r

    def get(self, copy, target, method="GET", session=None, headers=(), **kw):
        h = list(headers)
        if session:
            h.append(("Cookie", f"__Host-backbar-session={session}"))
        return self.send(method, target, h, host=host_of(copy), **kw)

    def assertHardened(self, r, what=""):
        self.assertEqual(r.all("Strict-Transport-Security"), [HSTS], f"HSTS {what} {r}")
        self.assertEqual(r.all("X-Content-Type-Options"), ["nosniff"], f"nosniff {what} {r}")
        self.assertEqual(r.all("Clear-Site-Data"), [], f"Clear-Site-Data {what} {r}")


class Limits(LiveCase):
    def test_P12_the_renderer_writes_1m_as_1MB_and_a_route_may_ask_for_more(self):
        text = (Path(self.tmp) / "apps/requests/requests.caddy").read_text()
        self.assertIn("max_size 20MB", text)
        self.assertIn("max_size 1MB", text)

    def test_P12_a_declared_length_of_20_000_001_is_refused_and_20_000_000_is_not(self):
        r = self.get("requests", "/attachments/x", "POST", "user", declared=20_000_001)
        self.assertEqual(r.status, 413, r)
        self.assertEqual(self.app_log(), [])
        r = self.get("requests", "/attachments/x", "POST", "user", body=b"x" * 20_000_000)
        self.assertEqual(r.status, 200, r)
        self.assertEqual([x["body"] for x in self.app_log()], [20_000_000])

    def test_P89_a_declared_length_above_max_body_is_refused_with_413_before_the_gate(self):
        r = self.get("requests", "/requests/x", "POST", "user", declared=1_000_001)
        self.assertEqual(r.status, 413, r)
        self.assertEqual(self.gate_log(), [], "the sign-in service was asked")
        self.assertEqual(self.app_log(), [])
        # The same route admits 1,000,000 bytes, through the gate.
        r = self.get("requests", "/requests/x", "POST", "user", body=b"x" * 1_000_000)
        self.assertEqual(r.status, 200, r)
        self.assertEqual(len(self.gate_log()), 1)


class Policy(LiveCase):
    APP_HEADERS = [("Content-Security-Policy", "default-src *"), ("Content-Security-Policy-Report-Only", "default-src *"),
                   ("Report-To", '{"group":"x"}'), ("Reporting-Endpoints", 'x="https://evil.example/r"'),
                   ("NEL", '{"report_to":"x"}'), ("X-Frame-Options", "SAMEORIGIN")]

    def platform_policy(self, reply):
        policies = reply.all("Content-Security-Policy")
        self.assertIn("default-src *", policies)
        policies.remove("default-src *")
        self.assertEqual(len(policies), 1)
        return csp_of(policies[0])

    def test_P19_the_default_policy_still_applies_beside_a_looser_app_policy(self):
        self.app_says(self.APP_HEADERS)
        r = self.get("plain", "/x", session="user")
        self.assertEqual(r.status, 200, r)
        self.assertCountEqual(r.all("Content-Security-Policy"), [DEFAULT_POLICY, "default-src *"])
        for h in ("Content-Security-Policy-Report-Only", "Report-To", "Reporting-Endpoints", "NEL"):
            self.assertEqual(r.all(h), [], h)

    def test_stricter_app_policies_apply_beside_the_default_without_reports(self):
        # A9, A13.4. Multiple fields and comma-separated policies must both
        # survive, with no destination supplied by the app.
        csp = "Content-Security-Policy"
        sources = "'nonce-U2FtcGxl' 'sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU='"
        self.app_says([(csp, f"report-uri /report; img-src 'none'; RePoRt-To logs; script-src {sources}"),
                       (csp, "style-src 'self', REPORT-URI /events; report-to stats; frame-src 'none'")])
        r = self.get("plain", "/x", session="user")
        self.assertEqual(r.status, 200, r)
        policies = r.all(csp)
        self.assertIn(DEFAULT_POLICY, policies)
        policies.remove(DEFAULT_POLICY)
        self.assertNotIn("report", ",".join(policies).lower())
        self.assertCountEqual([csp_of(p) for p in ",".join(policies).split(",")],
                              [{"img-src": ["'none'"], "script-src": sources.split()},
                               {"style-src": ["'self'"]}, {"frame-src": ["'none'"]}])

    def test_the_default_is_present_without_an_app_policy(self):
        self.app_says([])
        r = self.get("plain", "/x", session="user")
        self.assertEqual(r.status, 200, r)
        self.assertEqual(r.all("Content-Security-Policy"), [DEFAULT_POLICY])

    def test_P22_the_proxy_deletes_the_apps_own_x_frame_options(self):
        self.app_says(self.APP_HEADERS)
        r = self.get("plain", "/x", session="user")
        # The server's own default (DENY) stands where the app sent none that survives.
        self.assertEqual(r.all("X-Frame-Options"), ["DENY"], r)

    def test_P22_a_framable_copy_sends_no_x_frame_options_and_frame_ancestors_decides(self):
        # A2.5: the copy that another copy may frame sends neither the app's
        # value nor the server's default DENY.
        self.app_says(self.APP_HEADERS)
        r = self.get("requests", "/requests/x", session="user")
        self.assertEqual(r.status, 200, r)
        self.assertEqual(r.all("X-Frame-Options"), [], r)
        self.assertEqual(self.platform_policy(r)["frame-ancestors"], ["'self'", f"https://frontdesk.{DOMAIN}"])

    def test_P21_each_browser_ask_adds_only_what_it_names(self):
        self.app_says(self.APP_HEADERS)
        r = self.get("requests", "/requests/x", session="user")
        self.assertEqual(r.status, 200, r)
        got, want = self.platform_policy(r), csp_of(DEFAULT_POLICY)
        self.assertEqual(sorted(got["script-src"]), sorted(want["script-src"] + ["https://cdn.jsdelivr.net", "'unsafe-inline'"]))
        self.assertEqual(got["frame-ancestors"], ["'self'", f"https://frontdesk.{DOMAIN}"])
        for k in set(want) - {"script-src", "frame-ancestors"}:
            self.assertEqual(got[k], want[k], k)
        self.assertEqual(set(got), set(want))

    def test_P20_a_third_party_product_keeps_its_own_policy_and_receives_none(self):
        self.app_says([("Content-Security-Policy", "default-src 'none'"), ("X-Frame-Options", "SAMEORIGIN")])
        r = self.get("wiki", "/status/x")
        self.assertEqual(r.status, 200, r)
        self.assertEqual(r.all("Content-Security-Policy"), ["default-src 'none'"])
        self.assertEqual(r.all("X-Frame-Options"), ["SAMEORIGIN"])
        r = self.get("wiki", "/x", session="staff")
        self.assertEqual(r.status, 200, r)
        self.assertEqual(r.all("Content-Security-Policy"), ["default-src 'none'"])
        # With no policy of its own, none is added.
        self.app_says([])
        r = self.get("wiki", "/status/x")
        self.assertEqual(r.all("Content-Security-Policy"), [])

    def test_P20_a_product_that_sends_no_frame_header_gets_deny_everywhere(self):
        # Round 22, T1 (A2.5, A9): public parts, sign-in parts and the proxy's own
        # error answers all carry DENY.
        self.app_says([])
        for copy, target, session, headers in (("wiki", "/status/x", None, ()), ("wiki", "/x", "staff", ())):
            r = self.get(copy, target, session=session, headers=headers)
            self.assertEqual(r.status, 200, r)
            self.assertEqual(r.all("X-Frame-Options"), ["DENY"], f"{copy}{target} {r}")
        # The product's own frame-ancestors stands beside the added DENY, and a browser follows it (CSP Level 3).
        self.app_says([("Content-Security-Policy", "frame-ancestors 'self'")])
        r = self.get("wiki", "/status/x")
        self.assertEqual(r.all("Content-Security-Policy"), ["frame-ancestors 'self'"])
        self.assertEqual(r.all("X-Frame-Options"), ["DENY"])
        self.ctl("app", "POST", "/down")
        try:
            r = self.get("wiki", "/status/x")
            self.assertEqual(r.status, 502, r)
            self.assertEqual(r.all("X-Frame-Options"), ["DENY"], r)
        finally:
            self.ctl("app", "POST", "/up")

    def test_P23_a_copy_that_may_frame_another_has_that_copys_address_in_its_frame_src(self):
        r = self.get("frontdesk", "/", session="user")
        self.assertEqual(r.status, 200, r)
        self.assertEqual(csp_of(r.one("Content-Security-Policy")).get("frame-src"),
                         ["'self'", f"https://requests-north.{DOMAIN}"])
        r = self.get("requests", "/requests/x", session="user")
        self.assertNotIn("frame-src", csp_of(r.one("Content-Security-Policy")))

    def test_P95_the_apps_cross_origin_answer_headers_are_removed(self):
        self.app_says([("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Credentials", "true"),
                       ("Access-Control-Expose-Headers", "X-Secret")])
        r = self.get("requests", "/")
        self.assertEqual(r.status, 200, r)
        for h in ("Access-Control-Allow-Origin", "Access-Control-Allow-Credentials", "Access-Control-Expose-Headers"):
            self.assertEqual(r.all(h), [], h)

    def test_P96_a_download_route_is_sent_as_an_attachment(self):
        r = self.get("requests", "/exports/x", session="admin")
        self.assertEqual(r.status, 200, r)
        self.assertEqual(r.all("Content-Disposition"), ["attachment"])
        r = self.get("requests", "/requests/x", session="admin")
        self.assertEqual(r.all("Content-Disposition"), [])

    def test_P86_every_answer_carries_hsts_and_nosniff_and_never_clear_site_data(self):
        self.app_says([("Clear-Site-Data", '"cache"'), ("Strict-Transport-Security", "max-age=1"),
                       ("X-Content-Type-Options", "sniff")])
        cases = {
            200: lambda: self.get("requests", "/"),
            400: lambda: self.get("requests", "/", host_header=host_of("requests") + ":8443"),
            403: lambda: self.get("requests", "/sw.js", headers=[("Service-Worker", "script")]),
            404: lambda: self.get("requests", "/hooks/Mail", "POST"),
            405: lambda: self.get("requests", "/", "POST"),
            413: lambda: self.get("requests", "/requests/x", "POST", "user", declared=1_000_001),
        }
        for status, call in cases.items():
            r = call()
            self.assertEqual(r.status, status, r)
            self.assertHardened(r, str(status))
        self.ctl("app", "POST", "/down")
        r = self.get("requests", "/")
        self.assertEqual(r.status, 502, r)
        self.assertHardened(r, "502")


class Refusals(LiveCase):
    def test_P24_a_worker_script_in_the_root_folder_is_refused_with_403(self):
        r = self.get("requests", "/sw.js", headers=[("Service-Worker", "script")])
        self.assertEqual(r.status, 403, r)
        self.assertEqual(self.app_log(), [])
        # In a deeper folder it reaches the app, and without the header it is an ordinary path.
        r = self.get("requests", "/requests/sw.js", session="user", headers=[("Service-Worker", "script")])
        self.assertEqual(r.status, 200, r)
        self.assertEqual(len(self.app_log()), 1)

    def test_P24_the_apps_service_worker_allowed_is_deleted_from_every_answer(self):
        self.app_says([("Service-Worker-Allowed", "/")])
        for call in (lambda: self.get("requests", "/"), lambda: self.get("requests", "/requests/sw.js", session="user"),
                     lambda: self.get("requests", "/exports/x", session="admin")):
            r = call()
            self.assertEqual(r.status, 200, r)
            self.assertEqual(r.all("Service-Worker-Allowed"), [])

    def test_P41_an_absolute_target_for_another_host_is_refused_with_421(self):
        r = self.send("GET", "http://other.example/", host=host_of("requests"))
        self.assertEqual(r.status, 421, r)
        self.assertEqual(self.app_log(), [])

    def test_P41_options_star_receives_200_with_no_body_and_get_star_receives_400(self):
        r = self.send("OPTIONS", "*", host=host_of("requests"))
        self.assertEqual(r.status, 200, r)
        self.assertEqual(r.body, b"")
        r = self.send("GET", "*", host=host_of("requests"))
        self.assertEqual(r.status, 400, r)
        self.assertEqual(self.app_log(), [])

    def test_P42_a_platform_route_is_refused_with_403_for_every_method_and_spelling(self):
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            for target in ("/platform/x", "/PLATFORM/x", "/platform/x/", "/platform/x.json", "/platform/a/b"):
                for session in (None, "admin"):
                    r = self.get("plain", target, method, session)
                    self.assertEqual(r.status, 403, (method, target, session, r))
        self.assertEqual(self.app_log(), [])

    def test_P46_an_undeclared_path_is_404_to_a_holder_of_user_and_sign_in_to_anyone_else(self):
        r = self.get("rosters", "/other", session="user")
        self.assertEqual(r.status, 404, r)
        r = self.get("rosters", "/other")
        self.assertEqual(r.status, 302, r)
        self.assertEqual(r.one("Location"), "/_backbar/start?rd=/other")
        self.assertEqual(self.app_log(), [])
        self.assertEqual(len(self.gate_log()), 2)

    def test_P50_a_webhook_with_the_right_secret_is_exempt_from_the_cross_site_refusal(self):
        # The exemption is from the first refusal of the handler (Origin and
        # Sec-Fetch-Site). The second (another site's non-navigation request)
        # still applies, so a delivery that carries fetch metadata of mode
        # cors is refused: a server sending a webhook sends none.
        cross = [("Origin", "https://evil.example"), ("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate")]
        r = self.get("requests", "/hooks/mail", "POST", headers=cross + [("X-Hook-Token", SECRET)], body=b"{}")
        self.assertEqual(r.status, 200, r)
        log = self.app_log()
        self.assertEqual(len(log), 1)
        self.assertEqual(header_values(log[0], "X-Hook-Token"), [], "the check header reaches the app")
        r = self.get("requests", "/hooks/mail", "POST", headers=[("Origin", "https://evil.example")] + [("X-Hook-Token", "wrong")], body=b"{}")
        self.assertEqual(r.status, 403, r)
        r = self.get("requests", "/hooks/mail", "POST", headers=[("Origin", "https://evil.example")], body=b"{}")
        self.assertEqual(r.status, 403, r)
        self.assertEqual(len(self.app_log()), 1)

    def test_P50_every_other_spelling_of_a_webhooks_address_is_refused_with_404(self):
        cross = [("Origin", "https://evil.example"), ("Sec-Fetch-Site", "cross-site"), ("X-Hook-Token", SECRET)]
        for target in ("/hooks/mail.json", "/HOOKS/mail", "/hooks/Mail"):
            r = self.get("requests", target, "POST", headers=cross, body=b"{}")
            self.assertEqual(r.status, 404, (target, r))
        self.assertEqual(self.app_log(), [])

    def test_P50_a_webhook_address_with_one_final_slash_is_its_own_spelling(self):
        # A3 gives an address "one final slash" and lists only another ASCII
        # case and a format suffix as the spellings refused with 404, so the
        # slash form reaches the route, and still needs the secret.
        r = self.get("requests", "/hooks/mail/", "POST", headers=[("X-Hook-Token", SECRET)], body=b"{}")
        self.assertEqual(r.status, 200, r)
        r = self.get("requests", "/hooks/mail/", "POST", body=b"{}")
        self.assertEqual(r.status, 403, r)

    def test_P50_a_method_the_webhook_does_not_declare_is_refused_with_405(self):
        r = self.get("requests", "/hooks/mail", "PUT", headers=[("X-Hook-Token", SECRET)], body=b"{}")
        self.assertEqual(r.status, 405, r)
        self.assertEqual(self.app_log(), [])

    def test_P52_a_host_with_a_port_other_than_443_is_refused_with_400_and_hsts(self):
        r = self.get("requests", "/", host_header=host_of("requests") + ":8443")
        self.assertEqual(r.status, 400, r)
        self.assertHardened(r)
        self.assertEqual(self.app_log(), [])
        for hh in (host_of("requests") + ":443", host_of("requests")):
            r = self.get("requests", "/", host_header=hh)
            self.assertEqual(r.status, 200, (hh, r))
        self.assertEqual([header_values(x, "Host") for x in self.app_log()][0][0].split(":")[0], host_of("requests"))

    def test_P53_a_product_websocket_is_refused_on_a_public_part_and_reaches_the_signed_in_part(self):
        up = [("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Origin", f"https://{host_of('wiki')}")]
        r = self.get("wiki", "/status/ws", headers=up)
        self.assertEqual(r.status, 403, r)
        self.assertEqual(self.app_log(), [])
        r = self.get("wiki", "/ws", session="staff", headers=up)
        self.assertEqual(r.status, 101, r)
        self.assertEqual(len(self.app_log()), 1)

    def test_P54_a_product_path_with_a_forbidden_escape_or_a_dot_segment_is_refused_with_400(self):
        for target in ("/%41dmin", "/%5Fbackbar/x", "/a/%2e%2e/b", "/%C4%B0", "/a/../b", "/a/./b"):
            r = self.get("wiki", target, session="staff")
            self.assertEqual(r.status, 400, (target, r))
        self.assertEqual(self.app_log(), [])

    def test_P54_a_product_file_name_with_a_permitted_escape_reaches_the_product(self):
        r = self.get("wiki", "/files/report%20(1).pdf", session="staff")
        self.assertEqual(r.status, 200, r)
        self.assertEqual([x["target"] for x in self.app_log()], ["/files/report%20(1).pdf"])


class Connections(LiveCase):
    UP = [("Upgrade", "websocket"), ("Origin", f"https://{host_of('requests')}")]

    def test_P84_a_client_cannot_name_the_gates_headers_as_hop_by_hop(self):
        r = self.get("requests", "/requests/x", session="user",
                     headers=[("Connection", "Remote-User, Remote-Email, keep-alive"), ("Remote-User", "evil"),
                              ("Remote-Email", "evil@example.org")])
        self.assertEqual(r.status, 200, r)
        rec = self.app_log()[0]
        self.assertEqual(header_values(rec, "Remote-User"), ["u_user"])
        self.assertEqual(header_values(rec, "Remote-Email"), ["user@example.org"])
        self.assertEqual(header_values(rec, "Connection"), [])

    def test_P84_on_an_upgrade_the_connection_header_is_reduced_to_upgrade(self):
        r = self.get("requests", "/live", session="user",
                     headers=self.UP + [("Connection", "keep-alive, Remote-Email, Upgrade"), ("Remote-Email", "evil@example.org")])
        self.assertEqual(r.status, 101, r)
        rec = self.app_log()[0]
        self.assertEqual(header_values(rec, "Connection"), ["Upgrade"])
        self.assertEqual(header_values(rec, "Remote-Email"), ["user@example.org"])

    def test_P85_an_upgrade_from_the_apps_own_origin_to_a_websocket_route_is_admitted(self):
        r = self.get("requests", "/live", session="user", headers=self.UP + [("Connection", "Upgrade")])
        self.assertEqual(r.status, 101, r)
        self.assertEqual(len(self.app_log()), 1)

    def test_P85_two_upgrade_lines_are_refused_with_403(self):
        r = self.get("requests", "/live", session="user",
                     headers=[("Upgrade", "websocket"), ("Upgrade", "h2c"), ("Connection", "Upgrade"), self.UP[1]])
        self.assertEqual(r.status, 403, r)
        self.assertEqual(self.app_log(), [])

    def test_P85_a_joined_upgrade_value_that_is_not_exactly_websocket_is_refused_with_403(self):
        for value in ("websocket, h2c", "h2c", "websocket2"):
            r = self.get("requests", "/live", session="user",
                         headers=[("Upgrade", value), ("Connection", "Upgrade"), self.UP[1]])
            self.assertEqual(r.status, 403, (value, r))
        self.assertEqual(self.app_log(), [])

    def test_P85_an_upgrade_from_a_foreign_origin_is_refused_with_403(self):
        for origin in ("https://evil.example", f"https://{host_of('requests')}.evil.example", f"http://{host_of('requests')}"):
            r = self.get("requests", "/live", session="user",
                         headers=[("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Origin", origin)])
            self.assertEqual(r.status, 403, (origin, r))
        r = self.get("requests", "/live", session="user", headers=[("Upgrade", "websocket"), ("Connection", "Upgrade")])
        self.assertEqual(r.status, 403, "no Origin")
        self.assertEqual(self.app_log(), [])

    def test_P90_an_upgrade_on_a_route_that_does_not_declare_websocket_is_refused_with_403(self):
        r = self.get("requests", "/requests/x", session="user", headers=self.UP + [("Connection", "Upgrade")])
        self.assertEqual(r.status, 403, r)
        self.assertEqual(self.app_log(), [])


class CrossSite(LiveCase):
    def test_P87_an_unsafe_method_from_another_origin_is_refused_with_403(self):
        r = self.get("requests", "/requests/x", "POST", "user", headers=[("Origin", "https://evil.example")])
        self.assertEqual(r.status, 403, r)
        r = self.get("requests", "/requests/x", "POST", "user", headers=[("Origin", f"https://{host_of('requests')}.evil.example")])
        self.assertEqual(r.status, 403, r)
        self.assertEqual(self.app_log(), [])

    def test_P87_an_unsafe_method_with_sec_fetch_site_cross_site_or_same_site_is_refused_with_403(self):
        for site in ("cross-site", "same-site"):
            r = self.get("requests", "/requests/x", "POST", "user", headers=[("Sec-Fetch-Site", site)])
            self.assertEqual(r.status, 403, (site, r))
        self.assertEqual(self.app_log(), [])

    def test_P87_an_unsafe_method_from_the_same_origin_reaches_the_gate_and_the_app(self):
        h = [("Origin", f"https://{host_of('requests')}"), ("Sec-Fetch-Site", "same-origin")]
        r = self.get("requests", "/requests/x", "POST", "user", headers=h)
        self.assertEqual(r.status, 200, r)
        r = self.get("requests", "/requests/x", "POST", None, headers=h)
        self.assertEqual(r.status, 302, r)
        self.assertEqual(len(self.gate_log()), 2)
        r = self.get("requests", "/requests/x", "POST", "user", headers=[("Sec-Fetch-Site", "none")])
        self.assertEqual(r.status, 200, r)

    def test_P88_another_sites_non_navigation_request_is_refused_with_403(self):
        r = self.get("requests", "/requests/x", session="user", headers=[("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "cors")])
        self.assertEqual(r.status, 403, r)
        r = self.get("requests", "/requests/x", session="user", headers=[("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate")])
        self.assertEqual(r.status, 200, "a cross-site navigation is admitted")
        self.assertEqual(len(self.app_log()), 1)

    def test_P88_another_sites_frame_object_embed_or_fenced_frame_is_refused_with_403(self):
        for dest in ("iframe", "frame", "object", "embed", "fencedframe"):
            r = self.get("requests", "/requests/x", session="user",
                         headers=[("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", dest)])
            self.assertEqual(r.status, 403, (dest, r))
        self.assertEqual(self.app_log(), [])

    def test_P88_a_same_site_object_embed_or_fenced_frame_is_refused_with_403_even_on_a_framable_copy(self):
        for copy in ("requests", "plain"):
            for dest in ("object", "embed", "fencedframe"):
                r = self.get(copy, "/requests/x" if copy == "requests" else "/x", session="user",
                             headers=[("Sec-Fetch-Site", "same-site"), ("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", dest)])
                self.assertEqual(r.status, 403, (copy, dest, r))
        self.assertEqual(self.app_log(), [])

    def test_P88_a_same_site_frame_is_refused_unless_the_copy_is_framable(self):
        h = [("Sec-Fetch-Site", "same-site"), ("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "iframe")]
        r = self.get("plain", "/x", session="user", headers=h)
        self.assertEqual(r.status, 403, r)
        r = self.get("requests", "/requests/x", session="user", headers=h)
        self.assertEqual(r.status, 200, r)

    def test_P88_a_same_site_frame_of_a_products_sign_in_part_is_refused_with_403(self):
        # A third-party product cannot ask framable (owner, 17 December 2026), so a
        # same-site frame load of its sign-in part is always refused (A2.5, A9).
        h = [("Sec-Fetch-Site", "same-site"), ("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "iframe")]
        r = self.get("wiki", "/x", session="staff", headers=h)
        self.assertEqual(r.status, 403, r)
        self.assertEqual(self.get("wiki", "/x", session="staff").status, 200)

    def test_P88_a_public_route_admits_all_of_them(self):
        for site, dest, mode in (("cross-site", "iframe", "navigate"), ("cross-site", "object", "no-cors"),
                                 ("same-site", "embed", "no-cors"), ("cross-site", "empty", "cors")):
            r = self.get("requests", "/calendar/feeds/x", headers=[("Sec-Fetch-Site", site), ("Sec-Fetch-Dest", dest), ("Sec-Fetch-Mode", mode)])
            self.assertEqual(r.status, 200, (site, dest, r))


class Gate(LiveCase):
    def test_P91_a_2xx_whose_remote_reader_the_route_does_not_list_is_refused_and_its_body_never_reaches_the_browser(self):
        for wrong in ("card", "network", "robot"):
            self.ctl("gate", "POST", "/config", {"wrong_reader": wrong})
            r = self.get("requests", "/requests/x", session="user")
            self.assertEqual(r.status, 403, (wrong, r))
            self.assertNotIn(b"GATE-SECRET-BODY", r.body)
        self.assertEqual(self.app_log(), [])

    def test_P91_a_reader_the_route_lists_is_admitted_where_another_is_not(self):
        # /board lists person and network; /requests lists person only.
        self.ctl("gate", "POST", "/config", {"wrong_reader": "network"})
        r = self.get("requests", "/board", session="user")
        self.assertEqual(r.status, 200, r)
        self.assertNotIn(b"GATE-SECRET-BODY", r.body)
        self.assertEqual(len(self.app_log()), 1)
        self.ctl("gate", "POST", "/config", {"wrong_reader": "card"})
        r = self.get("requests", "/board", session="user")
        self.assertEqual(r.status, 403, r)
        self.assertEqual(len(self.app_log()), 1)

    def test_A9_the_proxy_names_the_copy_the_role_and_the_readers_on_every_question(self):
        self.get("requests", "/exports/x", session="admin")
        self.get("requests", "/board", session="user")
        asks = self.gate_log()
        self.assertEqual([[v for k, v in a["headers"] if k.lower() == "x-auth-role"] for a in asks], [["admin"], ["user"]])
        self.assertEqual([[v for k, v in a["headers"] if k.lower() == "x-auth-readers"] for a in asks],
                         [["person"], ["person,network"]])
        self.assertEqual([[v for k, v in a["headers"] if k.lower() == "x-auth-app"] for a in asks], [["requests"]] * 2)

    def test_A9_a_person_without_the_role_is_refused_and_the_app_never_sees_the_request(self):
        r = self.get("requests", "/exports/x", session="user")
        self.assertEqual(r.status, 403, r)
        r = self.get("requests", "/approvals/x", session="user")
        self.assertEqual(r.status, 403, r)
        self.assertEqual(self.app_log(), [])
        r = self.get("requests", "/exports/x", session="admin")
        self.assertEqual(r.status, 200, r)


FORGED = "forged@evil.example"
# Every header the gateway or a guard sets for an app, and the reader and
# rule headers beside them (A9, A10.2).
IDENTITY = ["Remote-User", "Remote-Email", "Remote-Roles", "Remote-Reader", "Remote-Groups", "Remote-Name",
            "Remote-Team", "Remote-Assertion", "Remote-Assertion-ML-DSA-87", "X-Auth-Readers",
            "X-Auth-App", "X-Auth-Role", "X-Auth-Require", "X-Reader"]


def look_alikes(name):
    """The spellings a CGI, WSGI or PHP server reads as the same variable:
    each mix of -, _ and ., in any case."""
    under, dot = name.replace("-", "_"), name.replace("-", ".")
    first = name.replace("-", "_", 1)
    return sorted({name.upper(), name.lower(), under, under.lower(), under.upper(), dot, dot.lower(),
                   first, first.replace("-", ".")} - {name})


def normal(name):
    return re.sub(r"[-_.]", "-", name.lower())


class IdentityLookalikes(LiveCase):
    """A9: every header whose name holds _ or . is stripped, so that no
    spelling of an identity header from a client reaches a copy or the gate."""

    SENT = [(n, FORGED) for name in IDENTITY for n in look_alikes(name)]

    @classmethod
    def setUpClass(cls):
        # Caddy 2.11 drops a header named with _ or . itself, unless a server
        # lists it as expected. The second Caddy lists every look-alike sent
        # here, and a probe, so the tests also prove the renderer's own strip,
        # which A9 requires whatever the server's options.
        super().setUpClass()
        if "lax_port" not in STACK:
            names = [n for n, _ in cls.SENT] + ["Remote_Probe", "Remote.Probe"]
            under = " ".join(sorted({n for n in names if "_" in n}))
            dot = " ".join(sorted({n for n in names if "." in n}))
            lax = Path(STACK["tmp"]) / "Caddyfile.lax"
            lax.write_text("{\n\tlocal_certs\n\tservers {\n\t\tstrict_sni_host on\n"
                           f"\t\texpected_underscore_headers {under}\n"
                           f"\t\texpected_dot_headers {dot}\n\t}}\n}}\n")
            STACK["lax_port"] = cls.start_caddy(STACK["tag"] + "-caddy-lax", lax)
        cls.ports = {"production": STACK["port"], "lax": STACK["lax_port"]}

    def assertNoneForged(self, records, what):
        for rec in records:
            for k, v in rec["headers"]:
                self.assertNotIn(FORGED, v, f"{what}: {k} reached {rec['target']}")
                self.assertFalse("_" in k or "." in k, f"{what}: {k} reached {rec['target']}")

    def test_A9_the_sent_spellings_cover_underscore_dot_and_case(self):
        names = [n for n, _ in self.SENT]
        for n in ("Remote_User", "Remote.Email", "remote_roles", "remote.reader", "X_Auth_Readers",
                  "Remote_Assertion-ML-DSA-87", "remote.assertion.ml.dsa.87", "REMOTE-USER"):
            self.assertIn(n, names)
        self.assertEqual({normal(n) for n in names}, {normal(n) for n in IDENTITY})

    def test_A9_no_look_alike_reaches_a_public_route_or_a_webhook(self):
        for (which, port), (copy, method, target, extra) in itertools.product(self.ports.items(), (
                ("requests", "GET", "/", []),
                ("requests", "GET", "/calendar/feeds/x", []),
                ("requests", "POST", "/hooks/mail", [("X-Hook-Token", SECRET)]),
                ("wiki", "GET", "/status/x", []))):
            what = f"{which} Caddy, {copy} {target}"
            self.ctl("app", "POST", "/reset")
            r = self.get(copy, target, method, headers=self.SENT + extra, body=b"{}" if method == "POST" else b"",
                         port=port)
            self.assertEqual(r.status, 200, (what, r))
            log = self.app_log()
            self.assertEqual(len(log), 1, what)
            self.assertNoneForged(log, what)

    def test_A9_no_look_alike_reaches_a_gated_route_and_the_gateways_values_arrive_alone(self):
        for (which, port), (copy, target, session, user) in itertools.product(self.ports.items(), (
                ("requests", "/requests/x", "user", "u_user"), ("wiki", "/x", "staff", "u_staff"))):
            what = f"{which} Caddy, {copy} {target}"
            self.ctl("app", "POST", "/reset")
            self.ctl("gate", "POST", "/reset")
            r = self.get(copy, target, session=session, headers=self.SENT, port=port)
            self.assertEqual(r.status, 200, (what, r))
            log = self.app_log()
            self.assertEqual(len(log), 1, what)
            self.assertNoneForged(log, what)
            self.assertNoneForged(self.gate_log(), what + " at the gate")
            self.assertEqual([v for k, v in log[0]["headers"] if normal(k) == "remote-user"], [user], what)

    def test_A9_the_lax_caddy_passes_look_alikes_to_a_site_that_does_not_strip_them(self):
        # The second Caddy is worth having only if it lets such a header
        # through: the fixture's sign-in site, which is not a copy, shows it.
        r = self.send("GET", "/probe", headers=[("Remote_Probe", "kept"), ("Remote.Probe", "kept")],
                      host=f"auth.{DOMAIN}", port=self.ports["lax"])
        self.assertEqual(r.status, 200, r)
        rec = [x for x in self.ctl("gate", "GET", "/log") if x["target"] == "/probe"]
        self.assertEqual(len(rec), 1, rec)
        self.assertEqual(header_values(rec[0], "Remote_Probe"), ["kept"])
        self.assertEqual(header_values(rec[0], "Remote.Probe"), ["kept"])


class Cookies(LiveCase):
    def test_P92_the_apps_set_cookie_is_renamed_to_its_own_prefix_and_kept_to_its_address(self):
        self.app_says([("Set-Cookie", "sid=1; Domain=example.org; Path=/x; Secure; Priority=High"),
                       ("Set-Cookie", "bad name=1"), ("Set-Cookie", "=x")])
        r = self.get("requests", "/requests/x", session="user")
        self.assertEqual(r.status, 200, r)
        # A header that is not token=value is blanked (A9), not removed, so the
        # two empty lines are the blanked ones and a browser stores nothing for them.
        self.assertEqual([c for c in r.all("Set-Cookie") if c], ["__Host-app-sid=1; Path=/; Secure; Priority=Low"])
        self.assertEqual(r.all("Set-Cookie").count(""), 2)

    def test_P92_white_space_around_equals_and_semicolons_is_collapsed(self):
        self.app_says([("Set-Cookie", "a = 1 ; Domain = example.org ; HttpOnly")])
        r = self.get("requests", "/requests/x", session="user")
        c = [x for x in r.all("Set-Cookie") if x]
        self.assertEqual(len(c), 1, r)
        self.assertTrue(c[0].startswith("__Host-app-a=1"), c)
        self.assertTrue(c[0].endswith("Path=/; Secure; Priority=Low"), c)
        self.assertNotIn("Domain", c[0])

    def test_P93_the_app_is_passed_only_the_cookies_named_for_it_under_the_names_it_chose(self):
        r = self.get("requests", "/requests/x",
                     headers=[("Cookie", "__Host-app-sid=1; __Host-backbar-session=user; other=2; __Host-app-=3; __Host-app-x y=4")])
        self.assertEqual(r.status, 200, r)
        self.assertEqual(header_values(self.app_log()[0], "Cookie"), ["sid=1"])
        self.assertEqual(self.gate_log()[0]["headers"] and
                         [v for k, v in self.gate_log()[0]["headers"] if k.lower() == "cookie"],
                         ["__Host-app-sid=1; __Host-backbar-session=user; other=2; __Host-app-=3; __Host-app-x y=4"])

    def test_P94_an_upgrade_answer_carries_no_set_cookie(self):
        self.app_says([("Set-Cookie", "sid=1")])
        r = self.get("requests", "/live", session="user",
                     headers=[("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Origin", f"https://{host_of('requests')}")])
        self.assertEqual(r.status, 101, r)
        self.assertEqual(r.all("Set-Cookie"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
