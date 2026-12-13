#!/usr/bin/env python3
"""check-caddy-pool.py -- keep Caddy's connection reuse in the supported shape.

Every request through Caddy rides on connections that are reused: the client's
keep-alive and resumed TLS session, and the pool of idle upstream connections
Caddy keeps to each app and to the gateway (the forward_auth guard). The
2026-12 performance waterfall (design-docs/research/perf-waterfall-2026-12.md)
measured what happens when any of them is lost: a fresh TLS connection for
every request cost three times the CPU of a reused one, and an idle pool of 8
against 32 requests in flight opened a new upstream connection for 38% of
requests and cut throughput by 27%. None of those losses shows up as an error,
so this check refuses the settings that cause them.

It reads the configuration a server runs: the Caddyfile, the rendered route
bundle .generated/caddy/apps.caddy (the apps' snippets, the gateway's guard
catalogue and the renderer's per-site defaults), and the global options that
docker/run-caddy.sh writes. A server whose bundle is not rendered yet is read
from apps/*/*.caddy instead.

    python3 scaffold/docker/check-caddy-pool.py [ROOT]
    python3 docker/check-caddy-pool.py FILE...        (named files, as given)

ROOT is a server repository (default "."); the scaffold itself is read as a
root too, with its own docker/ folder. Exit 0 when the configuration is in the
supported shape, 1 when it is not, 2 when ROOT is not a directory.

What is refused (the rule is the name an exception uses):

  keepalive-off        keepalive off (or 0) in a transport block
  keepalive-short      an upstream keepalive timeout under 30s
  pool-idle-per-host   keepalive_idle_conns_per_host under 32
  pool-idle-total      keepalive_idle_conns under 32 (unset or 0 is unlimited)
  pool-max-conns       max_conns_per_host under 32
  http-1.0             versions 1.0 in a transport block
  connection-close     a Connection: close header on a request or a response
  client-idle-short    servers { timeouts { idle ... } } under 30s
  no-http2             servers { protocols ... } without h2
  tls-resumption       session_tickets (anywhere), which only exists to
                       configure or switch off TLS session resumption

The floors are what the waterfall measured (32 is Caddy's own default and was
enough for 32 requests in flight on the smallest server), not a claim that 32
suits every server. A server that needs something else declares it, with the
reason, in a comment directly above the line:

    # scaffold-lint: pool-exception <rule> -- <reason>

The exception covers the next line of configuration only, so it sits with the
setting it excuses and goes when the setting does. An exception with no
reason, naming no rule, or excusing nothing is an error in its own right.
Comments in a .caddy file must not contain curly braces (render-caddy-routes.sh
counts them), so write the reason in words.
"""
import os
import re
import sys

POOL_FLOOR = 32
IDLE_FLOOR_SECONDS = 30.0

RULES = {
    "keepalive-off": "upstream keep-alive is switched off, so every request opens a new connection to the app or the gateway",
    "keepalive-short": f"the upstream keep-alive timeout is under {IDLE_FLOOR_SECONDS:g}s, so pooled connections close between requests",
    "pool-idle-per-host": f"the idle upstream pool is under {POOL_FLOOR} connections a host, so a busy server opens new connections (the waterfall measured -27% at 8)",
    "pool-idle-total": f"the idle upstream pool is under {POOL_FLOOR} connections in all",
    "pool-max-conns": f"connections to one upstream are capped under {POOL_FLOOR}, below the concurrency the pool is sized for",
    "http-1.0": "HTTP/1.0 to the upstream closes the connection after every request",
    "connection-close": "a Connection: close header ends keep-alive, so every request is a new connection",
    "client-idle-short": f"the client idle timeout is under {IDLE_FLOOR_SECONDS:g}s, so browsers reconnect (a fresh TLS connection costs three times a reused one)",
    "no-http2": "HTTP/2 is not enabled, so browsers open several connections instead of one",
    "tls-resumption": "session_tickets configures TLS session resumption, which Caddy leaves on by default",
}

