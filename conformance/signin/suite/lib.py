"""What every case shares: the addresses, a raw HTTPS client that sends a
request exactly as written, the fixture app's record of what reached it, the
probe that asks the service directly, and the browsers."""
import json
import os
import socket
import ssl
import subprocess
import urllib.parse
import urllib.request

DOMAIN = os.environ["CONF_DOMAIN"]
PORT = int(os.environ["CONF_PORT"])
HITS_PORT = int(os.environ["CONF_HITS_PORT"])
CLIENT = os.environ["CONF_CLIENT_ADDR"]
COMPOSE = os.environ["COMPOSE"].split()
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

SIGNIN = f"auth.{DOMAIN}"
SESSION = "__Host-backbar-session"
STATE = "__Host-backbar-state"


def host(copy):
    return f"{copy}.{DOMAIN}"


def url(copy, path="/"):
    return f"https://{host(copy)}{path}"


def origin(copy):
    return f"https://{host(copy)}"


def connect_proxy():
    """A forward proxy for the browsers that sends every CONNECT to a name
    under the domain to the proxy's published port, so that the browsers
    see the addresses on port 443, as on a server, and refuses every other
    name and every other port. Returns its port."""
    import threading

    def pipe(a, b):
        try:
            while True:
                d = a.recv(65536)
                if not d:
                    break
                b.sendall(d)
        except OSError:
            pass
        finally:
            for x in (a, b):
                try:
                    x.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def serve(c):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                d = c.recv(4096)
                if not d:
                    return c.close()
                head += d
            line = head.split(b"\r\n")[0].decode("latin1").split()
            name, _, port = line[1].rpartition(":") if len(line) > 1 else ("", "", "")
            if line[0] != "CONNECT" or port != "443" or not (name == DOMAIN or name.endswith("." + DOMAIN)):
                c.sendall(b"HTTP/1.1 502 Not this suite's address\r\nContent-Length: 0\r\n\r\n")
                return c.close()
            u = socket.create_connection(("127.0.0.1", PORT))
            c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            threading.Thread(target=pipe, args=(u, c), daemon=True).start()
            pipe(c, u)
        except OSError:
            c.close()

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)

    def accept():
        while True:
            c, _ = srv.accept()
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()
    return srv.getsockname()[1]


class Answer:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def get(self, name):
        return [v for k, v in self.headers if k.lower() == name.lower()]

    def one(self, name):
        v = self.get(name)
        return v[0] if v else ""

    @property
    def app(self):
        """The copy whose app answered, or '' when the app did not."""
        return self.one("X-Conformance-App")

    def json(self):
        try:
            return json.loads(self.body)
        except ValueError:
            return {}

    def reached_as(self):
        """The Remote-User the app received, or None when the app was not reached."""
        if not self.app:
            return None
        return (self.json().get("headers", {}).get("Remote-User") or [""])[0]

    def __repr__(self):
        loc = self.one("Location")
        return f"{self.status}" + (f" to {loc}" if loc else "") + (f" from the app {self.app}" if self.app else "")


def raw(copy_or_host, target, method="GET", headers=None, body=b""):
    """Sends one request through the proxy, as written. headers is a list of
    pairs, so a name may repeat."""
    h = copy_or_host if "." in copy_or_host else host(copy_or_host)
    lines = [f"{method} {target} HTTP/1.1", f"Host: {h}", "Connection: close", "User-Agent: conformance"]
    lines += [f"{k}: {v}" for k, v in (headers or [])]
    if body:
        lines.append(f"Content-Length: {len(body)}")
    msg = ("\r\n".join(lines) + "\r\n\r\n").encode("latin1") + body
    s = CTX.wrap_socket(socket.create_connection(("127.0.0.1", PORT), timeout=15), server_hostname=h)
    s.sendall(msg)
    buf = b""
    while True:
        try:
            c = s.recv(65536)
        except (socket.timeout, ssl.SSLError):
            break
        if not c:
            break
        buf += c
    s.close()
    head, _, rest = buf.partition(b"\r\n\r\n")
    hl = head.decode("latin1").split("\r\n")
    if not hl or not hl[0].startswith("HTTP"):
        return Answer(0, [], buf.decode("latin1", "replace"))
    hs = [(l.split(":", 1)[0], l.split(":", 1)[1].strip()) for l in hl[1:] if ":" in l]
    if any(k.lower() == "transfer-encoding" and "chunked" in v for k, v in hs):
        out, r = b"", rest
        while r:
            n, _, r = r.partition(b"\r\n")
            try:
                sz = int(n.split(b";")[0], 16)
            except ValueError:
                break
            if sz == 0:
                break
            out, r = out + r[:sz], r[sz + 2:]
        rest = out
    return Answer(int(hl[0].split()[1]), hs, rest.decode("utf-8", "replace"))


