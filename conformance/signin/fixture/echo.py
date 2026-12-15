"""The fixture app behind every copy. It answers each request with what it
received, as JSON, and records the request, so that the suite can tell
whether a request reached the app. Port 8080 is the app, behind the proxy.
Port 8081 answers GET /hits with every request recorded so far, and is
published to the suite's own machine only.

/static/plant.html?c=<cookie> is a page whose own script sets a cookie, as
a page an app serves could (case 20).

The app takes identity as an app built for Backbar must (A3): it accepts
Remote-User, Remote-Email, Remote-Roles and Remote-Reader only on a
connection from BACKBAR_PROXY_ADDRESS, and treats any other request as a
stranger's. It listens on every address, IPv6 included, so the proxy's IPv4
address arrives IPv4-mapped and is compared as its IPv4 address. Its answer
names the connection's source and whether the identity was accepted."""
import http.server
import ipaddress
import json
import os
import socket
import socketserver
import threading
import urllib.parse

HITS = []
LOCK = threading.Lock()
PROXY = ipaddress.ip_address(os.environ["BACKBAR_PROXY_ADDRESS"])
IDENTITY = ("remote-user", "remote-email", "remote-roles", "remote-reader")


def from_proxy(addr):
    ip = ipaddress.ip_address(addr.split("%")[0])
    return (getattr(ip, "ipv4_mapped", None) or ip) == PROXY


class App(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def any(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        host = (self.headers.get("Host") or "").split(":")[0]
        copy = host.split(".")[0]
        trusted = from_proxy(self.client_address[0])
        headers = {}
        for k, v in self.headers.items():
            if trusted or k.lower() not in IDENTITY:
                headers.setdefault(k, []).append(v)
        with LOCK:
            HITS.append({"copy": copy, "method": self.command, "target": self.path})
        path, _, query = self.path.partition("?")
        q = urllib.parse.parse_qs(query, keep_blank_values=True)
        ctype = "application/json"
        if path == "/static/plant.html":
            c = urllib.parse.quote(q.get("c", [""])[0])
            body = f'<html><head><script src="/static/plant.js?c={c}"></script></head><body>planted</body></html>'.encode()
            ctype = "text/html"
        elif path == "/static/plant.js":
            body = ("document.cookie = " + json.dumps(q.get("c", [""])[0]) + ";").encode()
            ctype = "application/javascript"
        elif path == "/static/blank.html":
            body = b"<html><body>blank</body></html>"
            ctype = "text/html"
        else:
            body = json.dumps({"app": copy, "method": self.command, "target": self.path,
                               "source": self.client_address[0], "identity_accepted": trusted,
                               "headers": headers}).encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Conformance-App", copy)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = do_OPTIONS = any


class Hits(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        with LOCK:
            body = json.dumps(HITS).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


threading.Thread(target=Server(("0.0.0.0", 8081), Hits).serve_forever, daemon=True).start()
class DualStack(Server):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


DualStack(("::", 8080), App).serve_forever()
