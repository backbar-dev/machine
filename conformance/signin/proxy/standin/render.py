#!/usr/bin/env python3
"""The stand-in proxy renderer for the sign-in conformance suite.

This is the revision 12 bench renderer (handover evidence round3-r12,
render12.py), cut down to the rendering functions and driven by the suite's
fixture. It stands in for Machine's own renderer until that lands (build
order item 4). The suite does not depend on it: it needs only a Caddy
configuration for the fixture, which any renderer can write.

Usage: render.py FIXTURE OUTDIR. Writes OUTDIR/sites.caddy.
"""
import re, sys, os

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
DOTSEG = r"^[^?]*/[.][.]?(/|[?]|$)"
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
    ps = sorted(by, key=lambda p: ("*" in p, -literals(p), "**" in p, p))
    moved = True
    while moved:
        moved = False
        for i in range(len(ps)):
            for j in range(i + 1, len(ps)):
                if open_of(ps[i]) and not open_of(ps[j]) and suffix_overlap(ps[j], ps[i]):
                    ps.insert(i, ps.pop(j)); moved = True; break
            if moved:
                break
    return ps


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


def file_check(app):
    """The file-check rules of A3 that compare routes. Returns a list of refusals."""
    errs = []
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    ALL = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
    expand = lambda ms: ALL if ms == ["any"] else set(ms) | ({"HEAD"} if "GET" in ms else set())
    for p, rs in by.items():
        for r in rs:
            if r["methods"] != ["any"] and "any" in r["methods"]:
                errs.append(f"{p}: any must stand alone")
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                both = expand(rs[i]["methods"]) & expand(rs[j]["methods"])
                if both:
                    errs.append(f"{p}: two routes allow {sorted(both)}")
    def sample(p):
        return "/" + "/".join("x" if s in ("*", "**") else ("x" + s[1:] if s.startswith("*.") else s) for s in p.strip("/").split("/")) if p != "/" else "/"
    def rd(r):
        return set(r.get("readers") or ["person"])
    def admits_all_of(r, post):
        """r12 A3: route r admits every request that the POST route admits."""
        if r["who"] == "public":
            return True
        if r["who"] == post["who"]:
            return rd(r) >= rd(post) and r.get("check") == post.get("check")
        return r["who"] == "user" and post["who"] not in ("public", "webhook", "platform", "user") and rd(r) >= rd(post)
    for p, prs in by.items():
        for post in prs:
            if app.get("kind") == "third-party" or "POST" not in expand(post["methods"]):
                continue
            if post["who"] == "webhook" and isinstance(post.get("check"), (tuple, list)):
                continue
            for q, qrs in by.items():
                if not (q == p or re.match(form(q, False), sample(p))):
                    continue
                for r in qrs:
                    if r is post or not (expand(r["methods"]) - {"POST"}):
                        continue
                    if not admits_all_of(r, post):
                        errs.append(f"{p}: POST admits a request that {r['methods']} on {q} refuses, and an override can name that method")
    opens = sorted({r["path"] for r in app["routes"] if r["who"] in ("public", "webhook")})
    roles = sorted({r["path"] for r in app["routes"] if r["who"] not in ("public", "webhook")})
    rank = order(by, lambda p: False)   # A3's order, without the bench's own moves
    for p in roles:
        for o in opens:
            if (suffix_overlap(p, o) or suffix_cover(p, o)) and rank.index(o) < rank.index(p):
                errs.append(f"{p} and {o} overlap through the suffix rule, and {o} is tried first")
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
    bad = [e.split(" and ")[1].split(" overlap")[0] for e in file_check(app) if "suffix rule" in e]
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



def from_fixture(fx):
    """The fixture's copies in the form render() takes."""
    apps = []
    for c in fx["copies"]:
        routes = []
        for r in c["routes"]:
            r = dict(r)
            r.pop("card_page", None)
            routes.append(r)
        app = {"name": c["name"], "host": c["host"], "kind": c["kind"], "routes": routes}
        if c["kind"] == "third-party":
            app.update(browser="own", websocket=False)
        apps.append(app)
    return apps


if __name__ == "__main__":
    import json
    fx = json.load(open(sys.argv[1]))
    out = cookies_snippet() + "".join(render(a) for a in from_fixture(fx))
    with open(os.path.join(sys.argv[2], "sites.caddy"), "w") as f:
        f.write(out)