def cookie_header(cookies):
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies)


def hits():
    with urllib.request.urlopen(f"http://127.0.0.1:{HITS_PORT}/hits", timeout=10) as r:
        return json.load(r)


def reached(marker):
    """The requests whose target holds marker that reached the fixture app."""
    return [h for h in hits() if marker in h["target"]]


def probe(requests):
    """Sends requests straight to the service at signin:8080, from the probe
    container. Each request is {method, target, headers: [[k, v], ...]}."""
    p = subprocess.run(COMPOSE + ["exec", "-T", "probe", "python", "-I", "/probe.py"],
                       input=json.dumps(requests), capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError("probe: " + p.stderr[-500:])
    return [Answer(a["status"], [tuple(h) for h in a["headers"]], a["body"]) for a in json.loads(p.stdout)]


def verify_request(copy, role, readers, path="/", cookie="", xff=None, extra=(), method="GET"):
    """The question the proxy asks on a guarded request (A10.2), as the probe sends it."""
    h = [["Host", host(copy)], ["X-Forwarded-Host", host(copy)],
         ["X-Forwarded-Method", method], ["X-Forwarded-Uri", path], ["X-Forwarded-Proto", "https"],
         ["X-Auth-App", copy], ["X-Auth-Role", role]]
    if readers is not None:
        h.append(["X-Auth-Readers", ",".join(readers)])
    if readers == ["person"]:
        h.append(["X-Auth-Require", "person"])
    if cookie:
        h.append(["Cookie", cookie])
    for x in ([CLIENT] if xff is None else xff):
        h.append(["X-Forwarded-For", x])
    h += [list(e) for e in extra]
    return {"method": "GET", "target": "/verify", "headers": h}


def is_signin_redirect(a, copy):
    """Sent to sign in, as A10.2 defines it: a 302 to /_backbar/start?rd=<path>
    on the same address, and nothing else."""
    if a.status != 302:
        return False
    u = urllib.parse.urlsplit(urllib.parse.urljoin(url(copy, "/"), a.one("Location")))
    rd = urllib.parse.parse_qs(u.query).get("rd", [""])[0]
    return (u.scheme == "https" and u.port in (None, 443) and u.hostname == host(copy)
            and u.path == "/_backbar/start" and rd.startswith("/"))


def features():
    """The service's answer to GET /features (A10.4): (the features, a note).
    The features are None when the service gives no answer in the contract's form."""
    a = probe([{"method": "GET", "target": "/features", "headers": [["Host", "signin:8080"]]}])[0]
    try:
        j = json.loads(a.body)
    except ValueError:
        j = None
    if a.status != 200 or not isinstance(j, dict) or j.get("backbar-sign-in") != 1 or not isinstance(j.get("features"), list):
        return None, f"GET /features answered {a.status} {a.body[:80]!r}, not the contract's form"
    return set(j["features"]), f"GET /features answered {a.body[:200]}"


def set_cookie_attrs(sc):
    """name, value and the attributes of one Set-Cookie, attribute names lower-cased."""
    parts = [p.strip() for p in sc.split(";")]
    name, _, value = parts[0].partition("=")
    attrs = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        attrs[k.strip().lower()] = v.strip()
    return name.strip(), value.strip(), attrs
