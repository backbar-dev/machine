"""Vendored for the sign-in conformance suite from the revision 15 bench
(round3-r13/options/render13_l1.py), with the bench's own copies cut and the
upstream set to the fixture app. render.py imports it.

r13 bench renderer: render12 with one class rule in the file check (H1, H2, H3; E4, G2, G9).
r12 bench renderer: render11 with the round 11 break fixes G1 to G9.
r11 bench renderer: render10 with the round 10 break fixes F1 to F8 and the #35 gate fix.\nr7 bench renderer. Throwaway; not Machine's. Writes the site blocks to stdout.

What changed from render4, by finding (R = reading review of r6, F = round 6 break,
D = differential search of r6):
  matching   every route matches the raw request target (orig_uri), each route by
             its own form: exact spelling for public and webhook routes, ASCII case
             folding and a format suffix for role routes (D1/R9, D3/F4).
  exemptions the cross-site, embedded and frame refusals exempt only the open route's
             own spelling and methods (D5/F3).
  upgrade    only 'websocket', only from the app's own origin, only on a route that
             declares it, never on a public part; HTTP2-Settings deleted (R1, D9).
  override   '_method' in the query refused (R2). Request trailers cannot be refused (F9, tested).
  gate       inline per route: X-Auth-Readers names the reader kinds the route admits;
             admission only on a Remote-Reader of those kinds; a renewal of
             __Host-backbar-session is relayed (D2, R3, R4). The fallback asks for a person (R5, D12).
  headers    nosniff and HSTS always; every Access-Control-Allow-* removed;
             Clear-Site-Data removed; more forwarding and identity names stripped
             (R8/F6, F2, R10/F10).
  cookies    request side keeps only __Host-app-<token>=<value> pairs (F8); response
             attribute rules anchored and safe for repeated attributes (D11).
  routes     max_body per route, download, check: app, platform refused, CSP from
             browser, framable copies (D6, D8, D4); webhook secret not forwarded (F7);
             /_backbar capped at 64KB (F11); the wide rule allows %28 (D10).
"""
import re, itertools, os

UNR = "A-Za-z0-9._~-"
TOKEN = "!#$%&'*+.^_`|~0-9A-Za-z-"
STRICT = r"^/([A-Za-z0-9._~-]+(/[A-Za-z0-9._~-]+)*/?)?([?].*)?$"
H = "[0-9A-Fa-f]"
C = "%[89ABab]" + H
ESC = "|".join([
    "%2[0-246-9A-Da-d]", "%3[0-9ACDEacde]", "%4" + H, "%5[0-9ABDEFabdef]", "%6" + H, "%7[0-9A-Ea-e]",
    "%[Cc][2-9A-Fa-f]" + C, "%[Dd]" + H + C,
    "%[Ee]0%[ABab]" + H + C, "%[Ee][1-9A-Ca-c]" + C + C, "%[Ee][Dd]%[89]" + H + C, "%[Ee][EFef]" + C + C,
    "%[Ff]0%[9ABab]" + H + C + C, "%[Ff][1-3]" + C + C + C, "%[Ff]4%8" + H + C + C,
])
SEG = "([A-Za-z0-9._~!$&'()*+,=:@-]|" + ESC + ")+"
WIDE = "^/(" + SEG + "(/" + SEG + ")*/?)?([?].*)?$"
FOLDS = "%(?i:2D|3[0-9]|4[1-9A-F]|5[0-9A]|5F|6[1-9A-F]|7[0-9A]|7E)|%(?i:C4%B[01]|C5%BF|E2%84%AA|EF%AC%8[0-6])"
DOTSEG = "^[^?]*(/[.][.]?(/|[?]|$)|" + FOLDS + ")"
# r10, E3: a query key that a parser decodes or normalises to _method
OVERRIDE = ("(?i)^[^?]*[?](?:.*[&;])?(?:[+]|%20)*(?:[[]|%5b)?(?:_|%5f|[.]|%2e|[[]|%5b|[+]|%20)(?:m|%6d)(?:e|%65)(?:t|%74)"
            "(?:h|%68)(?:o|%6f)(?:d|%64)(?:$|[=&;[]|[]]|%5b|%5d|%3d|%00)")
A25 = {"default-src": ["'self'"], "script-src": ["'self'"], "style-src": ["'self'"], "img-src": ["'self'", "data:"],
       "font-src": ["'self'"], "connect-src": ["'self'"],
       "object-src": ["'none'"], "form-action": ["'self'"], "frame-ancestors": ["'none'"], "base-uri": ["'none'"]}
USE = {"script": "script-src", "style": "style-src", "image": "img-src", "font": "font-src", "media": "media-src",
       "connect": "connect-src", "frame": "frame-src", "form": "form-action"}

