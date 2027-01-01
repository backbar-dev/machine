#!/usr/bin/env python3
"""The stand-in proxy renderer for the sign-in conformance suite.

This is the revision 15 bench renderer with the addendum's N1 and N2 fixes
(handover evidence round15-addendum/n1n2/render15.py), which imports the
vendored render13_l1.py and cexact.py beside it, and is driven by the
suite's fixture. It stands in for Machine's own renderer until that lands
(build order item 4). The suite does not depend on it: it needs only a Caddy
configuration for the fixture, which any renderer can write.

Usage: render.py FIXTURE OUTDIR. Writes OUTDIR/sites.caddy, or stops if the
file check refuses a copy. render.py --check FILE.json prints the file
check's refusals for one copy, one a line, and nothing for a copy it accepts.
"""

# The bench's own description follows.
"""r15 bench renderer (option C, owner 16 December 2026): render13 with the L1 path rule, owner-first dispatch and a
purely syntactic file check. A request's owner is the exact address it names, else the deepest folder whose
prefix it falls under; the owner's routes decide its role. A wildcard route only lists paths and methods inside
the folder that owns it, under that folder's role, so no ordering can hand a path to another role."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render13_l1 as B  # noqa: E402
from render13_l1 import *   # noqa: F401,F403  the prelude, gate, upstream, body and snippets are r13's
from render13_l1 import segs, form, cel, expand, refuse, gate, body, contains_written, literals, UNR

SEG = re.compile(r"[a-z0-9._~-]+")


def kind(p):
    """exact (literal segments), folder (literal segments then /**), or wildcard (anything with * besides)."""
    ss = segs(p)
    if ss and ss[-1] == "**" and all(SEG.fullmatch(s) for s in ss[:-1]):
        return "folder"
    if all(SEG.fullmatch(s) for s in ss):
        return "exact"
    return "wildcard"


def stem(seg):
    lead = len(seg) - len(seg.lstrip("."))
    rest = seg[lead:]
    return seg[:lead] + rest.split(".")[0] if rest else seg


def owner_of(app, p):
    """The folder that owns pattern p: the deepest folder pattern, other than p, that contains p as written."""
    fs = [q for q in {r["path"] for r in app["routes"]} if kind(q) == "folder" and q != p and contains_written(q, p)]
    return max(fs, key=lambda q: len(segs(q))) if fs else None


def overlap(p, q):
    """Two patterns can name the same address: segment by segment, final segments compared by stem, '*' any one
    segment, '/**' any rest (cexact.witness over the two classes; a syntactic comparison, no probes)."""
    import cexact as CX
    return CX.witness(CX.lang(p, False, cls=True), CX.lang(q, False, cls=True), []) is not None


def req(r):
    return (r["who"], tuple(sorted(r.get("readers") or ["person"])), str(r.get("check")))


def file_check(app, carveouts="folders"):
    """r15's file check: syntax only, no probes, no budget. carveouts='exact' applies the decision's wording
    (an opening inside a protected folder is an exact address only); 'folders' also allows a whole folder."""
    errs = []
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    for p, rs in by.items():
        ss = segs(p)
        if len(ss) > 16:
            errs.append(f"{p}: a pattern has at most 16 segments")
        for i, s in enumerate(ss):
            last = i == len(ss) - 1
            if not (SEG.fullmatch(s) or s == "*" or (last and s == "**") or (last and s.startswith("*.") and SEG.fullmatch(s[2:]))):
                errs.append(f"RULE1 {p}: a wildcard is a whole segment, a final /**, or a final *.ext")
        for r in rs:
            if r["methods"] != ["any"] and "any" in r["methods"]:
                errs.append(f"{p}: any must stand alone")
            if r.get("readers") and "person" not in r["readers"]:
                errs.append(f"{p}: readers must include person")
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                if expand(rs[i]["methods"]) & expand(rs[j]["methods"]):
                    errs.append(f"{p}: two routes allow the same method")
    pats = sorted(by)
    def opening(a, b):
        """Address a is an opening in b's pattern: b contains it as written."""
        return contains_written(b, a)
    for i, p in enumerate(pats):
        for q in pats[i + 1:]:
            kp, kq = kind(p), kind(q)
            if kp == kq == "folder" or not overlap(p, q):
                continue
            for r in by[p]:
                for c in by[q]:
                    if req(r) == req(c):
                        continue
                    ok = False
                    for a, b, ka in ((r, c, kp), (c, r, kq)):
                        if ka == "exact" and (B.admits_all(b, a) or opening(a["path"], b["path"])):
                            ok = True
                    if not ok:
                        errs.append(f"RULE1 {p} ({r['who']}) and {q} ({c['who']}) can name the same address: a role changes only at a folder or an address")
    groups = {}
    for p in by:
        ss = segs(p)
        if kind(p) == "wildcard" or not ss:
            continue
        name = ss[-2] if kind(p) == "folder" and len(ss) > 1 else (None if kind(p) == "folder" else ss[-1])
        if name is None:
            continue
        parent = ss[:-2] if kind(p) == "folder" else ss[:-1]
        groups.setdefault((tuple(parent), stem(name)), []).append(p)
    for (parent, st), ps in groups.items():
        if len(ps) > 1:
            reqs = {req(r) for p in ps for r in by[p]}
            if len(reqs) > 1:
                errs.append(f"RULE2 {', '.join(sorted(ps))}: addresses that differ only in a suffix share one who")
    for r in app["routes"]:
        if "POST" not in expand(r["methods"]):
            continue
        for q in app["routes"]:
            if q is r or not (q["path"] == r["path"] or (kind(q["path"]) == "folder" and contains_written(q["path"], r["path"]))):
                continue
            if not (expand(q["methods"]) - {"POST"}):
                continue
            if not B.admits_all(q, r):
                errs.append(f"RULE3 {r['path']}: the route that allows POST ({r['who']}) admits more than {q['path']} ({q['who']}) around it, and a POST can name that route's other methods")
    if carveouts == "exact":
        for p, rs in by.items():
            if kind(p) != "folder":
                continue
            f = owner_of(app, p)
            if f and any(r["who"] in ("public", "webhook") for r in rs) and any(q["who"] not in ("public", "webhook") for q in by[f]):
                errs.append(f"RULE5 {p}: an opening inside a protected folder is an exact address only")
    return errs


def match_form(r):
    """A protected exact address claims its stem in any case with any suffix (its class); an open one names itself
    in exact case. Folders and wildcard routes keep r13's forms."""
    p, op = r["path"], r["who"] == "public"   # a webhook is matched like a role: any case, its stem and a suffix
    if kind(p) == "exact" and not op:
        return form(B.stem_pattern(p), False)
    if kind(p) == "folder" and op and p != "/**":   # addendum N1: an open folder owns only the paths beneath it
        f = form(p, op)
        assert f"(/[{UNR}]+)*/?" in f
        return f.replace(f"(/[{UNR}]+)*/?", f"(/[{UNR}]+)+/?")
    return form(p, op)


def owners(app):
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    exacts = sorted([p for p in by if kind(p) == "exact"], key=lambda p: (-literals(p), p))
    folders = sorted([p for p in by if kind(p) == "folder"], key=lambda p: (-len(segs(p)), p))
    loose = sorted([p for p in by if kind(p) == "wildcard" and not owner_of(app, p)], key=lambda p: (-literals(p), p))
    inside = {}
    for p in by:
        if kind(p) == "wildcard" and owner_of(app, p):
            inside.setdefault(owner_of(app, p), []).append(p)
    out = []
    for p in exacts + folders + loose:
        wild = [r for q in sorted(inside.get(p, []), key=lambda q: (-literals(q), q)) for r in by[q]]
        out.append((p, by[p], wild))
    return out


def chosen(app, x, m):
    """The route r15's proxy answers (x, m) with, or None (405 or the fallback, which reach no app)."""
    for p, own, wild in owners(app):
        if any(re.match(match_form(r), x) for r in own):
            for r in sorted(wild + own, key=lambda r: not (r["methods"] != ["any"] or r in wild)):   # as rendered: a catch-all last
                if m in expand(r["methods"]) and re.match(match_form(r), x):
                    return r
            return None
    return None


def owner_form(p, open_):
    """The owner matcher: an exact address names itself, one final slash, and (protected) any ASCII case and any
    suffix; a folder names its prefix, then '/', '.' or the end (protected, any case) or itself and the paths
    below it (open, exact case)."""
    return form(p, open_)


def render(app):
    name, up = app["name"], app.get("upstream", "echo:8080")
    tp = app["kind"] == "third-party"
    # r13's prelude, cut at its dispatch, then r15's dispatch
    pre = B.render(dict(app, routes=[]))
    head = pre.split("\t\thandle {\n\t\t\troute {\n")[0]
    o = head.rstrip("\n").split("\n")
    w = o.append
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    rform = lambda r: match_form(r)
    meths = lambda r: [] if r["methods"] == ["any"] else r["methods"] + (["HEAD"] if "GET" in r["methods"] else [])
    shared = os.environ.get("SHARED", "1") == "1"
    groups = {}
    def gkey(r):
        return (r["who"], tuple(sorted(r.get("readers") or [])), str(r.get("check")), r.get("max_body"), bool(r.get("websocket")), bool(r.get("download")), r.get("card_page"))
    if shared:
        w("\t\troute {")
    for i, (p, own, wild) in enumerate(owners(app), 1):
        forms = sorted({rform(r) for r in own})
        w(f"\t\t@o{i} expression `" + " || ".join(cel(f) for f in forms) + "`")
        w(f"\t\thandle @o{i} {{")
        w("\t\t\troute {")
        seq = wild + own   # addendum N2: a matcher-less route is written last, so no route after it is shadowed
        seq = [r for r in seq if meths(r) or r in wild or len(forms) > 1] + [r for r in seq if not (meths(r) or r in wild or len(forms) > 1)]
        for j, r in enumerate(seq):
            ms = meths(r)
            key = f"o{i}r{j}"
            needs_form = r in wild or len(forms) > 1
            if ms or needs_form:
                w(f"\t\t\t\t@{key} {{")
                if ms:
                    w("\t\t\t\t\tmethod " + " ".join(ms))
                if needs_form:
                    w(f"\t\t\t\t\texpression `{cel(rform(r))}`")
                w("\t\t\t\t}")
                w(f"\t\t\t\thandle @{key} {{")
            else:
                w("\t\t\t\thandle {")
            ind = "\t\t\t\t\t"
            if shared:
                k = groups.setdefault(gkey(r), (len(groups), r))[0]
                w(ind + f"vars bb_g g{k}")
            else:
                w(ind + "route {")
                body(app, r, name, up, tp, key, o, ind + "\t")
                w(ind + "}")
            w("\t\t\t\t}")
        catchall = any(not meths(r) and not (r in wild or len(forms) > 1) for r in wild + own)
        if shared and not catchall:   # addendum N2: the adapter merges two matcher-less handles into one route
            w("\t\t\t\thandle {"); w("\t\t\t\t\trespond 405"); w("\t\t\t\t}")
        elif not shared:
            w("\t\t\t\trespond 405")
        w("\t\t\t}")
        w("\t\t}")
    if shared:
        w("\t\t}")
        for gk, (k, r) in groups.items():
            w(f"\t\t@bb_g{k} vars bb_g g{k}")
            w(f"\t\thandle @bb_g{k} {{")
            w("\t\t\troute {")
            body(app, r, name, up, tp, f"g{k}", o, "\t\t\t\t")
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


def as_app(c):
    """One copy of the fixture, or one leak file, in the form render() takes."""
    routes = []
    for r in c["routes"]:
        r = {k: v for k, v in r.items() if k not in ("card_page", "comment")}
        if isinstance(r.get("check"), list):
            r["check"] = tuple(r["check"])
        routes.append(r)
    app = {"name": c["name"], "host": c["host"], "kind": c["kind"], "routes": routes}
    if c["kind"] == "third-party":
        app.update(browser="own", websocket=False)
    return app


def from_fixture(fx):
    """The fixture's copies in the form render() takes."""
    return [as_app(c) for c in fx["copies"]]


def hook_secrets(apps):
    """A fresh secret for each webhook check the rendered copies name."""
    import secrets
    return {r["check"][1]: secrets.token_hex(16) for a in apps for r in a["routes"]
            if r["who"] == "webhook" and isinstance(r.get("check"), tuple)}


if __name__ == "__main__":
    import json
    fx = json.load(open(sys.argv[1]))
    apps = from_fixture(fx)
    refused = [(a["name"], e) for a in apps for e in file_check(a)]
    if refused:
        sys.exit("render.py: the file check refuses the fixture: " + "; ".join(f"{n}: {e}" for n, e in refused))
    # The leak files: the check refuses each, or it is rendered as a copy of
    # its own. refused.json names the refused ones for the suite.
    leaks, held = {}, []
    if fx.get("leak_files"):
        lf = json.load(open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[1])), fx["leak_files"]["file"])))
        for c in lf["files"]:
            a = as_app(dict(c, name=c["host"]))
            errs = file_check(a)
            if errs:
                leaks[c["host"]] = [e if isinstance(e, str) else repr(e) for e in errs]
            else:
                held.append(a)
    out = cookies_snippet() + "".join(render(a) for a in apps + held)
    with open(os.path.join(sys.argv[2], "sites.caddy"), "w") as f:
        f.write(out)
    with open(os.path.join(sys.argv[2], "refused.json"), "w") as f:
        json.dump(leaks, f, indent=1)
    with open(os.path.join(sys.argv[2], "hooks.env"), "w") as f:
        f.writelines(f"{k}={v}\n" for k, v in hook_secrets(apps + held).items())
