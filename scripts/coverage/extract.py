#!/usr/bin/env python3
"""List the platform's mechanisms mechanically, from the code.

    python3 scripts/coverage/extract.py --interlock PATH [--machine PATH]
                                        [--format tsv|json]

The coverage table (spec/backbar-yaml/v1/coverage.tsv) has one row for each
mechanism a server or an app can meet. This script finds those mechanisms in
the code itself, so that check.py can compare the two in both directions.
It reads files only: no network, no git, and the same tree always gives the
same output, sorted.

From Machine (the tree this script lives in, or --machine):
  marker          every "# scaffold-..." marker the renderers and checkers
                  match or write, and each "scaffold-lint: <word>" form
  manifest-line   every "@..." line the renderers write to or read from the
                  gateway's roles manifest
  generated-file  every file the renderers write under .generated/caddy/
  snippet         every catalogue snippet the renderers recognise by name
                  after "import"
  network         every network name the renderers give an app or the stack

From Interlock (a checkout passed as --interlock):
  setting         every environment setting read in internal/config
  setting-retired every setting internal/config names only to refuse it
  route           every route registered on a mux, with its method
  manifest-line   every "@..." keyword the manifest parser knows
  header          every request or response header the server sets, strips
                  or reads, and every header the Caddy catalogue
                  (deploy/auth.caddy) copies, sets or strips
  snippet         every snippet the Caddy catalogue defines
  cookie          every cookie name the server sets

Where the code does not keep a surface in one place, the script cannot be
sure it has found everything, and it says so: the "consolidate" list names
each such place. It never guesses past one. A finding there is a reason to
move the surface into one table in the code, not to widen this script.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
MACHINE_DEFAULT = HERE.parent.parent.parent

# The Machine files that read or write markers, manifest lines, generated
# files, snippet names and networks. A new renderer must be added here; the
# check fails when a file under docker/ or scripts/server/ matches a marker
# and is not listed (see unlisted_marker_readers).
MACHINE_FILES = (
    "docker/render-caddy-routes.sh",
    "docker/render-app-roles.sh",
    "docker/render-egress.py",
    "docker/render-app-uids.py",
    "docker/render-app-links.py",
    "docker/check-caddy-pool.py",
    "docker/stacklib.py",
    "scripts/server/check-app-declarations.py",
    "scripts/server/backbarproxy.py",
    "scripts/server/render-backbar-compose.py",
    "scripts/server/register-app.py",
    "scripts/server/check-template-consistency.sh",
)

# Headers that are HTTP mechanics, not part of any contract between the
# platform's parts. They are left out of the header list, and named here so
# that the choice is visible.
HTTP_MECHANICS = frozenset({
    "Accept", "Allow", "Cache-Control", "Content-Disposition", "Content-Type",
    "Etag", "If-None-Match", "User-Agent", "X-Content-Type-Options",
})


class Found:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str, str], set[str]] = {}
        self.consolidate: list[dict[str, str]] = []

    def add(self, component: str, kind: str, name: str, where: str) -> None:
        self.items.setdefault((component, kind, name), set()).add(where)

    def scatter(self, component: str, surface: str, places: list[str], why: str) -> None:
        self.consolidate.append({"component": component, "surface": surface,
                                 "places": sorted(set(places)), "why": why})


def canon_header(name: str) -> str:
    """Go's canonical header form (textproto.CanonicalMIMEHeaderKey)."""
    if "*" in name or "_" in name or "." in name:
        return name
    return "-".join(p[:1].upper() + p[1:].lower() for p in name.split("-"))


def code_lines(path: Path):
    """(line number, text) for each line that is not a whole-line comment.
    Python docstrings count as code: the markers they name are named again
    in code, and a docstring-only name is reported, not hidden."""
    for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        yield n, line


# --- Machine ----------------------------------------------------------------