STRIP_ALWAYS = [
    # method, path and request rewriting
    "X-HTTP-Method-Override", "X-HTTP-Method", "X-Method-Override", "X-Original-*", "X-Rewrite-URL",
    "X-Override-URL", "X-Forwarded-Prefix", "X-Forwarded-Uri", "X-Forwarded-Method", "X-Forwarded-Path",
    "X-Forwarded-*", "X-Host",
    "X-Url-Scheme", "Front-End-Https", "X-Real-IP", "Forwarded", "True-Client-IP", "HTTP2-Settings",
    # trusted-identity names that products and sign-in proxies ship with
    "X-WEBAUTH-*", "X-Forwarded-User", "X-Forwarded-Email", "X-Forwarded-Groups",
    "X-Forwarded-Preferred-Username", "X-Forwarded-Access-Token", "X-Auth-*", "X-Remote-*",
    "X-Authenticated-*", "X-Authentik-*", "X-User*", "X-Email", "X-Proxy-User", "X-Vouch-*", "X-Pomerium-*",
    "Cf-Access-*", "X-Ms-Client-Principal*", "X-Goog-Authenticated-*", "X-Amzn-Oidc-*",
    "X-Preferred-Username", "X-Token-*",
    # r10, E5: path rewriting, scheme, client address and client certificate
    "X-Script-Name", "X-Scheme", "X-Envoy-*", "X-Ingress-Path", "Base-Url", "X-Base-Url", "X-Proxy-Url",
    "Client-IP", "X-Client-IP", "X-Cluster-Client-IP", "CF-Connecting-IP", "Fastly-Client-IP", "X-ProxyUser-Ip",
    "X-Client-Cert*", "X-Ssl-*", "Ssl-Client-*",
]
GATE_COPIES = ["Remote-User", "Remote-Email", "Remote-Roles", "Remote-Reader", "Remote-Assertion", "Remote-Assertion-ML-DSA-87"]
RENEW_NAMES = ["__Host-backbar-session", "__Secure-vps_auth_session", "vps_auth_session"]  # the last two until the switch


def lit(s):
    """A literal for a regex inside a CEL string: no backslashes."""
    return "".join("[.]" if c == "." else c for c in s)


def ci(s):
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else ("[.]" if c == "." else c) for c in s)


def form(p, open_, suffix=True):
    """The raw-target regex for one route's pattern. open_: exact case, unreserved
    characters only. Otherwise ASCII case folding, and a final literal covers a suffix."""
    q = "([?].*)?$"
    if p == "/":
        return "^/" + q
    segs = p.strip("/").split("/")
    out = ""
    for i, s in enumerate(segs):
        last = i == len(segs) - 1
        if s == "**":
            return "^" + out + (f"(/[{UNR}]+)*/?" if open_ else ("([.][^/?]*/?|/[^?]*)?" if out and suffix else "(/[^?]*)?")) + q
        if s == "*":
            out += "/" + (f"[{UNR}]+" if open_ else "[^/?]+")
        elif s.startswith("*.") and last:
            out += "/" + (f"[{UNR}]*" if open_ else "[^/?]*") + (lit(s[1:]) if open_ else ci(s[1:]))
        else:
            assert re.fullmatch(r"[a-z0-9._~-]+", s), p
            out += "/" + (lit(s) if open_ else ci(s) + ("([.][^/?]*)?" if last and suffix else ""))
    return "^" + out + "/?" + q


def literals(p):
    return len(p.replace("*", ""))


def suffix_overlap(role_p, open_p):
    """A role pattern ending in a literal and an open pattern ending in *.ext that one
    path could both match through the suffix rule."""
    a, b = role_p.strip("/").split("/"), open_p.strip("/").split("/")
    if len(a) != len(b) or "*" in a[-1] or not b[-1].startswith("*."):
        return False
    return all(x == y or "*" in (x + y) for x, y in zip(a[:-1], b[:-1])) and "**" not in a + b


def order(by, open_of):
    """A3, r13: the most specific pattern first: exact before wildcard, then more literal characters. No pattern
    is moved for the suffix rule; the class rule refuses a file in which the order would hand a path to a
    route that admits more (E4, H1)."""
    return sorted(by, key=lambda p: ("*" in p, -literals(p), "**" in p, p))


def _inst(o, r):
    """Paths of open pattern o, choosing its wildcards from role pattern r's literals."""
    os_, rs = o.strip("/").split("/") if o != "/" else [], r.strip("/").split("/") if r != "/" else []
    out = []
    for tail in (False, True):
        segs = []
        for i, x in enumerate(os_):
            lit_ = rs[i] if i < len(rs) and "*" not in rs[i] else "x"
            if x == "**":
                if tail:
                    segs += [y if "*" not in y else "x" for y in rs[i:]]
                break
            segs.append(lit_ if x == "*" else (lit_ + x[1:] if x.startswith("*.") else x))
        out.append("/" + "/".join(segs))
    return out


def suffix_cover(r, o):
    """True when a path of open pattern o is matched by role pattern r only through
    r's format suffix (A3, r10: E4)."""
    full, plain = re.compile(form(r, False)), re.compile(form(r, False, suffix=False))
    return any(full.match(c) and not plain.match(c) for c in _inst(o, r))