MARKER = re.compile(r"scaffold-lint:\s*pool-exception\b(.*)$")
DURATION = re.compile(r"^(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h|d)?$")
UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def seconds(tok):
    """A Caddy duration as seconds: "30s", "2m", a bare number is seconds (as Caddy reads it), None if it is not one."""
    m = DURATION.match(tok)
    if not m:
        return None
    return float(m.group(1)) * UNITS[m.group(2) or "s"]


def number(tok):
    return int(tok) if re.fullmatch(r"\d+", tok) else None


def split_comment(line):
    """(code, comment): the line without its comment, and the comment text, outside quotes."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and line[i - 1] != "\\":
                quote = None
        elif ch in "\"`":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i], line[i + 1:]
    return line, None


def tokens(code):
    out = []
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"|`([^`]*)`|(\S+)', code):
        out.append(m.group(1) if m.group(1) is not None else m.group(2) if m.group(2) is not None else m.group(3))
    return out


def run_caddy_lines(text):
    """The Caddyfile text run-caddy.sh prints, one line for each printf of a line of it."""
    for raw in text.splitlines():
        m = re.match(r"""\s*printf\s+'((?:[^'\\]|\\.)*)'""", raw)
        if m and "\\n" in m.group(1):
            yield m.group(1).replace("\\n", "").replace("\\t", "\t")


class Finding:
    def __init__(self, path, line, rule, text):
        self.path, self.line, self.rule, self.text = path, line, rule, text


def lint_text(path, lines):
    """Findings, and exceptions, for one file's lines (a list of str)."""
    findings, exceptions, problems = [], [], []
    stack = []  # first token of each open block
    pending = []  # exceptions waiting for their line of configuration
    for no, raw in enumerate(lines, 1):
        code, comment = split_comment(raw.rstrip("\n"))
        if comment is not None:
            m = MARKER.search(comment)
            if m:
                body = m.group(1).strip()
                parts = re.match(r"^(\S+)\s*(?:--\s*(.*))?$", body)
                rule = parts.group(1) if parts else ""
                reason = (parts.group(2) or "").strip() if parts else ""
                if rule not in RULES:
                    problems.append(f"{path}:{no}: the exception names \"{rule}\", which is not a rule; the rules are {', '.join(RULES)}")
                elif not reason:
                    problems.append(f"{path}:{no}: the exception for {rule} gives no reason; write \"# scaffold-lint: pool-exception {rule} -- <why this server needs it>\"")
                else:
                    pending.append({"rule": rule, "line": no, "used": False, "path": path})
        code = code.strip()
        if not code:
            continue
        toks = tokens(code)
        if not toks:
            continue
        if code == "}":
            if stack:
                stack.pop()
            continue
        opens = code.endswith("{") and (len(code) == 1 or code[-2] in " \t")
        if opens:
            toks = tokens(code[:-1])
        head = toks[0] if toks else ""
        in_transport = "transport" in stack
        hit = []  # (rule, text)

        def add(rule, why=None):
            hit.append((rule, why or RULES[rule]))

        low = [t.lower() for t in toks]
        d = low[0] if low else ""
        if in_transport and d == "keepalive" and len(toks) > 1:
            if low[1] in ("off", "false") or seconds(low[1]) == 0:
                add("keepalive-off")
            else:
                s = seconds(low[1])
                if s is not None and s < IDLE_FLOOR_SECONDS:
                    add("keepalive-short")
        if in_transport and d == "keepalive_idle_conns_per_host" and len(toks) > 1:
            n = number(toks[1])
            if n is not None and n < POOL_FLOOR:
                add("pool-idle-per-host")
        if in_transport and d == "keepalive_idle_conns" and len(toks) > 1:
            n = number(toks[1])
            if n is not None and 0 < n < POOL_FLOOR:
                add("pool-idle-total")
        if in_transport and d == "max_conns_per_host" and len(toks) > 1:
            n = number(toks[1])
            if n is not None and 0 < n < POOL_FLOOR:
                add("pool-max-conns")
        if in_transport and d == "versions" and any(t == "1.0" for t in toks[1:]):
            add("http-1.0")
        if d in ("header", "header_up", "header_down", "request_header", "response_header"):
            flat = [t.lstrip("+-?>") for t in low[1:]]
            if "connection" in flat:
                i = flat.index("connection")
                if i + 1 < len(flat) and flat[i + 1].strip('"') == "close":
                    add("connection-close")
        if d == "idle" and "timeouts" in stack and len(toks) > 1:
            s = seconds(low[1])
            if s is not None and 0 < s < IDLE_FLOOR_SECONDS:
                add("client-idle-short")
        if d == "protocols" and "servers" in stack and len(toks) > 1:
            if "h2" not in low[1:] and "h2c" not in low[1:]:
                add("no-http2")
        if d == "session_tickets" or "session_tickets" in low[:2]:
            add("tls-resumption")
        for rule, why in hit:
            match = next((p for p in pending if p["rule"] == rule and not p["used"]), None)
            if match:
                match["used"] = True
                exceptions.append((path, no, rule, match["line"]))
            else:
                findings.append(Finding(path, no, rule, code))
        # An exception covers the one line of configuration that follows it.
        for p in pending:
            if not p["used"]:
                problems.append(f"{p['path']}:{p['line']}: the exception for {p['rule']} excuses nothing: the next line of configuration does not break that rule, so remove it")
        pending = []
        if opens:
            stack.append(head.lower())
    for p in pending:
        problems.append(f"{p['path']}:{p['line']}: the exception for {p['rule']} is not followed by a line of configuration")
    return findings, exceptions, problems


