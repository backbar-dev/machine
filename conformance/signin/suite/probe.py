"""Runs inside the probe container, on the sign-in service's own network.
Reads a JSON list of requests on stdin and sends each to signin:8080 as
written, byte for byte, so that a test can send what the proxy never would:
two X-Forwarded-For lines, or none. A request with "to": [host, port] goes
there instead, as another container on the app's network would send it.
Prints a JSON list of answers."""
import json
import socket
import sys

out = []
for r in json.load(sys.stdin):
    msg = f"{r['method']} {r['target']} HTTP/1.1\r\n"
    for k, v in r["headers"]:
        msg += f"{k}: {v}\r\n"
    body = r.get("body", "").encode()
    if body:
        msg += f"Content-Length: {len(body)}\r\n"
    msg += "Connection: close\r\n\r\n"
    s = socket.create_connection(tuple(r.get("to", ["signin", 8080])), timeout=10)
    s.sendall(msg.encode("latin1") + body)
    buf = b""
    while True:
        c = s.recv(65536)
        if not c:
            break
        buf += c
    s.close()
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin1").split("\r\n")
    status = int(lines[0].split()[1]) if lines and lines[0].startswith("HTTP") else 0
    hs = [[l.split(":", 1)[0], l.split(":", 1)[1].strip()] for l in lines[1:] if ":" in l]
    out.append({"status": status, "headers": hs, "body": rest[:2000].decode("utf-8", "replace")})
json.dump(out, sys.stdout)