def stem(seg):
    """A3: the stem of a final segment. 'report.json' -> 'report', '*.csv' -> '*', '.all.csv' -> '.all'
    (addendum 2, F30-4: leading dots belong to the stem); others unchanged."""
    if seg in ("*", "**"):
        return seg
    if seg.startswith("*."):
        return "*"
    lead = len(seg) - len(seg.lstrip("."))
    rest = seg[lead:]
    return seg[:lead] + rest.split(".")[0] if rest else seg


def class_paths(p, app):
    """Sample request paths of the equivalence class of pattern p (A3, r13): its stem, the stem with any
    format suffix, and each with or without one final slash. Wildcards take 'x' and the literals that
    other patterns of the app place there; suffixes are '.json' and every suffix any pattern names."""
    pats = [r["path"] for r in app["routes"]]
    lasts = [q.rsplit("/", 1)[-1] for q in pats]
    exts = {".json", "."} | {"." + t.split(".", 1)[1] for t in lasts if "." in t} | \
        {"." + t.rsplit(".", 1)[1] for t in lasts if "." in t}
    segs = [] if p == "/" else p.strip("/").split("/")
    if not segs:
        return ["/"]
    def choices(i, s):
        lits = {q.strip("/").split("/")[i] for q in pats if q != "/" and len(q.strip("/").split("/")) > i}
        lits = {x for x in lits if "*" not in x} | {stem(x) for x in lits if "*" not in x}
        return sorted({"x"} | lits) if s in ("*", "**") or s.startswith("*.") else [s]
    import itertools
    out = set()
    heads = list(itertools.product(*[choices(i, s) for i, s in enumerate(segs[:-1])]))[:64]
    last = segs[-1]
    for h in heads:
        base = "/" + "/".join(h) + ("/" if h else "")
        if last == "**":
            b = base.rstrip("/")
            tails = [b or "/"] + [b + e for e in exts] + [b + "/" + c for c in choices(len(segs) - 1, "**")] + \
                    [b + "/" + c + e for c in choices(len(segs) - 1, "**") for e in exts]
        else:
            st = stem(last)
            names = choices(len(segs) - 1, "*") if st == "*" else [st]
            tails = [base + n for n in names] + [base + n + e for n in names for e in exts]
        for t in tails:
            out.add(t)
            if t != "/":
                out.add(t + "/")
    return sorted(out)


def stem_pattern(p):
    """The pattern of p's class: p with its final segment replaced by that segment's stem."""
    if p == "/":
        return p
    segs = p.strip("/").split("/")
    return "/" + "/".join(segs[:-1] + [stem(segs[-1])])


def in_class(p, x):
    """x is in the equivalence class of p (A3, r13): it matches p's stem pattern in any ASCII case, with any
    format suffix on the final segment, and one final slash ignored."""
    return bool(re.match(form(stem_pattern(p), False), x))


def contains_written(big, small):
    """Every path of pattern small, as written, is a path of pattern big, as written."""
    b = [] if big == "/" else big.strip("/").split("/")
    t = [] if small == "/" else small.strip("/").split("/")
    for i, x in enumerate(b):
        if x == "**":
            return len(t) >= i
        if i >= len(t) or t[i] == "**":
            return False
        y = t[i]
        if x == y or x == "*":
            continue
        if x.startswith("*.") and i == len(b) - 1 and (y.endswith(x[1:]) and not y.startswith("*") or y == x):
            continue
        return False
    return len(t) == len(b)


def written(p, x):
    """x is a path of pattern p as written: lower-case literals, '*' one segment, '**' the rest, '*.ext' one
    segment with that suffix, and one final slash ignored. No case folding and no format suffix."""
    if x != "/" and x.endswith("/"):
        x = x[:-1]
    ps = [] if p == "/" else p.strip("/").split("/")
    xs = [] if x == "/" else x.strip("/").split("/")
    for i, s in enumerate(ps):
        if s == "**":
            return len(xs) >= i
        if i >= len(xs):
            return False
        if s == "*":
            continue
        if s.startswith("*.") and i == len(ps) - 1:
            if not (xs[i].endswith(s[1:]) and len(xs[i]) > len(s) - 1):
                return False
            continue
        if xs[i] != s:
            return False
    return len(xs) == len(ps)


ALL_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


def expand(ms):
    return ALL_METHODS if ms == ["any"] else set(ms) | ({"HEAD"} if "GET" in ms else set())


def admits_all(a, b):
    """Route a admits every request that route b admits (A3, r12)."""
    rd = lambda r: set(r.get("readers") or ["person"])
    if b["who"] == "platform" or a["who"] == "public":
        return True
    if a["who"] == "platform":
        return False
    if a["who"] == b["who"]:
        return rd(a) >= rd(b) and a.get("check") == b.get("check")
    return a["who"] == "user" and b["who"] not in ("public", "webhook", "user") and rd(a) >= rd(b)


