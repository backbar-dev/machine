#!/usr/bin/env python3
"""The stand-in proxy renderer for the sign-in conformance suite.

This is the revision 7 bench renderer (handover evidence round3-r7,
render7.py), cut down to the rendering functions and driven by the suite's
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
A25 = {"default-src": ["'self'"], "script-src": ["'self'"], "style-src": ["'self'"], "img-src": ["'self'", "data:"],
       "font-src": ["'self'"], "connect-src": ["'self'"],
       "object-src": ["'none'"], "form-action": ["'self'"], "frame-ancestors": ["'none'"], "base-uri": ["'none'"]}
USE = {"script": "script-src", "style": "style-src", "image": "img-src", "font": "font-src", "media": "media-src",
       "connect": "connect-src", "frame": "frame-src", "form": "form-action"}

STRIP_ALWAYS = [
    # method, path and request rewriting
    "X-HTTP-Method-Override", "X-HTTP-Method", "X-Method-Override", "X-Original-*", "X-Rewrite-URL",
    "X-Override-URL", "X-Forwarded-Prefix", "X-Forwarded-Uri", "X-Forwarded-Method", "X-Forwarded-Path",
    "X-Forwarded-Port", "X-Forwarded-Server", "X-Forwarded-Scheme", "X-Forwarded-Ssl", "X-Host",
    "X-Url-Scheme", "Front-End-Https", "X-Real-IP", "Forwarded", "True-Client-IP", "HTTP2-Settings",
    # trusted-identity names that products and sign-in proxies ship with
    "X-WEBAUTH-*", "X-Forwarded-User", "X-Forwarded-Email", "X-Forwarded-Groups",
    "X-Forwarded-Preferred-Username", "X-Forwarded-Access-Token", "X-Auth-*", "X-Remote-*",
    "X-Authenticated-*", "X-Authentik-*", "X-User*", "X-Email", "X-Proxy-User", "X-Vouch-*", "X-Pomerium-*",
    "Cf-Access-*", "X-Ms-Client-Principal*", "X-Goog-Authenticated-*", "X-Amzn-Oidc-*",
    "X-Preferred-Username", "X-Token-*",
]
GATE_COPIES = ["Remote-User", "Remote-Email", "Remote-Roles", "Remote-Reader", "Remote-Assertion", "Remote-Assertion-ML-DSA-87"]
RENEW_NAMES = ["__Host-backbar-session", "__Secure-vps_auth_session", "vps_auth_session"]  # the last two until the switch


def lit(s):
    """A literal for a regex inside a CEL string: no backslashes."""
    return "".join("[.]" if c == "." else c for c in s)


def ci(s):
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else ("[.]" if c == "." else c) for c in s)


def form(p, open_):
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
            return "^" + out + (f"(/[{UNR}]+)*/?" if open_ else "(/[^?]*)?") + q
        if s == "*":
            out += "/" + (f"[{UNR}]+" if open_ else "[^/?]+")
        elif s.startswith("*.") and last:
            out += "/" + (f"[{UNR}]*" if open_ else "[^/?]*") + (lit(s[1:]) if open_ else ci(s[1:]))
        else:
            assert re.fullmatch(r"[a-z0-9._~-]+", s), p
            out += "/" + (lit(s) if open_ else ci(s) + ("([.][^/?]*)?" if last else ""))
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


def file_check(app):
    """The file-check rules this round adds (A3). Returns a list of refusals."""
    errs = []
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    for p, rs in by.items():
        posts = [r["who"] for r in rs if "POST" in r["methods"]]
        for r in rs:
            if posts and set(r["methods"]) & {"PUT", "PATCH", "DELETE"} and r["who"] != posts[0]:
                errs.append(f"{p}: {r['who']} for {r['methods']} differs from POST's {posts[0]}")
        for r in rs:
            if r["methods"] != ["any"] and "any" in r["methods"]:
                errs.append(f"{p}: any must stand alone")
    opens = [p for p, rs in by.items() if all(r["who"] in ("public", "webhook") for r in rs)]
    for p, rs in by.items():
        if any(r["who"] not in ("public", "webhook") for r in rs):
            for o in opens:
                if suffix_overlap(p, o):
                    errs.append(f"{p} and {o} overlap through the suffix rule")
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


def upstream(up, public, out, ind, hide=None):
    out.append(ind + f"reverse_proxy {up} {{")
    out.append(ind + "\timport " + ("strip_public" if public else "strip_auth_cookie"))
    if hide:
        out.append(ind + f"\theader_up -{hide}")
    out.append(ind + "\timport backbar_cookies_rename")
    out.append(ind + "}")


def size(s):
    """A2.6 sizes are decimal: 1m is 1,000,000 bytes, which is Caddy's 1MB."""
    return s if s.endswith("B") else s[:-1] + {"k": "KB", "m": "MB", "g": "GB"}[s[-1]]


def render(app):
    host, name, up = app["host"], app["name"], app.get("upstream", "echo:8080")
    tp = app["kind"] == "third-party"
    own_browser = tp   # r7 A4: every third-party product keeps its own browser policy
    origin = f"https://{host}.{{$DOMAIN}}"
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
    w("\troute {")
    for h in STRIP_ALWAYS:
        w(f"\t\trequest_header -{h}")
    # A request's trailers cannot be refused or stripped here: Go moves the Trailer header out of
    # the request's headers before Caddy sees it (tested). A3 tells the app to read identity from headers only.
    w('\t\t@backbar_override expression `{http.request.orig_uri}.matches("^[^?]*[?](.*&)?(?i:_method)(=|&|$)")`')
    w("\t\trespond @backbar_override 400")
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
    w("\t\t\t\theader_regexp Upgrade (?i)^websocket$")
    w(f"\t\t\t\theader Origin {origin}")
    w("\t\t\t}")
    w("\t\t}")
    w("\t\trespond @backbar_upgrade_refused 403")
    w("\t\theader {")
    if not own_browser:
        w(f'\t\t\t+Content-Security-Policy "{csp(app)}"')
        w("\t\t\t-Access-Control-Allow-*")
        w("\t\t\t-Access-Control-Expose-Headers")
    w('\t\t\tStrict-Transport-Security "max-age=31536000; includeSubDomains"')
    w("\t\t\tX-Content-Type-Options nosniff")
    w("\t\t\t-Clear-Site-Data")
    w("\t\t\tdefer")
    w("\t\t}")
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
	header_down Set-Cookie "(?i);(?:domain|path|secure)(=[^;]*)?(;|$)" "${2}"
	header_down Set-Cookie ";+" ";"
	header_down Set-Cookie ";$" ""
	header_down Set-Cookie "^(.+)$" "${1}; Path=/; Secure"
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
