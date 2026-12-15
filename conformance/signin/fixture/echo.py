"""The fixture app behind every copy. It answers each request with what it
received, as JSON, and records the request, so that the suite can tell
whether a request reached the app. Port 8080 is the app, behind the proxy.
Port 8081 answers GET /hits with every request recorded so far, and is
published to the suite's own machine only.

/static/plant.html?c=<cookie> is a page whose own script sets a cookie, as
a page an app serves could (case 20)."""
import http.server
import json
import socketserver
import threading
import urllib.parse

HITS = []
LOCK = threading.Lock()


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
        headers = {}
        for k, v in self.headers.items():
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
Server(("0.0.0.0", 8080), App).serve_forever()