def inputs(root):
    """(path, kind) of each file read; kind is "caddy" or "run-caddy"."""
    out = []
    cf = os.path.join(root, "Caddyfile")
    if os.path.isfile(cf):
        out.append((cf, "caddy"))
    bundle = os.path.join(root, ".generated", "caddy", "apps.caddy")
    if os.path.isfile(bundle):
        out.append((bundle, "caddy"))
    else:
        apps = os.path.join(root, "apps")
        if os.path.isdir(apps):
            for app in sorted(os.listdir(apps)):
                d = os.path.join(apps, app)
                if os.path.isdir(d):
                    out += [(os.path.join(d, f), "caddy") for f in sorted(os.listdir(d)) if f.endswith(".caddy")]
    for rel in ("scaffold/docker/run-caddy.sh", "docker/run-caddy.sh"):
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            out.append((p, "run-caddy"))
            break
    return out


def main(argv):
    args = argv[1:]
    if args and all(os.path.isfile(a) for a in args):
        files = [(a, "run-caddy" if a.endswith(".sh") else "caddy") for a in args]
    else:
        root = args[0] if args else "."
        if not os.path.isdir(root):
            print(f"check-caddy-pool: {root} is not a directory", file=sys.stderr)
            return 2
        files = inputs(root)
        if not files:
            print(f"check-caddy-pool: nothing to read under {root} (no Caddyfile, no routes, no scaffold): no connection-reuse setting to check")
            return 0
    findings, problems, used = [], [], []
    for path, kind in files:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        lines = list(run_caddy_lines(text)) if kind == "run-caddy" else text.splitlines()
        fi, ex, pr = lint_text(path, lines)
        findings += fi
        used += ex
        problems += pr
    for f in findings:
        print(f"{f.path}:{f.line}: {f.rule}: {RULES[f.rule]}", file=sys.stderr)
        print(f"    {f.text}", file=sys.stderr)
        print(f"    If this server needs it, say why in a comment on the line above: # scaffold-lint: pool-exception {f.rule} -- <reason>", file=sys.stderr)
    for p in problems:
        print(p, file=sys.stderr)
    for path, no, rule, mline in used:
        print(f"check-caddy-pool: {path}:{no}: {rule} is declared an exception (line {mline})")
    if findings or problems:
        print(f"check-caddy-pool: {len(findings)} setting(s) outside the supported connection-reuse shape, {len(problems)} faulty exception(s)", file=sys.stderr)
        return 1
    print(f"check-caddy-pool: connection reuse is in the supported shape ({len(files)} file(s) read, {len(used)} exception(s) declared)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
