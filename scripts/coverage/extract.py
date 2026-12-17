#!/usr/bin/env python3
"""List the platform's mechanisms from the code, and fail closed on any it
cannot account for.

    python3 scripts/coverage/extract.py --interlock PATH [--machine PATH]
                                        [--format tsv|json]

The coverage table (spec/backbar-yaml/v1/coverage.tsv) has one row for each
mechanism a server or an app meets. This script finds them in the code, so
that check.py can compare the two in both directions. It reads files only,
apart from running Go on Interlock's source: no network and no git, and the
same trees always give the same output.

Interlock is read by goscan (scripts/coverage/goscan), which parses and
type-checks every package, cmd/ and the root included, and reports each
setting, route, header, cookie and manifest keyword, and each argument it
cannot follow. The Caddy catalogue (deploy/auth.caddy) is read line by line.

Machine is read in four ways:
  marker          every "scaffold-..." token in the repository, outside the
                  docs and the spec, must be in the marker registry
                  (spec/backbar-yaml/v1/markers.tsv); the registry's markers
                  are the items
  manifest-line   every quoted "@keyword" followed by a tab is a line a
                  renderer writes; one followed by a quote or a space must be
                  a keyword already known, or it is a problem
  generated-file  the Python renderers are parsed with ast, and every file
                  name joined to the output folder is an item; in the shell
                  renderers, every $out_dir/<name>
  snippet,        the names the renderers accept after import, and the
  network         network names they build

A problem is anything the script saw but could not resolve. check.py fails
on every problem that no dynamic row names by file and line. The tripwire,
a plain token search over every source file, turns any line the parsers did
not account for into a problem too, so a form the parsers miss still fails.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
MACHINE_DEFAULT = HERE.parent.parent.parent
REGISTRY = "spec/backbar-yaml/v1/markers.tsv"

# Folders of prose, and the spec, whose scaffold- tokens describe markers
# rather than read them.
MARKER_SKIP_DIRS = {".git", "docs", "design-docs", "upgrading.d", "spec"}

# The renderers and checkers whose output files, snippet names and networks
# are read. Markers and manifest lines are read from the whole repository.
RENDERERS = (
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
CODE_SUFFIXES = (".sh", ".py", ".j2", ".yml", ".yaml", ".tsv", ".caddy", ".go", ".json", ".toml", ".cfg", "")


class Found:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str, str], set[str]] = {}
        self.problems: list[dict[str, str]] = []
        self.consolidate: list[dict[str, str]] = []

    def add(self, component: str, kind: str, name: str, where: str) -> None:
        self.items.setdefault((component, kind, name), set()).add(where)

    def problem(self, component: str, kind: str, where: str, what: str) -> None:
        p = {"component": component, "kind": kind, "where": where, "what": what}
        if p not in self.problems:
            self.problems.append(p)

    def scatter(self, component: str, surface: str, why: str) -> None:
        self.consolidate.append({"component": component, "surface": surface, "why": why})


def code_lines(path: Path):
    """(line number, text) for each line that is not a whole-line comment."""
    try:
        text = path.read_text()
    except (UnicodeDecodeError, OSError):
        return
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        yield n, line


def walk(root: Path, skip: set[str]):
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in skip and not d.startswith(".") and d != "node_modules")
        for fn in sorted(fns):
            p = Path(dp) / fn
            if p.is_symlink() or not p.is_file():
                continue
            yield p


# --- Machine: markers --------------------------------------------------------

MARKER_TOKEN = re.compile(r"(?<![\w.-])scaffold-[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
# scaffold-lint's forms, as written in a snippet ("scaffold-lint: public") or
# in a parser's pattern ("scaffold-lint:\s*pool-exception").
LINT_FORM = re.compile(r"scaffold-lint(?::|\\?\s|\[\[:space:\]\])(?:\\s\*|\[\[:space:\]\]\*|\s|\\\\s\*)*([a-z][a-z-]*[a-z])")


def read_registry(root: Path) -> dict[str, dict[str, str]]:
    reg = {}
    path = root / REGISTRY
    if not path.is_file():
        return reg
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        if f[0] == "name":
            continue
        reg[f[0]] = {"kind": f[1] if len(f) > 1 else "", "note": f[2] if len(f) > 2 else "", "line": str(n)}
    return reg


def machine_markers(root: Path, f: Found) -> None:
    reg = read_registry(root)
    if not reg:
        f.problem("machine", "marker", REGISTRY, "the marker registry is missing or empty")
    seen: dict[str, list[str]] = {}
    for p in walk(root, MARKER_SKIP_DIRS):
        rel = p.relative_to(root).as_posix()
        if p.suffix == ".md" or rel == REGISTRY:
            continue
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        if "scaffold-" not in text:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for m in MARKER_TOKEN.finditer(line):
                tok = m.group(0)
                if tok == "scaffold-lint":
                    lm = LINT_FORM.match(line, m.start())
                    if lm:
                        tok = f"scaffold-lint: {lm.group(1)}"
                seen.setdefault(tok, []).append(f"{rel}:{n}")
    for tok, places in sorted(seen.items()):
        entry = reg.get(tok)
        if entry is None:
            f.problem("machine", "marker", places[0],
                      f"\"{tok}\" is not in the marker registry ({REGISTRY}); "
                      f"{len(places)} place(s), first at {places[0]}")
            continue
        if entry["kind"] == "marker":
            for w in places:
                f.add("machine", "marker", tok, w)
    for name, entry in sorted(reg.items()):
        if entry["kind"] not in ("marker", "other"):
            f.problem("machine", "marker", f"{REGISTRY}:{entry['line']}",
                      f"registry entry \"{name}\" has kind \"{entry['kind']}\", not marker or other")
        if name not in seen:
            f.problem("machine", "marker", f"{REGISTRY}:{entry['line']}",
                      f"registry entry \"{name}\" is not in the code any more")
    f.scatter("machine", "marker",
              "markers are matched by separate parsers in awk, bash, Python and Ansible; the "
              "registry is the only list, and every scaffold- token must be in it")


# --- Machine: manifest lines -------------------------------------------------

MANIFEST_HIT = re.compile(r"(?:[\"']|\\n|\$1 == \")@([a-z][a-z0-9-]*)(\\t|\t| |[\"'])")


def machine_manifest(root: Path, f: Found, known: set[str]) -> None:
    written: dict[str, list[str]] = {}
    other: list[tuple[str, str]] = []
    for d in ("docker", "scripts", "ansible", "deployd", "backup"):
        for p in walk(root / d, {"tests", "fixtures", "coverage", "testdata"}):
            if p.name.startswith("test") or p.suffix not in (".sh", ".py", ".j2", ""):
                continue
            rel = p.relative_to(root).as_posix()
            for n, line in code_lines(p):
                for m in MANIFEST_HIT.finditer(line):
                    kw, after = "@" + m.group(1), m.group(2)
                    if after in ("\\t", "\t"):
                        written.setdefault(kw, []).append(f"{rel}:{n}")
                    else:
                        other.append((kw, f"{rel}:{n}"))
    for kw, places in written.items():
        for w in places:
            f.add("machine", "manifest-line", kw, w)
    for kw, where in other:
        if kw in written or kw in known:
            f.add("machine", "manifest-line", kw, where)
        else:
            f.problem("machine", "manifest-line", where,
                      f"\"{kw}\" looks like a manifest keyword, and no renderer writes it and Interlock does not parse it")
    f.scatter("machine", "manifest-line",
              "the manifest is written by render-app-roles.sh and backbarproxy.py and read by "
              "check-routes.sh and check-card-roles.sh, with no shared list of keywords")


# --- Machine: generated files ------------------------------------------------

OUT_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*\.(?:caddy|yml|yaml|tsv|conf|json)$")


def _outdirish(node: ast.AST) -> bool:
    """A name or attribute that is the output folder, or a string that names
    .generated."""
    if isinstance(node, ast.Name):
        return node.id in ("out_dir", "outdir", "gen_dir", "generated", "OUT_DIR")
    if isinstance(node, ast.Attribute):
        return _outdirish(ast.Name(id=node.attr))
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return ".generated" in node.value
    if isinstance(node, ast.Call):
        return any(_outdirish(a) for a in node.args)
    if isinstance(node, ast.BinOp):
        return _outdirish(node.left)
    return False


def _strings(node: ast.AST, env: dict[str, list[str]]) -> list[str] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    return None


def python_outputs(path: Path, rel: str, f: Found) -> None:
    tree = ast.parse(path.read_text(), filename=rel)
    parents = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            parents[ch] = node

    # Loop variables over literal tuples: for f in ("a.yml", "b.tsv").
    def loop_env(node: ast.AST) -> dict[str, list[str]]:
        env: dict[str, list[str]] = {}
        cur = node
        while cur in parents:
            cur = parents[cur]
            loops = [cur] if isinstance(cur, ast.For) else \
                list(cur.generators) if isinstance(cur, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)) else []
            for lp in loops:
                if isinstance(lp.target, ast.Name) and isinstance(lp.iter, (ast.Tuple, ast.List)):
                    vals = [e.value for e in lp.iter.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                    if len(vals) == len(lp.iter.elts):
                        env.setdefault(lp.target.id, vals)
        return env

    def enclosing(node: ast.AST):
        cur = node
        while cur in parents:
            cur = parents[cur]
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return cur
        return None

    forwarders: dict[str, int] = {}

    def joined(node: ast.AST) -> list[ast.AST] | None:
        """The parts joined to the output folder at node, or None."""
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            full = ast.unparse(fn)
            if full in ("os.path.join", "path.join", "Path", "pathlib.Path") and node.args and _outdirish(node.args[0]):
                return node.args[1:]
            # Any other call handed the output folder and then a name, such
            # as write_atomic(out_dir, name, text).
            if len(node.args) >= 2 and _outdirish(node.args[0]) and not _outdirish(node.args[1]):
                return [node.args[1]]
            if name == "joinpath" and isinstance(fn, ast.Attribute) and _outdirish(fn.value):
                return list(node.args)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and _outdirish(node.left):
            return [node.right]
        if isinstance(node, ast.JoinedStr):
            vals = node.values
            for i, v in enumerate(vals):
                if isinstance(v, ast.FormattedValue) and _outdirish(v.value) and i + 1 < len(vals):
                    nxt = vals[i + 1]
                    if isinstance(nxt, ast.Constant) and isinstance(nxt.value, str) and nxt.value.startswith("/"):
                        return [ast.Constant(nxt.value[1:])]
        return None

    for node in ast.walk(tree):
        parts = joined(node)
        if parts is None:
            continue
        where = f"{rel}:{node.lineno}"
        env = loop_env(node)
        for part in parts:
            vals = _strings(part, env)
            if vals is None:
                fn = enclosing(node)
                if fn is not None and isinstance(part, ast.Name) and part.id in [a.arg for a in fn.args.args]:
                    forwarders[fn.name] = [a.arg for a in fn.args.args].index(part.id)
                    continue
                f.problem("machine", "generated-file", where,
                          f"a file joined to the output folder from {ast.unparse(part)!r}, which is not a constant")
                continue
            for v in vals:
                if OUT_NAME.match(v):
                    f.add("machine", "generated-file", f".generated/caddy/{v}", where)
                elif re.fullmatch(r"[a-z][a-z0-9-]*", v) and v != "caddy":
                    f.add("machine", "generated-file", f".generated/caddy/{v}/", where)
                elif v not in ("caddy", ".generated"):
                    f.problem("machine", "generated-file", where, f"a path {v!r} joined to the output folder")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in forwarders:
            i = forwarders[node.func.id]
            where = f"{rel}:{node.lineno}"
            if i < len(node.args):
                arg = node.args[i]
                vals = _strings(arg, loop_env(node))
                if vals is None and isinstance(arg, ast.Call) and ast.unparse(arg.func) == "os.path.join" \
                        and arg.args and isinstance(arg.args[0], ast.Constant) \
                        and re.fullmatch(r"[a-z][a-z0-9-]*", str(arg.args[0].value)):
                    f.add("machine", "generated-file", f".generated/caddy/{arg.args[0].value}/", where)
                    continue
                if vals is None:
                    f.problem("machine", "generated-file", where,
                              f"{node.func.id}() writes a file whose name is not a constant")
                    continue
                for v in vals:
                    if OUT_NAME.match(v):
                        f.add("machine", "generated-file", f".generated/caddy/{v}", where)
    # Every literal under .generated/ must be one of the above.
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            m = re.search(r"\.generated/caddy/([A-Za-z0-9._-]+)", node.value)
            if m and OUT_NAME.match(m.group(1)):
                f.add("machine", "generated-file", f".generated/caddy/{m.group(1)}", f"{rel}:{node.lineno}")


SH_OUT = re.compile(r"\$\{?out_dir\}?/([A-Za-z0-9._${}-]+)")
SH_LIT = re.compile(r"\.generated/caddy/([A-Za-z0-9._-]+)")


def machine_generated(root: Path, f: Found) -> None:
    for rel in RENDERERS:
        p = root / rel
        if not p.is_file():
            f.problem("machine", "generated-file", rel, "a listed renderer is missing")
            continue
        if rel.endswith(".py"):
            python_outputs(p, rel, f)
            continue
        for n, line in code_lines(p):
            where = f"{rel}:{n}"
            for m in SH_OUT.finditer(line):
                name = m.group(1)
                if "$" in name:
                    f.problem("machine", "generated-file", where, f"a file under the output folder named at run time: {name}")
                elif OUT_NAME.match(name):
                    f.add("machine", "generated-file", f".generated/caddy/{name}", where)
            for m in SH_LIT.finditer(line):
                if OUT_NAME.match(m.group(1)):
                    f.add("machine", "generated-file", f".generated/caddy/{m.group(1)}", where)
            if re.search(r"printf '%s/%s' \"\$out_dir\"", line):
                f.problem("machine", "generated-file", where, "a folder under the output folder named at run time")
    f.scatter("machine", "generated-file", "each renderer names its own outputs; there is no list")


# --- Machine: snippets and networks -----------------------------------------

IMPORT_ALT = re.compile(r"import(?:\[\[:space:\]\]\+|\\s\+| +)\(([a-z_|]+)\)")
IMPORT_ONE = re.compile(r"import(?:\[\[:space:\]\]\+| +)([a-z][a-z_]+)(?=\(|\[|/|\"|\s|$)")
IMPORT_PY = re.compile(r"[\"'](?:\\t|\s)*import (?:[\"'] \+ \()?([a-z][a-z_]+)")
IMPORT_PY_ELSE = re.compile(r"import [\"'] \+ \([\"'][a-z_]+[\"'] if \w+ else [\"']([a-z_]+)[\"']\)")


def machine_snippets(root: Path, f: Found) -> None:
    for rel in ("docker/render-caddy-routes.sh", "docker/render-app-roles.sh", "scripts/server/backbarproxy.py"):
        for n, line in code_lines(root / rel):
            hits = []
            for m in IMPORT_ALT.finditer(line):
                hits += m.group(1).split("|")
            for m in (IMPORT_PY if rel.endswith(".py") else IMPORT_ONE).finditer(line):
                hits.append(m.group(1))
            if rel.endswith(".py"):
                hits += IMPORT_PY_ELSE.findall(line)
            for h in hits:
                if h:
                    f.add("machine", "snippet", h, f"{rel}:{n}")
    f.scatter("machine", "snippet",
              "the guard and helper snippet names the renderers accept are written out separately "
              "in several regular expressions, which do not agree with one another")


def machine_networks(root: Path, f: Found) -> None:
    links = root / "docker/render-app-links.py"
    text = links.read_text()
    for var, fmt in (("APP_SUFFIXES", "<app>_{}"), ("SCAFFOLD_NETS", "{}")):
        m = re.search(rf"^{var} = \(([^)]*)\)", text, re.M)
        if not m:
            f.problem("machine", "network", "docker/render-app-links.py", f"{var} is gone")
            continue
        for s in re.findall(r"\"([a-z_]+)\"", m.group(1)):
            f.add("machine", "network", fmt.format(s), "docker/render-app-links.py")
    m = re.search(r"^PREFIX = \"([a-z_]+)\"", text, re.M)
    if m:
        f.add("machine", "network", f"{m.group(1)}<a>_<b>", "docker/render-app-links.py")
    shp = re.compile(r"%s_([a-z]+):?")
    pyf = re.compile(r"f\"\s*-?\s*\{(?:app|copy)\}_([a-z]+):?\"")
    for rel in ("docker/render-caddy-routes.sh", "docker/render-egress.py"):
        for n, line in code_lines(root / rel):
            if rel.endswith(".sh") and "printf" not in line:
                continue
            for m in (shp if rel.endswith(".sh") else pyf).finditer(line):
                f.add("machine", "network", f"<app>_{m.group(1)}", f"{rel}:{n}")
    f.scatter("machine", "network",
              "network names are built in four renderers; render-app-links.py keeps the only list")


# --- Interlock ---------------------------------------------------------------

def run_goscan(interlock: Path) -> dict:
    env = dict(os.environ, GOTOOLCHAIN="local", GOWORK="off", CGO_ENABLED="0")
    r = subprocess.run(["go", "run", ".", str(interlock)], cwd=HERE.parent / "goscan",
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise SystemExit(f"extract: goscan failed: {r.stderr.strip()}")
    return json.loads(r.stdout)


# Tokens that mean a line handles a mechanism. A non-test Go line whose code
# (its strings and comments taken out) has one of them, or whose text has a
# quoted @keyword, must be a line goscan accounted for.
TRIPWIRE_CODE = re.compile(r"Getenv\b|LookupEnv\b|HandleFunc\b|\.Handle\(|\bHeader\(\)|"
                           r"\.Header\.(?:Set|Add|Del|Get|Values)\(|\.Header\[|Header\{|Cookie\{|"
                           r"\bCookie\(|(?<![A-Za-z])SetCookie\(")
TRIPWIRE_TEXT = re.compile(r"[\"`]@[a-z][a-z0-9-]*(?:[\"` ]|\\t|\t)")
GO_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')


def go_code_lines(path: Path):
    """(line number, code with strings and comments blanked, raw line) for
    each line of a Go file; a raw string spanning lines is blanked too."""
    in_raw = False
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        out, i = [], 0
        line = raw
        while i < len(line):
            if in_raw:
                j = line.find("`", i)
                if j < 0:
                    i = len(line)
                    break
                in_raw, i = False, j + 1
                out.append('""')
                continue
            ch = line[i]
            if ch == "`":
                in_raw, i = True, i + 1
                continue
            if line.startswith("//", i):
                break
            if ch in "\"'":
                m = GO_STRING.match(line, i)
                if m:
                    out.append('""')
                    i = m.end()
                    continue
            out.append(ch)
            i += 1
        yield n, "".join(out), raw


def interlock_go(root: Path, f: Found) -> set[str]:
    data = run_goscan(root)
    keywords = set()
    names = {(it["kind"], it["name"]) for it in data["items"]}
    for it in data["items"]:
        if not it["name"]:
            continue  # an empty name in a table, which the code skips; goscan accounted for the line
        head, _, base = it["name"].rpartition(": ")
        if it["kind"] == "cookie" and any(("cookie", (head + ": " if head else "") + pre + base) in names
                                          for pre in ("__Host-", "__Secure-")):
            continue  # the same cookie without TLS, where the prefix is left off
        f.add("interlock", it["kind"], it["name"], f"{it['file']}:{it['line']}")
        if it["kind"] == "manifest-line":
            keywords.add(it["name"])
    for p in data["problems"]:
        kind = p["kind"]
        if kind.startswith("manifest-line?"):
            if kind.split("?", 1)[1] in keywords:
                continue  # a keyword the parser knows, written elsewhere (a test helper)
            kind = "manifest-line"
        f.problem("interlock", kind, f"{p['file']}:{p['line']}", p["what"])
    seen = set(data["seen"])
    for p in walk(root, {"testdata", "vendor"}):
        if p.suffix != ".go" or p.name.endswith("_test.go"):
            continue
        rel = p.relative_to(root).as_posix()
        for n, code, raw in go_code_lines(p):
            if re.match(r"\s*func\b", code):
                continue  # a declaration; its calls are what goscan follows
            hit = TRIPWIRE_CODE.search(code) or TRIPWIRE_TEXT.search(raw)
            if hit and f"{rel}:{n}" not in seen:
                f.problem("interlock", "tripwire", f"{rel}:{n}",
                          f"the line names a mechanism ({hit.group(0)}) that the parser did not account for")
    f.scatter("interlock", "setting", "settings are read through helpers, tables and name-building "
              "functions in internal/config and outside it; goscan follows them")
    f.scatter("interlock", "header", "header names are string literals across internal/server; there is no table")
    return keywords


CATALOGUE_DIRECTIVE = re.compile(r"^\s*(header_up|header_down|request_header|header|copy_headers)\b(.*)$")


def canon_header(name: str) -> str:
    if "*" in name or "_" in name or "." in name:
        return name
    return "-".join(p[:1].upper() + p[1:].lower() for p in name.split("-"))


def interlock_catalogue(root: Path, f: Found) -> None:
    cat = root / "deploy/auth.caddy"
    if not cat.is_file():
        f.problem("interlock", "snippet", "deploy/auth.caddy", "the Caddy catalogue is missing")
        return
    for n, line in enumerate(cat.read_text().splitlines(), 1):
        where = f"deploy/auth.caddy:{n}"
        m = re.match(r"^\(([a-z_][a-z0-9_]*)\)\s*\{", line)
        if m:
            f.add("interlock", "snippet", m.group(1), where)
            continue
        if line.strip().startswith("#"):
            continue
        d = CATALOGUE_DIRECTIVE.match(line)
        if not d:
            continue
        args = d.group(2).split()
        if d.group(1) == "copy_headers":
            names = [a for a in args if a != "{"]
        elif args and args[0] == "{":
            names = []  # a header block; its lines are read one by one
        else:
            names = args[:1]
        if args and args[0].startswith("@"):
            names = args[1:2]  # header @matcher Name value
        if not names:
            if args and args[0] != "{":
                f.problem("interlock", "header", where, "a header directive the catalogue reader cannot parse")
            continue
        for a in names:
            a = a.lstrip("+-?>")
            if not re.fullmatch(r"[A-Za-z0-9*_.-]+", a):
                f.problem("interlock", "header", where, f"a header name the catalogue reader cannot parse: {a}")
                continue
            f.add("interlock", "header", canon_header(a), where)


def extract(machine: Path, interlock: Path) -> Found:
    f = Found()
    keywords = interlock_go(interlock, f)
    interlock_catalogue(interlock, f)
    machine_markers(machine, f)
    machine_manifest(machine, f, keywords)
    machine_generated(machine, f)
    machine_snippets(machine, f)
    machine_networks(machine, f)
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
    f = extract(a.machine.resolve(), a.interlock.resolve())
    rows = [{"component": c, "kind": k, "name": n, "where": sorted(w)} for (c, k, n), w in sorted(f.items.items())]
    if a.format == "json":
        json.dump({"items": rows, "problems": f.problems, "consolidate": f.consolidate}, sys.stdout, indent=1)
        sys.stdout.write("\n")
    else:
        for r in rows:
            print(f"{r['component']}\t{r['kind']}\t{r['name']}\t{r['where'][0]}")
        for p in f.problems:
            print(f"# problem\t{p['component']}\t{p['kind']}\t{p['where']}\t{p['what']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
