#!/usr/bin/env python3
"""slow-clients.py: check that the security lab's Caddy closes stalled
connections within a bound (regression-mining register CRM-012).

It holds four connections at once: TCP with no TLS handshake, a request
whose headers never finish, a body far short of its Content-Length, and a
TLS connection that sends nothing. Each must be closed by the server within
LIMIT seconds (default 120). Defensive check only; it opens four
connections and no more.

  python3 -I scripts/security-lab/slow-clients.py [PORT] [LIMIT]
"""
import socket
import ssl
import sys
import threading
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8443
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 120
HOST = "drafts.lab.example.invalid"
results = {}


def probe(mode):
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # the lab's own CA; only the timing matters here
    s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
    conn = s if mode == "no-handshake" else ctx.wrap_socket(s, server_hostname=HOST)
    start = time.time()
    if mode == "headers-unfinished":
        conn.sendall(f"GET /probe/public/x HTTP/1.1\r\nHost: {HOST}:{PORT}\r\n".encode())
    elif mode == "body-short":
        conn.sendall(f"POST /notes HTTP/1.1\r\nHost: {HOST}:{PORT}\r\nContent-Length: 100000\r\n\r\nab".encode())
    conn.settimeout(LIMIT)
    try:
        data = conn.recv(100)
        outcome = "closed" if not data else "answered"
    except socket.timeout:
        outcome = "still open"
    except (ssl.SSLError, OSError):
        outcome = "closed"
    results[mode] = (outcome, time.time() - start)


modes = ["no-handshake", "headers-unfinished", "body-short", "idle-after-handshake"]
threads = [threading.Thread(target=probe, args=(m,)) for m in modes]
for t in threads:
    t.start()
for t in threads:
    t.join()
failed = 0
for m in modes:
    outcome, secs = results.get(m, ("error", 0))
    ok = outcome in ("closed", "answered") and secs <= LIMIT
    failed += not ok
    print(f"  {'ok  ' if ok else 'FAIL'}  {m}: {outcome} after {secs:.0f} s")
sys.exit(1 if failed else 0)