MARKER_TOKEN = re.compile(r"(?<![\w./-])scaffold-([a-z][a-z0-9]*(?:-[a-z0-9]+)*)")
LINT_FORM = re.compile(r"scaffold-lint:\\?s?\*?\s*([a-z][a-z-]*[a-z])")
ALTERNATION = re.compile(r"(scaffold-[a-z][a-z0-9-]*)\(\?:([-a-z0-9|]+)\)\?")
# Tokens a renderer uses that are not markers: names of files, a command's
# own option, and the probe paths of the route check.
NOT_MARKERS = frozenset({"server", "dir"})


def machine_markers(root: Path, f: Found) -> None:
    for rel in MACHINE_FILES:
        p = root / rel
        if not p.is_file():
            f.scatter("machine", "marker", [rel], "a listed renderer is missing")
            continue
        for n, line in code_lines(p):
            where = f"{rel}:{n}"
            for m in ALTERNATION.finditer(line):
                for alt in m.group(2).split("|"):
                    if alt.startswith("-") and len(alt) > 1:
                        f.add("machine", "marker", f"{m.group(1)}{alt}", where)
            for m in MARKER_TOKEN.finditer(line):
                name = m.group(1)
                if name in NOT_MARKERS:
                    continue
                if name == "lint":
                    continue
                f.add("machine", "marker", f"scaffold-{name}", where)
            for m in LINT_FORM.finditer(line):
                f.add("machine", "marker", f"scaffold-lint: {m.group(1)}", where)
    # A marker matched outside the listed files would escape the list above.
    pat = re.compile(r"#(?:\[\[:space:\]\]\*|\\s\*|\s)\(?scaffold-")
    unlisted = []
    for d in ("docker", "scripts/server"):
        for p in sorted((root / d).rglob("*")):
            rel = p.relative_to(root).as_posix()
            if not p.is_file() or "/tests/" in rel or rel in MACHINE_FILES:
                continue
            if p.suffix not in (".sh", ".py", "") or p.name.startswith("test"):
                continue
            if any(pat.search(line) for _, line in code_lines(p)):
                unlisted.append(rel)
    places = list(MACHINE_FILES)
    f.scatter("machine", "marker", places,
              "markers are matched by separate parsers in awk, bash and Python across "
              f"{len(MACHINE_FILES)} files, with no registry of marker names; the extractor "
              "finds them by token, so a marker whose name is built at run time would escape it")
    if unlisted:
        f.scatter("machine", "marker", unlisted,
                  "these files match a scaffold- marker but are not in the extractor's list")


MANIFEST_WRITE = re.compile(r"(?:[\"']|\\n)@([a-z][a-z-]*)(?=\\t|[\"'])")


def machine_manifest(root: Path, f: Found) -> None:
    places = []
    for rel in ("docker/render-app-roles.sh", "docker/render-caddy-routes.sh",
                "scripts/server/backbarproxy.py"):
        p = root / rel
        for n, line in code_lines(p):
            for m in MANIFEST_WRITE.finditer(line):
                f.add("machine", "manifest-line", f"@{m.group(1)}", f"{rel}:{n}")
                places.append(rel)
    f.scatter("machine", "manifest-line", places,
              "the manifest is written by two renderers (render-app-roles.sh for snippets, "
              "backbarproxy.py for backbar.yaml) with no shared list of line keywords")


def machine_generated(root: Path, f: Found) -> None:
    sh = re.compile(r"\$\{?out_dir\}?/([A-Za-z0-9._-]+\.(?:caddy|yml|tsv|conf))")
    lit = re.compile(r"\.generated/caddy/([A-Za-z0-9._-]+\.(?:caddy|yml|tsv|conf))")
    tup = re.compile(r"for f in \(([^)]*)\)")
    places = []
    for rel in MACHINE_FILES:
        p = root / rel
        for n, line in code_lines(p):
            for rx in (sh, lit):
                for m in rx.finditer(line):
                    f.add("machine", "generated-file", f".generated/caddy/{m.group(1)}", f"{rel}:{n}")
                    places.append(rel)
            m = tup.search(line)
            if m and "out_dir" in line:
                for name in re.findall(r"\"([A-Za-z0-9._-]+)\"", m.group(1)):
                    f.add("machine", "generated-file", f".generated/caddy/{name}", f"{rel}:{n}")
                    places.append(rel)
    f.scatter("machine", "generated-file", places + ["docker/render-caddy-routes.sh:gw_dir"],
              "each renderer names its own outputs, and a second gateway's files go to "
              ".generated/caddy/<gateway>/, a path built at run time that no list names")


