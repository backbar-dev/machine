"""Vendored for the sign-in conformance suite from the revision 15 bench
(round3-r13/options/cexact.py). render.py uses it for the file check."""
"""Option C: the restricted route grammar and an exact, segment-wise class check (no probes, no budget).

Shape rules (C):
  C1  a wildcard is a whole segment ('*'), a final '**', or a final '*.ext'. Nothing like 'page*'.
  C2  a '*.ext' route is never more open than a route that contains it (no carve-out through a suffix).
  C3  a carve-out is a route that the stricter route contains as written; there is no own-path exemption.
  strict variants measured beside it:
  C3s carve-outs only as exact literal paths (no '*' at all)          [the coordinator's example]
  C4s a boundary (a route stricter than one containing it) is a literal folder or a path with no '*.ext'

The check: for each pair (r, c) where c admits more than r, is there a path x in r's class, matched by c's
form, not caught first by r's own pattern, and a method m in r's methods or POST that c allows, outside
the C3 carve-out? Each language is a product of per-segment sets, so the question is decided per segment
over a finite candidate set, with a small DP for the 'not caught by r' part. A third route that would
intercept x is ignored, so the check may refuse more than it must; check_against() reports any such case.
"""
import re
import render13_l1 as N  # the bench imports render13; the helpers it uses are the same

UNR = "A-Za-z0-9._~-"


def shape(seg, last):
    if seg in ("*",) or (seg == "**" and last):
        return seg
    if last and seg.startswith("*.") and "*" not in seg[1:]:
        return "ext"
    if "*" in seg:
        return "bad"
    return "lit"


# ---- per-segment matchers: (kind, value, open, sfx)
def seg_re(m):
    kind, v, open_, sfx = m
    if kind == "any":
        return f"[{UNR}]+" if open_ else "[^/?]+"
    if kind == "*":
        return f"[{UNR}]+" if open_ else "[^/?]+"
    if kind == "ext":
        return (f"[{UNR}]*" + re.escape(v[1:])) if open_ else ("[^/?]*" + "(?i:" + re.escape(v[1:]) + ")")
    s = re.escape(v)
    if not open_:
        s = "(?i:" + s + ")"
    return s + ("([.][^/?]*)?" if sfx else "")


def lang(p, open_, cls=False):
    """Alternatives (segment matchers, tail) for pattern p as the proxy matches it (render13.form), or for its
    class when cls (the stem pattern, case folded, suffix on the final literal)."""
    if cls:
        p, open_ = N.stem_pattern(p), False
    ss = N.segs(p)
    out = []
    if ss and ss[-1] == "**":
        pre = ss[:-1]
        ms = [("lit", s, open_, False) if s != "*" else ("*", None, open_, False) for s in pre]
        out.append((ms, ("any", None, open_, False)))                      # prefix + one or more segments
        if pre and not open_ and ms[-1][0] == "lit":
            out.append((ms[:-1] + [("lit", pre[-1], open_, True)], None))   # prefix, with a suffix on its last
        out.append((ms, None))                                              # the prefix itself
        return out
    ms = []
    for i, s in enumerate(ss):
        last = i == len(ss) - 1
        if s == "*":
            ms.append(("*", None, open_, False))
        elif s.startswith("*.") and last:
            ms.append(("ext", s[1:], open_, False))
        else:
            ms.append(("lit", s, open_, last and not open_))
    return [(ms, None)]


def candidates(ms):
    lits = {m[1] for m in ms if m and m[0] == "lit"}
    exts = {m[1] for m in ms if m and m[0] == "ext"}
    c = {"q0z", "Q0Z", "q0z%20"}
    for s in lits:
        c |= {s, s.upper(), s + ".q0z", s.upper() + ".Q0Z"}
        for e in exts:
            c |= {s + e, s.upper() + e.upper(), s + ".q0z" + e}
    for e in exts:
        c |= {"q0z" + e, "Q0Z" + e.upper(), "q0z" + e + ".q0z"}
        for f in exts:
            c |= {"q0z" + e + f}
    return sorted(c)


def at(alt, L, i):
    """The matcher of alternative alt at position i of an L-segment path, or False if alt cannot have length L."""
    ms, tail = alt
    if tail is None:
        if L != len(ms):
            return False
        return ms[i]
    if L < len(ms) + 1:
        return False
    return ms[i] if i < len(ms) else tail