def chosen(app, path, method):
    """The route the proxy answers (method, path) with: the most specific pattern whose forms match, then the
    route on it that allows the method in its own form. None for 405 or the fallback, which reach no app."""
    is_open = lambda r: r["who"] in ("public", "webhook")
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    for p in order(by, lambda q: all(is_open(r) for r in by[q])):
        if any(re.match(form(r["path"], is_open(r)), path) for r in by[p]):
            for r in by[p]:
                if method in expand(r["methods"]) and re.match(form(r["path"], is_open(r)), path):
                    return r
            return None
    return None


FRESH = "q0z"          # a wildcard value no pattern names (checked per file below)
BUDGET = 5_000_000     # addendum 4: comparisons one file may cost (addendum 2 set 20 million; 300 ordinary routes cost under 0.3 million)


LAST_WORK = [0]


def segs(p):
    return [] if p == "/" else p.strip("/").split("/")


MAX_SEGMENTS = 16      # addendum 3, G-2: the schema's limit on a pattern's segments


def _plan(r, c, exts, fresh):
    """The choices that make up the probes of the pair (r, c), and their count, without building any."""
    rs, cs = segs(stem_pattern(r)), segs(c)
    if not rs:
        return [], [["/"]], 1, rs, cs
    def at(i, s):
        o = cs[i] if i < len(cs) else None
        vals = {fresh}
        if o and "*" not in o:
            vals |= {o, stem(o)}
        elif o and o.startswith("*."):
            vals |= {fresh + o[1:]}
        return sorted(vals) if s == "*" else [s]
    heads = [at(i, s) for i, s in enumerate(rs[:-1])]
    last = rs[-1]
    if last == "**":
        tail = []
        for i in range(len(rs) - 1, len(cs)):
            o = cs[i]
            tail.append(fresh if "*" in o and not o.startswith("*.") else (fresh + o[1:] if o.startswith("*.") else o))
        lasts = [None] + [tail[:k] for k in range(1, len(tail) + 1)] + [[fresh]]
    else:
        lasts = [[n] for n in at(len(rs) - 1, "*" if last == "*" else last)]
    n = len(lasts) * (1 + len(exts)) * 2 * 3
    for h in heads:
        n *= len(h)
    return heads, lasts, n, rs, cs


def witnesses(r, c, exts, fresh, plan=None):
    """Addenda 2 and 3: the paths of r's class that c's pattern can reach, built lazily from the two patterns'
    own literals. Case is applied by whole segments in three shapes: as written; every segment upper case;
    and, when c is open, upper case wherever c has a bare wildcard and as written elsewhere, which is the
    spelling that escapes every other open pattern that c does not need to match."""
    heads, lasts, n, rs, cs = plan or _plan(r, c, exts, fresh)
    if not rs:
        yield "/"
        return
    for h in itertools.product(*heads):
        for t in lasts:
            parts = list(h) + (t or [])
            ends = [""] + list(exts) if parts else [""]
            for e in ends:
                if not parts:
                    yield "/"
                    continue
                for shape in ("w", "U", "C"):
                    if shape == "w":
                        q = parts
                    elif shape == "U":
                        q = [x.upper() for x in parts]
                    else:
                        q = [x.upper() if (i < len(cs) and cs[i] in ("*", "**")) or (i >= len(cs) and cs and cs[-1] == "**")
                             else x for i, x in enumerate(parts)]
                    v = "/" + "/".join(q[:-1] + [q[-1] + (e.upper() if shape == "U" else e)])
                    yield v
                    yield v + "/"


def may_meet(r, c):
    """A cheap test that c's pattern can reach a path of r's class: no index where both are literal with
    different stems (case folded), and lengths that a '**' can bridge. A False is exact; a True is checked."""
    rs, cs = segs(stem_pattern(r)), segs(c)
    for i in range(min(len(rs), len(cs))):
        a, b = rs[i], cs[i]
        if a == "**" or b == "**":
            return True
        if "*" in a or "*" in b:
            continue
        last = i == len(rs) - 1 or i == len(cs) - 1
        if (stem(a).lower() != stem(b).lower()) if last else (a.lower() != b.lower()):
            return False
    return len(rs) == len(cs) or (rs and rs[-1] == "**") or (cs and cs[-1] == "**")