IMPORT_ALT = re.compile(r"import(?:\[\[:space:\]\]\+|\\s\+| +)\(([a-z_|]+)\)")
IMPORT_ONE = re.compile(r"import(?:\[\[:space:\]\]\+| +)([a-z][a-z_]+)(?=\(|\[|/|\"|\s|$)")
# In Python, only an import inside a string is a Caddy import.
IMPORT_PY = re.compile(r"[\"'](?:\\t|\s)*import (?:[\"'] \+ \()?([a-z][a-z_]+)")
IMPORT_PY_ELSE = re.compile(r"import [\"'] \+ \([\"'][a-z_]+[\"'] if \w+ else [\"']([a-z_]+)[\"']\)")


def machine_snippets(root: Path, f: Found) -> None:
    places = []
    for rel in ("docker/render-caddy-routes.sh", "docker/render-app-roles.sh",
                "scripts/server/backbarproxy.py"):
        p = root / rel
        for n, line in code_lines(p):
            hits = []
            for m in IMPORT_ALT.finditer(line):
                hits += m.group(1).split("|")
            for m in (IMPORT_PY if rel.endswith(".py") else IMPORT_ONE).finditer(line):
                hits.append(m.group(1))
            if rel.endswith(".py"):
                for m in re.finditer(r"import [\"'] \+ \([\"']([a-z_]+)[\"']", line):
                    hits.append(m.group(1))
                for m in IMPORT_PY_ELSE.finditer(line):
                    hits.append(m.group(1))
            for h in hits:
                if h and h not in ("a", "of", "the", "it", "one"):
                    f.add("machine", "snippet", h, f"{rel}:{n}")
                    places.append(rel)
    f.scatter("machine", "snippet", places,
              "the guard and helper snippet names the renderers accept are written out "
              "separately in several regular expressions, which do not agree with one another")


def machine_networks(root: Path, f: Found) -> None:
    links = root / "docker/render-app-links.py"
    text = links.read_text()
    for var, fmt in (("APP_SUFFIXES", "<app>_{}"), ("SCAFFOLD_NETS", "{}")):
        m = re.search(rf"^{var} = \(([^)]*)\)", text, re.M)
        if m:
            for s in re.findall(r"\"([a-z_]+)\"", m.group(1)):
                f.add("machine", "network", fmt.format(s), "docker/render-app-links.py")
    m = re.search(r"^PREFIX = \"([a-z_]+)\"", text, re.M)
    if m:
        f.add("machine", "network", f"{m.group(1)}<a>_<b>", "docker/render-app-links.py")
    places = ["docker/render-app-links.py"]
    shp = re.compile(r"%s_([a-z]+):?")
    pyf = re.compile(r"f\"\s*-?\s*\{(?:app|copy)\}_([a-z]+):?\"")
    for rel in ("docker/render-caddy-routes.sh", "docker/render-egress.py"):
        for n, line in code_lines(root / rel):
            if rel.endswith(".sh") and "printf" not in line:
                continue
            for m in (shp if rel.endswith(".sh") else pyf).finditer(line):
                f.add("machine", "network", f"<app>_{m.group(1)}", f"{rel}:{n}")
                places.append(rel)
    places.append("scripts/server/render-backbar-compose.py")
    f.scatter("machine", "network", places,
              "network names are built in four renderers; render-app-links.py keeps the "
              "only list (APP_SUFFIXES, SCAFFOLD_NETS), and the others build names by hand, "
              "render-backbar-compose.py through variables the extractor does not read")