def witness(A, B, C):
    """A path in (union A) & (union B) and not in (union C), or None. A, B, C: lists of alternatives."""
    alts = [("A", a) for a in A] + [("B", b) for b in B] + [("C", c) for c in C]
    maxL = max([len(a[0]) + (1 if a[1] else 0) for _, a in alts] + [0]) + 1
    for L in range(0, maxL + 1):
        if L == 0:
            live0 = frozenset(k for k, (_, a) in enumerate(alts) if a[1] is None and not a[0])
            if ok(alts, live0):
                return "/"
            continue
        live0 = frozenset(k for k, (_, a) in enumerate(alts) if at(a, L, 0) is not False)
        states = {live0: []}
        for i in range(L):
            ms = [at(a, L, i) for _, a in alts]
            cands = candidates([m for m in ms if m])
            rx = [re.compile("^" + seg_re(m) + "$") if m else None for m in ms]
            nxt = {}
            for st, path in states.items():
                for v in cands:
                    ns = frozenset(k for k in st if rx[k] is not None and rx[k].match(v))
                    if not any(alts[k][0] == "A" for k in ns) or not any(alts[k][0] == "B" for k in ns):
                        continue
                    if ns not in nxt:
                        nxt[ns] = path + [v]
            states = nxt
            if not states:
                break
        for st, path in states.items():
            if ok(alts, st):
                return "/" + "/".join(path)
    return None


def ok(alts, st):
    return any(alts[k][0] == "A" for k in st) and any(alts[k][0] == "B" for k in st) and \
        not any(alts[k][0] == "C" for k in st)


def is_open(r):
    return r["who"] in ("public", "webhook")


def key(p):
    return ("*" in p, -N.literals(p), "**" in p, p)


def shapes(app, strict=False):
    """C1-C3 (and C3s, C4s when strict). Returns a list of (rule, message)."""
    out = []
    site = lambda r: app.get("kind") == "third-party" and r["path"] == "/**" and r["methods"] == ["any"]
    for r in app["routes"]:
        ss = N.segs(r["path"])
        for i, s in enumerate(ss):
            if shape(s, i == len(ss) - 1) == "bad":
                out.append(("C1", f"{r['path']}: the wildcard is not a whole segment"))
    for r in app["routes"]:
        for c in app["routes"]:
            if c is r or site(r) or c["path"] == r["path"] or N.admits_all(r, c):
                continue
            if not N.contains_written(r["path"], c["path"]):
                continue
            if not (set(N.expand(r["methods"])) & set(N.expand(c["methods"])) | {"POST"} & set(N.expand(c["methods"]))):
                continue
            last = N.segs(c["path"])[-1] if N.segs(c["path"]) else ""
            if last.startswith("*."):
                out.append(("C2", f"{c['path']} ({c['who']}) opens a suffix inside {r['path']} ({r['who']})"))
            elif strict and "*" in c["path"]:
                out.append(("C3s", f"{c['path']} ({c['who']}) is a wildcard carve-out inside {r['path']} ({r['who']})"))
            if strict and "*." in r["path"].rsplit("/", 1)[-1]:
                out.append(("C4s", f"{r['path']} ({r['who']}) is a boundary through a suffix"))
    return out


def check(app):
    """The exact class check of option C. Returns a list of (r, c, x, m)."""
    site = lambda r: app.get("kind") == "third-party" and r["path"] == "/**" and r["methods"] == ["any"]
    by = {}
    for r in app["routes"]:
        by.setdefault(r["path"], []).append(r)
    out = []
    for r in app["routes"]:
        if site(r):
            continue
        A = lang(r["path"], False, cls=True)
        for c in app["routes"]:
            if c is r or site(c) or N.admits_all(r, c):
                continue
            ms = [m for m in sorted(N.expand(r["methods"]) | {"POST"}) if m in N.expand(c["methods"])]
            carve = N.contains_written(r["path"], c["path"])
            ms = [m for m in ms if not (carve and m in N.expand(r["methods"]) and (m != "POST" or not N.expand(r["methods"]) - {"POST"}))]
            if not ms:
                continue
            B = lang(c["path"], is_open(c))
            C = []
            if c["path"] != r["path"] and key(r["path"]) < key(c["path"]):
                for q in by[r["path"]]:
                    C += lang(q["path"], is_open(q))
            x = witness(A, B, C)
            if x is not None:
                out.append((r, c, x, ms[0]))
    return out