def file_check(app):
    """The file-check rules of A3 that compare routes (r13 with addenda 1 and 2). Returns a list of refusals."""
    errs = []
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    for p in by:
        if len(segs(p)) > MAX_SEGMENTS:
            return [f"{p}: a pattern has at most {MAX_SEGMENTS} segments"]
    for p, rs in by.items():
        for r in rs:
            if r["methods"] != ["any"] and "any" in r["methods"]:
                errs.append(f"{p}: any must stand alone")
            if r.get("readers") and "person" not in r["readers"]:
                errs.append(f"{p}: readers must include person")
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                both = expand(rs[i]["methods"]) & expand(rs[j]["methods"])
                if both:
                    errs.append(f"{p}: two routes allow {sorted(both)}")
    # F31-3: in a third-party product only its one /** route with [any] is exempt, as first route and as answer
    site = (lambda r: app.get("kind") == "third-party" and r["path"] == "/**" and r["methods"] == ["any"])
    lasts = [q.rsplit("/", 1)[-1] for q in by]
    exts = sorted({".json", "."} | {"." + t.split(".", 1)[1] for t in lasts if "." in t.lstrip(".")} |
                  {"." + t.rsplit(".", 1)[1] for t in lasts if "." in t.lstrip(".")})
    lits = {x for q in by for x in segs(q)}
    fresh = FRESH
    while fresh in lits or fresh.upper() in {x.upper() for x in lits}:
        fresh += "z"
    forms = {r["path"]: re.compile(form(r["path"], r["who"] in ("public", "webhook"))) for r in app["routes"]}
    ordered = order(by, lambda q: all(r["who"] in ("public", "webhook") for r in by[q]))
    rforms = {q: [(r, re.compile(form(q, r["who"] in ("public", "webhook")))) for r in by[q]] for q in ordered}
    work = [0]
    def answer(x, m):
        for q in ordered:
            hit = False
            for r, f in rforms[q]:
                work[0] += 1
                if f.match(x):
                    hit = True
                    if m in expand(r["methods"]):
                        return r
            if hit:
                return None
        return None
    seen = set()
    for r in app["routes"]:
        if site(r):
            continue
        rcls = re.compile(form(stem_pattern(r["path"]), False))
        for c in app["routes"]:
            work[0] += 1
            if c is r or site(c) or admits_all(r, c) or not may_meet(r["path"], c["path"]):
                continue
            ends = {r["path"].rsplit("/", 1)[-1], c["path"].rsplit("/", 1)[-1]}
            pex = {".json", "."} | {e for e in exts if any(t.lower().endswith(e.lower()) for t in ends)}
            cl = c["path"].rsplit("/", 1)[-1]
            if cl.startswith("*."):          # addendum 4, H-1: a compound suffix ending in c's own
                pex.add("." + fresh + cl[1:])
            pex = sorted(pex)
            plan = _plan(r["path"], c["path"], pex, fresh)
            work[0] += plan[2]               # counted before any probe is built (G-2)
            if work[0] > BUDGET:
                return errs + [f"the routes are too many or too intricate to check: the class rule's work passed "
                               f"its limit of {BUDGET:,} comparisons, so the file is refused"]
            for x in witnesses(r["path"], c["path"], pex, fresh, plan):
                if work[0] > BUDGET:
                    return errs + [f"the routes are too many or too intricate to check: the class rule's work passed "
                                   f"its limit of {BUDGET:,} comparisons, so the file is refused"]
                if not forms[c["path"]].match(x) or not rcls.match(x):
                    continue
                own = written(r["path"], x)
                for m in sorted(expand(r["methods"]) | {"POST"}):
                    a = answer(x, m)
                    if a is not c:
                        continue
                    carve = own or contains_written(r["path"], c["path"])
                    if carve and m in expand(r["methods"]) and (m != "POST" or not expand(r["methods"]) - {"POST"}):
                        continue
                    key = (r["path"], c["path"], c["who"])
                    if key not in seen:
                        seen.add(key)
                        errs.append(f"CLASS {r['path']} ({r['who']}) is reached at {x} by {m} through {c['path']} ({c['who']})")
    LAST_WORK[0] = work[0]
    return errs


def cel(rx):
    return f'{{http.request.orig_uri}}.matches("{rx}")'


def csp(app, domain="{$DOMAIN}"):
    b = app.get("browser")
    pol = {k: list(v) for k, v in A25.items()}
    if isinstance(b, dict):
        for h in b.get("hosts", []):
            for u in h["use"]:
                pol.setdefault(USE[u], ["'self'"]).append("https://" + h["host"])
        if b.get("inline_scripts"):
            pol["script-src"].append("'unsafe-inline'")
        if b.get("inline_styles"):
            pol["style-src"].append("'unsafe-inline'")
        if app.get("framable_by"):
            pol["frame-ancestors"] = ["'self'"] + [f"https://{c}.{domain}" for c in app["framable_by"]]
    # r11 A2.5: a copy that another copy lets frame it gets that copy's address in frame-src
    for other in globals().get("APPS", ()):
        if app.get("host") in (other.get("framable_by") or []) and other is not app:
            pol.setdefault("frame-src", ["'self'"]).append(f"https://{other['host']}.{domain}")
    return "; ".join(k + " " + " ".join(v) for k, v in pol.items())


