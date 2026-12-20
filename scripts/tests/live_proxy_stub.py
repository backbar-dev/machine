#!/usr/bin/env python3
"""The two stand-ins that scripts/tests/test_backbar_proxy_live.py puts behind
a running Caddy. They run inside a python container, standard library only.

    live_proxy_stub.py echo PORT [PORT ...]    an app that records every request
    live_proxy_stub.py gate PORT [PORT ...]    a sign-in service that answers /verify (A10.2)

Both also listen on 9000 for the harness, which the proxy never reaches:

    GET  /log      the requests recorded since the last reset, as JSON
    POST /reset    clear the log and the configuration
    POST /config   set the configuration (JSON)
    POST /down     stop answering on the main ports, so the proxy sees a dead app
    POST /up       answer again

The echo app's configuration is {"status": 200, "headers": [[name, value], ...],
"body": "text"}: the answer it gives to the next requests. A request that asks to
upgrade is answered 101 with the configured headers. The gate takes a session
from the cookie __Host-backbar-session, whose value names the reader: "user",
"admin", "staff", "network" and "card" are people or readers holding that role.
The gate refuses a /verify that lacks X-Auth-App, X-Auth-Role or X-Auth-Readers
with 500. With {"wrong_reader": "card"} it answers every /verify 2xx with that
Remote-Reader and a body that must never reach the browser.
"""
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

MODE = sys.argv[1]
PORTS = [int(p) for p in sys.argv[2:]]
LOG = []
CONFIG = {}
LOCK = threading.Lock()
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
SESSION = "__Host-backbar-session"
ROLES = {"user": ["user"], "admin": ["admin", "user"], "staff": ["staff", "user"]}


class Quiet(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


class Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        got = 0
        while got < n:
            chunk = self.rfile.read(min(65536, n - got))
            if not chunk:
                break
            got += len(chunk)
        return got

    def record(self, n):
        with LOCK:
            LOG.append({"method": self.command, "target": self.path,
                        "headers": [[k, v] for k, v in self.headers.items()], "body": n})

    def reply(self, status, headers=(), text=""):
        data = text.encode()
        self.send_response(status)
        for k, v in headers:
            # A header the test asks for is sent as given, but never a line break,
            # which would let a value start a header of its own.
            if any(c in str(k) + str(v) for c in "\r\n"):
                raise ValueError("a response header may not contain a line break")
            self.send_header(k, v)
        self.send_header("Content-Length", "0" if self.command == "HEAD" else str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        self.close_connection = True


class Echo(Base):
    def handle_any(self):
        n = self.body()
        self.record(n)
        with LOCK:
            cfg = dict(CONFIG)
        headers = [tuple(h) for h in cfg.get("headers", [])]
        if self.headers.get("Upgrade"):
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.flush()
            time.sleep(0.3)
            self.close_connection = True
            return
        self.reply(cfg.get("status", 200), headers, cfg.get("text", "echo"))


class Gate(Base):
    def handle_any(self):
        n = self.body()
        self.record(n)
        if not self.path.startswith("/verify"):
            self.reply(200, [("X-Stub", "gate")], "gateway " + self.path)
            return
        # A10.2: the proxy always sends the role and the readers. A request
        # without them is a fault in the proxy, so the stand-in never fills
        # them in on its behalf.
        for need in ("X-Auth-App", "X-Auth-Role", "X-Auth-Readers"):
            if not self.headers.get(need):
                self.reply(500, [], f"the proxy sent no {need}")
                return
        with LOCK:
            wrong = CONFIG.get("wrong_reader")
        if wrong:
            # A 2xx whose Remote-Reader is not one the route lists, with a body
            # that must never reach the browser (A9).
            self.reply(200, [("Remote-User", "u_x"), ("Remote-Email", "x@example.org"),
                             ("Remote-Roles", "admin,user"), ("Remote-Reader", wrong)], "GATE-SECRET-BODY")
            return
        cookies = [c.strip() for c in self.headers.get("Cookie", "").split(";")]
        mine = [c.split("=", 1)[1] for c in cookies if c.startswith(SESSION + "=")]
        who = mine[0] if len(mine) == 1 else None
        role = self.headers["X-Auth-Role"]
        readers = self.headers["X-Auth-Readers"].split(",")
        if who is None:
            uri = quote(self.headers.get("X-Forwarded-Uri", "/"), safe="/")
            self.reply(302, [("Location", "/_backbar/start?rd=" + uri)], "sign in")
            return
        kind = {"network": "network", "card": "card"}.get(who, "person")
        held = ROLES.get(who, [])
        if kind not in readers or (kind == "person" and role != "user" and role not in held):
            self.reply(403, [], "denied")
            return
        h = [("Remote-User", "" if kind == "network" else f"u_{who}"),
             ("Remote-Email", f"{who}@example.org"), ("Remote-Roles", ",".join(held)),
             ("Remote-Reader", kind)]
        with LOCK:
            cfg = dict(CONFIG)
        if cfg.get("renew"):
            h.append(("Set-Cookie", f"{SESSION}={who}; Secure; HttpOnly; Path=/; SameSite=Lax; Priority=High; Max-Age=3600"))
        self.reply(cfg.get("status", 200), h, "")


class Control(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def answer(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        with LOCK:
            self.answer(LOG)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        if self.path == "/reset":
            with LOCK:
                LOG.clear()
                CONFIG.clear()
        elif self.path == "/config":
            with LOCK:
                CONFIG.update(json.loads(raw))
        elif self.path == "/down":
            stop_main()
        elif self.path == "/up":
            start_main()
        self.answer({"ok": True})


handler = Echo if MODE == "echo" else Gate
for m in METHODS:
    setattr(handler, "do_" + m, handler.handle_any)
SERVERS = []


def start_main():
    if SERVERS:
        return
    for p in PORTS:
        s = Quiet(("0.0.0.0", p), handler)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        SERVERS.append(s)


def stop_main():
    while SERVERS:
        s = SERVERS.pop()
        s.shutdown()
        s.server_close()


start_main()
Quiet(("0.0.0.0", 9000), Control).serve_forever()