# --- Interlock --------------------------------------------------------------

def go_files(root: Path, sub: str):
    for p in sorted((root / sub).rglob("*.go")):
        if p.name.endswith("_test.go"):
            continue
        yield p


GETTER = re.compile(r"\bget(?:env|bool|int|dur|rate|hexkey)\(\"([A-Z][A-Z0-9_]*)\"")
OSENV = re.compile(r"os\.(?:Getenv|LookupEnv)\(\"([A-Z][A-Z0-9_]*)\"\)")
RATE_ROW = re.compile(r"\{\"([A-Z][A-Z0-9_]*)\", &c\.")
RETIRED_ROW = re.compile(r"\{\"([A-Z][A-Z0-9_]*)\", \"[A-Z][A-Z0-9_]* is no longer read")
DYNAMIC = re.compile(r"func (\w+Env)\(\w+ string\) string \{\s*return (?:\"([A-Z_]+)\" \+|(\w+Env)\(\w+\) \+ \"([A-Z_]+)\")")


def interlock_settings(root: Path, f: Found) -> None:
    cfg = root / "internal/config"
    dyn = {}
    for p in go_files(root, "internal/config"):
        rel = p.relative_to(root).as_posix()
        text = p.read_text()
        for m in DYNAMIC.finditer(text):
            fn, prefix, base, suffix = m.groups()
            dyn[fn] = (prefix, base, suffix, rel)
        for n, line in code_lines(p):
            where = f"{rel}:{n}"
            for rx in (GETTER, OSENV, RATE_ROW):
                for m in rx.finditer(line):
                    f.add("interlock", "setting", m.group(1), where)
            for m in RETIRED_ROW.finditer(line):
                f.add("interlock", "setting-retired", m.group(1), where)
        # A list of names read only to refuse them.
        for m in re.finditer(r"var (\w*[Rr]etired\w*) = \[\]string\{([^}]*)\}", text):
            line_no = text[:m.start()].count("\n") + 1
            for name in re.findall(r"\"([A-Z][A-Z0-9_]*)\"", m.group(2)):
                f.add("interlock", "setting-retired", name, f"{rel}:{line_no}")
    placeholder = {"FeedTokenEnv": "<GROUP>", "MemberReaderTokenEnv": "<APP>"}
    for fn, (prefix, base, suffix, rel) in sorted(dyn.items()):
        if prefix:
            f.add("interlock", "setting", f"{prefix}{placeholder.get(fn, '<NAME>')}", rel)
    for fn, (prefix, base, suffix, rel) in sorted(dyn.items()):
        if base and base in dyn and dyn[base][0]:
            f.add("interlock", "setting",
                  f"{dyn[base][0]}{placeholder.get(base, '<NAME>')}{suffix}", rel)
    # Settings read outside internal/config.
    outside = []
    for p in sorted(root.glob("*.go")) + list(go_files(root, "internal/server")):
        if p.name.endswith("_test.go"):
            continue
        rel = p.relative_to(root).as_posix()
        for n, line in code_lines(p):
            if re.search(r"os\.(?:Getenv|LookupEnv)\b|\bgetenv\(\"", line):
                outside.append(f"{rel}:{n}")
                for m in OSENV.finditer(line):
                    f.add("interlock", "setting", m.group(1), f"{rel}:{n}")
                # A getenv function handed in as a parameter (the -seed command).
                for m in re.finditer(r"\bgetenv\(\"([A-Z][A-Z0-9_]*)\"\)", line):
                    f.add("interlock", "setting", m.group(1), f"{rel}:{n}")
    f.scatter("interlock", "setting", [str(cfg.relative_to(root))] + outside,
              "settings are read in internal/config through several helper functions, tables and "
              "name-building functions, and also outside it, at the places listed; cmd/ is not read")