def gate(name, role, readers, out, ind):
    w = lambda s: out.append(ind + s)
    kinds = readers or ["person"]
    w("import strip_client_identity")
    w("reverse_proxy {vars.scaffold_gateway} {")
    w("\tmethod GET")
    w("\trewrite /verify")
    w("\theader_up X-Forwarded-Method {method}")
    w("\theader_up X-Forwarded-Uri {uri}")
    w(f'\theader_up X-Auth-App "{name}"')
    w(f'\theader_up X-Auth-Role "{role}"')
    w(f'\theader_up X-Auth-Readers "{",".join(kinds)}"')
    if kinds == ["person"]:
        w("\theader_up X-Auth-Require person")
    for label, renew in (("renewed", True), ("allowed", False)):
        w(f"\t@{label} {{")
        w("\t\tstatus 2xx")
        if renew:
            for n in RENEW_NAMES:
                w(f"\t\theader Set-Cookie {n}=*")
        for k in kinds:
            w(f"\t\theader Remote-Reader {k}")
        w("\t}")
        w(f"\thandle_response @{label} {{")
        for h in GATE_COPIES:
            w(f"\t\trequest_header {h} {{http.reverse_proxy.header.{h.replace('ML-DSA-87', 'Ml-Dsa-87')}}}")
        if renew:
            w("\t\theader +Set-Cookie {http.reverse_proxy.header.Set-Cookie}")
        w("\t}")
    # r11: any other 2xx names no reader the route admits; it is a refusal, and its body never reaches the browser
    w("\t@unlisted status 2xx")
    w("\thandle_response @unlisted {")
    w("\t\trespond 403")
    w("\t}")
    w("}")
    for k, h in enumerate(GATE_COPIES):
        w(f"request_header @backbar_unset{k} -{h}")
    w('header ?Cache-Control "private, no-store"')


def refuse(who, out, ind):
    """A9 bullets 4 and 5, for the route the request resolved to: a webhook is exempt from
    the cross-site refusal, and a public route from the embedded and framed refusals."""
    if who != "webhook":
        out.append(ind + "respond @backbar_cross_site 403")
    if who != "public":
        for nm in ("embedded", "framed_x", "framed_s"):
            out.append(ind + f"respond @backbar_{nm} 403")


CUR_TP = [False]


def upstream(up, public, out, ind, hide=None):
    out.append(ind + f"reverse_proxy {up} {{")
    out.append(ind + "\timport " + ("strip_public" if public else "strip_auth_cookie"))
    if hide:
        out.append(ind + f"\theader_up -{hide}")
    out.append(ind + "\timport backbar_cookies_rename")
    if not CUR_TP[0]:
        for h in ("Content-Security-Policy", "Content-Security-Policy-Report-Only", "Report-To", "Reporting-Endpoints", "NEL"):
            out.append(ind + f"\theader_down -{h}")
    out.append(ind + "}")


def size(s):
    """A2.6 sizes are decimal: 1m is 1,000,000 bytes, which is Caddy's 1MB."""
    return s if s.endswith("B") else s[:-1] + {"k": "KB", "m": "MB", "g": "GB"}[s[-1]]