ROUTE = re.compile(r"\bmux\.Handle(?:Func)?\((\"[^\"]*\"(?:\s*\+\s*\w+)?(?:\s*\+\s*\"[^\"]*\")?|\w+)")
CONST_STR = re.compile(r"\b(\w+)\s*=\s*\"(/[^\"]*)\"")


def interlock_routes(root: Path, f: Found) -> None:
    consts = {}
    files = list(go_files(root, "internal")) + [p for p in sorted(root.glob("*.go"))
                                                 if not p.name.endswith("_test.go")]
    for p in files:
        for m in CONST_STR.finditer(p.read_text()):
            consts.setdefault(m.group(1), m.group(2))
    places = []
    for p in files:
        rel = p.relative_to(root).as_posix()
        for n, line in code_lines(p):
            m = ROUTE.search(line)
            if not m:
                continue
            expr = m.group(1)
            parts = [s.strip() for s in expr.split("+")]
            out = ""
            ok = True
            for s in parts:
                if s.startswith('"'):
                    out += s.strip('"')
                elif s in consts:
                    out += consts[s]
                else:
                    ok = False
            if not ok:
                f.scatter("interlock", "route", [f"{rel}:{n}"],
                          f"a route is registered from an expression the extractor cannot resolve: {expr}")
                continue
            if " " not in out:
                out = "ANY " + out
            f.add("interlock", "route", out, f"{rel}:{n}")
            places.append(rel)
    f.scatter("interlock", "route", places,
              f"routes are registered in {len(set(places))} files, on the sign-in mux, the admin "
              "mux, the members listener and the demonstration build's own; cmd/ is not read")


def interlock_manifest(root: Path, f: Found) -> None:
    p = root / "internal/roles/manifest.go"
    rel = p.relative_to(root).as_posix()
    for n, line in code_lines(p):
        for m in re.finditer(r"\"(@[a-z][a-z-]*)\"", line):
            f.add("interlock", "manifest-line", m.group(1), f"{rel}:{n}")


HDR_OP = re.compile(r"(?:Header\(\)|Header|\bh)\.(Set|Add|Del|Get|Values)\((\"[A-Za-z0-9-]+\"|\w+)")
HDR_MAP = re.compile(r"(?:Header\(\)|\bh)\[(\"[A-Za-z0-9-]+\"|\w+)\]\s*=")
HDR_CONST = re.compile(r"\b(\w*[hH]eader\w*)\s*=\s*\"([A-Za-z0-9-]+)\"")
HDR_BLANK = re.compile(r"blankIdentity\(w,\s*([^)]*)\)")
HDR_LIST = re.compile(r"\[\]string\{((?:\"[A-Z][A-Za-z0-9-]*\",?\s*)+)\}")