def render(app):
    bad = {e.split(" through ")[1].split(" (")[0] for e in file_check(app) if e.startswith("CLASS ") and
           e.rsplit("(", 1)[1].rstrip(")") in ("public", "webhook")}
    if bad:   # Machine refuses the file; the bench drops the open route so that the case tests the effect
        app = dict(app, routes=[r for r in app["routes"] if not (r["who"] in ("public", "webhook") and r["path"] in bad)])
    host, name, up = app["host"], app["name"], app.get("upstream", "echo:8080")
    tp = app["kind"] == "third-party"
    CUR_TP[0] = tp
    own_browser = tp   # r7 A4: every third-party product keeps its own browser policy
    origin = f"https://{host}.{{$DOMAIN}}" + app.get("origin_suffix", "")  # the bench port, for real browsers
    allow = WIDE if tp else STRICT
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    is_open = lambda r: r["who"] in ("public", "webhook")
    path_open = lambda p: all(is_open(r) for r in by[p])
    rform = lambda r: form(r["path"], is_open(r))
    meths = lambda r: [] if r["methods"] == ["any"] else r["methods"] + (["HEAD"] if "GET" in r["methods"] else [])
    o = []; w = o.append
    w(f"# Rendered from apps/{name}/backbar.yaml and backbar-decisions.yaml ({app['kind']}). Do not edit.")
    w(f"{host}.{{$DOMAIN}} {{")
    w("\tvars scaffold_gateway signin:8080")
    if os.environ.get("BENCH_ACCESS_LOG"):
        hooks = sorted({r["check"][0] for r in app["routes"] if r["who"] == "webhook" and r.get("check") != "app"})
        w("\tlog {")
        if hooks:
            w("\t\tformat filter {")
            for h in hooks:
                w(f"\t\t\trequest>headers>{'-'.join(x[:1].upper() + x[1:].lower() for x in h.split('-'))} delete")
            w("\t\t}")
        w("\t}")
    for k, h in enumerate(GATE_COPIES):
        w(f"\t@backbar_unset{k} header_regexp {h} ^\\{{http\\.")
    # The refusals of A9 bullets 4 and 5. Each route applies the ones that bind it (refuse()).
    w("\t@backbar_cross_site {")
    w("\t\tnot method GET HEAD OPTIONS")
    w(f'\t\texpression `({{header.Origin}} != "" && {{header.Origin}} != "{origin}") || !({{header.Sec-Fetch-Site}} in ["", "same-origin", "none"])`')
    w("\t}")
    framable = bool(app.get("framable_by"))
    for nm, sites, dests, extra in (
            ("embedded", ["same-site", "cross-site"], None, ["not header Sec-Fetch-Mode navigate"]),
            ("framed_x", ["cross-site"], ["iframe", "frame", "object", "embed", "fencedframe"], []),
            ("framed_s", ["same-site"], ["object", "embed", "fencedframe"] + ([] if framable else ["iframe", "frame"]), [])):
        w(f"\t@backbar_{nm} {{")
        for x in sites:
            w(f"\t\theader Sec-Fetch-Site {x}")
        for d in dests or []:
            w(f"\t\theader Sec-Fetch-Dest {d}")
        for e in extra:
            w("\t\t" + e)
        w("\t}")
    w("\thandle_errors {")
    if not own_browser:
        w(f'\t\theader Content-Security-Policy "{csp(app)}"')
    w('\t\theader Strict-Transport-Security "max-age=31536000; includeSubDomains"')
    w("\t\theader X-Content-Type-Options nosniff")
    w("\t\trespond \"\" {err.status_code}")
    w("\t}")
    w("\troute {")
    w("\t\theader {")
    if not own_browser:
        w(f'\t\t\t+Content-Security-Policy "{csp(app)}"')
        w("\t\t\t-Access-Control-Allow-*")
        w("\t\t\t-Access-Control-Expose-Headers")
    w('\t\t\tStrict-Transport-Security "max-age=31536000; includeSubDomains"')
    w("\t\t\tX-Content-Type-Options nosniff")
    w("\t\t\t-Clear-Site-Data")
    w("\t\t\t-Service-Worker-Allowed")
    w("\t\t\tdefer")
    w("\t\t}")
    for h in STRIP_ALWAYS:
        w(f"\t\trequest_header -{h}")
    # A request's trailers cannot be refused or stripped here: Go moves the Trailer header out of
    # the request's headers before Caddy sees it (tested). A3 tells the app to read identity from headers only.
    w('\t\t@backbar_override expression `{http.request.orig_uri}.matches("' + OVERRIDE + '")`')
    w("\t\trespond @backbar_override 400")
    w('\t\t@backbar_host expression `!{http.request.hostport}.matches("^[A-Za-z0-9.-]+(:' + os.environ.get("BENCH_PORT", "443") + ')?$")`')
    w("\t\trespond @backbar_host 400")
    w("\t\t@backbar_sw {")
    w("\t\t\theader Service-Worker *")
    w('\t\t\texpression `{http.request.orig_uri}.matches("^/[^/?]*([?].*)?$")`')
    w("\t\t}")
    w("\t\trespond @backbar_sw 403")
    w("\t\t@backbar_upgrade_req header Upgrade *")
    w("\t\trequest_header @backbar_upgrade_req Connection Upgrade")
    w("\t\t@backbar_no_upgrade not header Upgrade *")
    w("\t\trequest_header @backbar_no_upgrade -Connection")
    w(f'\t\t@backbar_path expression `!{{http.request.orig_uri}}.matches("{allow}") || {{http.request.orig_uri}}.matches("{DOTSEG}")`')
    w("\t\trespond @backbar_path 400")
    # an upgrade: websocket only, from the app's own origin only (each route decides where)
    w("\t\t@backbar_upgrade_refused {")
    w("\t\t\theader Upgrade *")
    w("\t\t\tnot {")
    w('\t\t\t\texpression `{http.request.header.Upgrade}.matches("^(?i:websocket)$")`')
    w(f"\t\t\t\theader Origin {origin}")
    w("\t\t\t}")
    w("\t\t}")
    w("\t\trespond @backbar_upgrade_refused 403")
    w(f"\t\t@backbar_reserved path_regexp ^/{ci('_backbar')}(/.*)?$")
    w("\t\thandle @backbar_reserved {")
    w("\t\t\troute {")
    refuse("reserved", o, "\t\t\t\t")
    w("\t\t\t\trequest_body {"); w("\t\t\t\t\tmax_size 64KB"); w("\t\t\t\t}")
    w("\t\t\t\t@backbar_reserved_upgrade header Upgrade *")
    w("\t\t\t\trespond @backbar_reserved_upgrade 403")
    w("\t\t\t\timport strip_client_identity")
    w("\t\t\t\treverse_proxy {vars.scaffold_gateway}")
    w("\t\t\t}")
    w("\t\t}")
    for i, p in enumerate(order(by, path_open), 1):
        rs = by[p]
        forms = sorted({rform(r) for r in rs})
        w(f"\t\t@p{i} expression `" + " || ".join(cel(f) for f in forms) + "`")
        w(f"\t\thandle @p{i} {{")
        w("\t\t\troute {")
        for j, r in enumerate(rs):
            ms = meths(r)
            key = f"p{i}r{j}"
            if ms or len(forms) > 1:
                w(f"\t\t\t\t@{key} {{")
                if ms:
                    w("\t\t\t\t\tmethod " + " ".join(ms))
                if len(forms) > 1:
                    w(f"\t\t\t\t\texpression `{cel(rform(r))}`")
                w("\t\t\t\t}")
                w(f"\t\t\t\thandle @{key} {{"); ind = "\t\t\t\t\t"
            else:
                w("\t\t\t\thandle {"); ind = "\t\t\t\t\t"
            w(ind + "route {")
            body(app, r, name, up, tp, key, o, ind + "\t")
            w(ind + "}")
            w("\t\t\t\t}")
        if not any(r["methods"] == ["any"] and len(forms) == 1 for r in rs):
            w("\t\t\t\trespond 405")
        w("\t\t\t}")
        w("\t\t}")
    w("\t\thandle {")
    w("\t\t\troute {")
    refuse("fallback", o, "\t\t\t\t")
    w("\t\t\t\t@backbar_fallback_upgrade header Upgrade *")
    w("\t\t\t\trespond @backbar_fallback_upgrade 403")
    gate(name, "user", ["person"], o, "\t\t\t\t")
    w("\t\t\t\trespond 404")
    w("\t\t\t}")
    w("\t\t}")
    w("\t}")
    w("}")
    return "\n".join(o) + "\n"