def interlock_headers(root: Path, f: Found) -> None:
    consts = {}
    files = list(go_files(root, "internal"))
    for p in files:
        for m in HDR_CONST.finditer(p.read_text()):
            consts.setdefault(m.group(1), m.group(2))
    unresolved = []
    loop = re.compile(r"for _, (\w+) := range \[\]string\{")
    for p in files:
        rel = p.relative_to(root).as_posix()
        loop_vars: set[str] = set()
        func = ""
        for n, line in code_lines(p):
            where = f"{rel}:{n}"
            fm = re.match(r"^func (?:\([^)]*\) )?(\w+)\(", line)
            if fm:
                func = fm.group(1)
            m = loop.search(line)
            if m:
                loop_vars = {m.group(1)}
            elif re.match(r"^\s*\}\s*$", line):
                loop_vars = set()
            names = []
            for m in HDR_OP.finditer(line):
                names.append(m.group(2))
            for m in HDR_MAP.finditer(line):
                names.append(m.group(1))
            for m in HDR_BLANK.finditer(line):
                names += [s.strip() for s in m.group(1).split(",")]
            if "Header" in line or "range" in line:
                for m in HDR_LIST.finditer(line):
                    names += re.findall(r"\"[^\"]+\"", m.group(1))
            for nm in names:
                if nm.startswith('"'):
                    h = nm.strip('"')
                elif nm in consts:
                    h = consts[nm]
                elif nm in loop_vars or func == "blankIdentity":
                    # blankIdentity's names are read at each call (HDR_BLANK).
                    continue
                else:
                    unresolved.append(f"{where} ({nm})")
                    continue
                h = canon_header(h)
                if h in HTTP_MECHANICS:
                    continue
                f.add("interlock", "header", h, where)
    if unresolved:
        f.scatter("interlock", "header", unresolved,
                  "headers set or read through a variable the extractor cannot resolve")
    f.scatter("interlock", "header", ["internal/server"],
              "header names are string literals scattered across internal/server, with a few "
              "constants in app_roles.go, signed_identity.go and verify.go; there is no table")
    cat = root / "deploy/auth.caddy"
    rx = re.compile(r"^\s*(?:header_up|request_header|header|copy_headers)\s+([+-]?)([A-Za-z0-9*_.-]+)")
    for n, line in code_lines(cat):
        m = rx.match(line)
        if m:
            f.add("interlock", "header", canon_header(m.group(2)), f"deploy/auth.caddy:{n}")


def interlock_snippets(root: Path, f: Found) -> None:
    cat = root / "deploy/auth.caddy"
    for n, line in enumerate(cat.read_text().splitlines(), 1):
        m = re.match(r"^\(([a-z_][a-z0-9_]*)\)\s*\{", line)
        if m:
            f.add("interlock", "snippet", m.group(1), f"deploy/auth.caddy:{n}")


def interlock_cookies(root: Path, f: Found) -> None:
    rx = re.compile(r"\b\w*Cookie\w*\s*=\s*\"([A-Za-z0-9_-]+)\"")
    for p in go_files(root, "internal"):
        rel = p.relative_to(root).as_posix()
        for n, line in code_lines(p):
            for m in rx.finditer(line):
                f.add("interlock", "cookie", m.group(1), f"{rel}:{n}")


def extract(machine: Path, interlock: Path) -> Found:
    f = Found()
    machine_markers(machine, f)
    machine_manifest(machine, f)
    machine_generated(machine, f)
    machine_snippets(machine, f)
    machine_networks(machine, f)
    interlock_settings(interlock, f)
    interlock_routes(interlock, f)
    interlock_manifest(interlock, f)
    interlock_headers(interlock, f)
    interlock_snippets(interlock, f)
    interlock_cookies(interlock, f)
    return f


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--machine", type=Path, default=MACHINE_DEFAULT)
    ap.add_argument("--interlock", type=Path, required=True)
    ap.add_argument("--format", choices=("tsv", "json"), default="tsv")
    a = ap.parse_args(argv)
    for name, p in (("machine", a.machine), ("interlock", a.interlock)):
        if not p.is_dir():
            print(f"extract: {name} is not a directory: {p}", file=sys.stderr)
            return 2
    if not (a.interlock / "internal/config").is_dir():
        print(f"extract: {a.interlock} is not an Interlock checkout (no internal/config)", file=sys.stderr)
        return 2
    f = extract(a.machine.resolve(), a.interlock.resolve())
    rows = [{"component": c, "kind": k, "name": n, "where": sorted(w)}
            for (c, k, n), w in sorted(f.items.items())]
    if a.format == "json":
        json.dump({"items": rows, "consolidate": f.consolidate}, sys.stdout, indent=1)
        sys.stdout.write("\n")
    else:
        for r in rows:
            print(f"{r['component']}\t{r['kind']}\t{r['name']}\t{r['where'][0]}")
        for c in f.consolidate:
            print(f"# consolidate\t{c['component']}\t{c['surface']}\t{c['why']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