def body(app, r, name, up, tp, key, o, ind):
    w = lambda s: o.append(ind + s)
    refuse(r["who"], o, ind)
    mb = r.get("max_body") or app.get("max_body") or ("256k" if r["who"] == "webhook" else "1m")
    w("request_body {"); w(f"\tmax_size {size(mb)}"); w("}")
    ws = r.get("websocket") or (tp and app.get("websocket") and r["who"] not in ("public", "webhook"))
    if not ws:
        w(f"@{key}up header Upgrade *")
        w(f"respond @{key}up 403")
    else:   # r10, E2: header_down never sees a 101, so its Set-Cookie is deleted
        w("header {"); w("\t-Set-Cookie"); w("\tmatch {"); w("\t\tstatus 101"); w("\t}"); w("\tdefer"); w("}")
    if r["who"] == "platform":
        w("respond 403")
        return
    if r.get("download") and not tp:
        w("header {"); w("\tContent-Disposition attachment"); w("\tdefer"); w("}")
    if r["who"] == "public":
        upstream(up, True, o, ind)
    elif r["who"] == "webhook":
        if r["check"] == "app":
            upstream(up, True, o, ind)
        else:
            h, env = r["check"]
            w(f'@{key}unsigned expression `{{env.{env}}} == "" || {{header.{h}}} != {{env.{env}}}`')
            w(f"respond @{key}unsigned 403")
            upstream(up, True, o, ind, hide=h)
    else:
        gate(name, r["who"], r.get("readers"), o, ind)
        upstream(up, False, o, ind)


def np_fragment(p):
    """A cookie fragment, up to ';', that does not begin with p (RE2 has no lookahead)."""
    alts = []
    for i in range(len(p)):
        c = p[i]
        alts.append(re.escape(p[:i]).replace("\\-", "-") + "[^;" + ("\\-" if c == "-" else c) + "][^;]*")
    for i in range(1, len(p)):
        alts.append(re.escape(p[:i]).replace("\\-", "-"))
    return "(?:" + "|".join(alts) + ")"


PRE = "__Host-app-"
COOKIES = r"""(backbar_cookies_rename) {
	header_up Cookie "[ \t]*;[ \t]*" ";;"
	header_up Cookie "(^|;)NPFRAG(;|$)" "${1}${2}"
	header_up Cookie "(^|;)__Host-app-(?:[TOKEN]*(?:[^TOKEN=;][^;]*)?|=[^;]*)(;|$)" "${1}${2}"
	header_up Cookie "(^|;)__Host-app-" "${1}"
	header_up Cookie ";+" "; "
	header_up Cookie "^[; ]+|[; ]+$" ""
	header_down Set-Cookie "[ \t\f\v]*([=;])[ \t\f\v]*" "${1}"
	header_down Set-Cookie "^(?:[TOKEN]*(?:[^TOKEN=].*)?|=.*)$" ""
	header_down Set-Cookie "^([TOKEN]+)=" "__Host-app-${1}="
	header_down Set-Cookie ";" ";;"
	header_down Set-Cookie "(?i);(?:domain|path|secure|priority)(=[^;]*)?(;|$)" "${2}"
	header_down Set-Cookie ";+" ";"
	header_down Set-Cookie ";$" ""
	header_down Set-Cookie "^(.+)$" "${1}; Path=/; Secure; Priority=Low"
}
"""


def cookies_snippet():
    return COOKIES.replace("NPFRAG", np_fragment(PRE)).replace("TOKEN", TOKEN)
