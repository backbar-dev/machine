#!/usr/bin/env python3
"""List the platform's mechanisms from the code and from what the renderers
produce, and fail closed on anything that cannot be accounted for.

    python3 scripts/coverage/extract.py --interlock PATH [--machine PATH]
                                        [--format tsv|json]

The coverage table (spec/backbar-yaml/v1/coverage.tsv) has one row for each
mechanism a server or an app meets; check.py compares the two. No network is
used: Go type-checks Interlock from the checkout, and the renderers run on
fixtures in a temporary folder.

Interlock: forbid outside the home, by identity. goscan
(scripts/coverage/goscan) type-checks every package and reports each use of
a mechanism's own object: os.Getenv, os.LookupEnv, os.Environ, os.ExpandEnv
and syscall.Getenv (setting); any function or method named Handle,
HandleFunc or Handler, interface methods included (route); any value of type
http.Header or textproto.MIMEHeader (header); http.Cookie literals and the
cookie functions of net/http (cookie). A use outside the files homes.tsv
lists for that surface is a problem no row can excuse. Inside a home every
name must be a constant goscan can follow, or it is a problem that only a
dynamic row naming the file and function excuses. A tripwire then searches
every Go line, testdata included, for the mechanism tokens and fails on any
line goscan did not account for.

Machine: check outputs, not code paths. The fixture servers
(docker/tests/fixtures/server-shapes) and a coverage server holding every
valid backbar.yaml example are rendered with Machine's own renderers, and
every generated file, manifest line, snippet import and network they produce
is an item. The code is read as a second net: every scaffold- name must be in
the marker registry (spec/backbar-yaml/v1/markers.tsv), a scaffold- that is
not a whole name may appear only in the marker-pattern files, .generated may
be named only by its listed readers and writers, and the renderers' output
names, manifest keywords, snippet names and app-joined names are read from
the source too.

What no part of this can see is listed in the pull request that added it and
kept honest by GapTest in test_coverage.py.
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

HOMES = "scripts/coverage/homes.tsv"
SHAPES = "docker/tests/fixtures/server-shapes"
EXAMPLES = "spec/backbar-yaml/v1/examples/valid"
# Prose, the spec, the tests and their fixtures: they describe or exercise the
# mechanisms rather than implement them.
CODE_SKIP = {".git", "docs", "design-docs", "upgrading.d", "spec", "tests", "fixtures", "testdata", "molecule",
             "review", "bench", "coverage"}


def read_homes(root: Path) -> dict[str, list[str]]:
    """surface -> the files (or folders, ending in /) where it may live."""
    homes: dict[str, list[str]] = {}
    for line in (root / HOMES).read_text().splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("surface\t"):
            continue
        f = line.split("\t")
        homes.setdefault(f[0], []).append(f[1])
    return homes


def in_home(homes: dict[str, list[str]], surface: str, rel: str) -> bool:
    return any(rel == h or (h.endswith("/") and rel.startswith(h)) for h in homes.get(surface, ()))


def sh_function(path: Path, line: int) -> str:
    """The shell function a line is in, or - at top level."""
    name = "-"
    for n, text in enumerate(path.read_text().splitlines(), 1):
        if n > line:
            break
        m = re.match(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{?\s*$", text)
        if m:
            name = m.group(1)
        elif re.match(r"^\}", text):
            name = "-"
    return name


def py_function(path: Path, line: int) -> str:
    best = "-"
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError:
        return best
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= (node.end_lineno or 0):
            best = node.name
    return best


def at_function(root: Path, rel: str, line: int) -> str:
    """rel#function: where a dynamic row points, which survives unrelated edits."""
    p = root / rel
    fn = py_function(p, line) if rel.endswith(".py") else sh_function(p, line)
    return f"{rel}#{fn}"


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
                        other.append((kw, f"{rel}:{n}", at_function(root, rel, n)))
    for kw, places in written.items():
        for w in places:
            f.add("machine", "manifest-line", kw, w)
    for kw, where, fn in other:
        if kw in written or kw in known:
            f.add("machine", "manifest-line", kw, where)
        else:
            f.problem("machine", "manifest-line", fn,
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


def machine_generated(root: Path, f: Found, homes: dict[str, list[str]]) -> None:
    for rel in homes.get("renderer", ()):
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
                    f.problem("machine", "generated-file", at_function(root, rel, n),
                              f"a file under the output folder named at run time: {name}")
                elif OUT_NAME.match(name):
                    f.add("machine", "generated-file", f".generated/caddy/{name}", where)
            for m in SH_LIT.finditer(line):
                if OUT_NAME.match(m.group(1)):
                    f.add("machine", "generated-file", f".generated/caddy/{m.group(1)}", where)
            if re.search(r"printf '%s/%s' \"\$out_dir\"", line):
                f.problem("machine", "generated-file", at_function(root, rel, n),
                          "a folder under the output folder named at run time")
    f.scatter("machine", "generated-file", "each renderer names its own outputs; there is no list")


# --- Machine: snippets and networks -----------------------------------------

IMPORT_ALT = re.compile(r"import(?:\[\[:space:\]\]\+|\\s\+| +)\(([a-z0-9_|]+)\)")
IMPORT_ONE = re.compile(r"import(?:\[\[:space:\]\]\+| +)([a-z][a-z0-9_]+)(?![a-z0-9_])")
IMPORT_PY = re.compile(r"[\"'](?:\\t|\s)*import (?:[\"'] \+ \()?([a-z][a-z0-9_]+)")
IMPORT_PY_ELSE = re.compile(r"import [\"'] \+ \([\"'][a-z0-9_]+[\"'] if \w+ else [\"']([a-z0-9_]+)[\"']\)")
# An awk test on the imported name: imported ~ /^auth_gate(_labeled|_alt)?$/.
IMPORT_AWK = re.compile(r"imported\s*!?~\s*/\^([a-z][a-z0-9_]*)(?:\(([a-z0-9_|]+)\)(\?)?)?\$?/")


def machine_snippets(root: Path, f: Found, homes: dict[str, list[str]]) -> None:
    for rel in homes.get("snippet", ()):
        for n, line in code_lines(root / rel):
            hits = []
            for m in IMPORT_ALT.finditer(line):
                hits += m.group(1).split("|")
            for m in (IMPORT_PY if rel.endswith(".py") else IMPORT_ONE).finditer(line):
                hits.append(m.group(1))
            if rel.endswith(".py"):
                hits += IMPORT_PY_ELSE.findall(line)
            for m in IMPORT_AWK.finditer(line):
                if not m.group(2) or m.group(3):
                    hits.append(m.group(1))
                hits += [m.group(1) + alt for alt in (m.group(2) or "").split("|") if alt]
            for h in hits:
                if h:
                    f.add("machine", "snippet", h, f"{rel}:{n}")
    f.scatter("machine", "snippet",
              "the guard and helper snippet names the renderers accept are written out separately "
              "in several regular expressions, which do not agree with one another")


def machine_networks(root: Path, f: Found, homes: dict[str, list[str]]) -> None:
    links = "docker/render-app-links.py"
    for rel, var, prefix in (("scripts/server/backbarlib.py", "NETWORK_SUFFIXES", "<app>"),
                             (links, "SCAFFOLD_NETS", "")):
        tree = ast.parse((root / rel).read_text())
        values = [node.value for node in tree.body if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == var for t in node.targets)]
        if (len(values) != 1 or not isinstance(values[0], ast.Tuple) or not values[0].elts
                or not all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in values[0].elts)):
            f.problem("machine", "network", rel, f"{var} must be one literal tuple of names")
            continue
        for e in values[0].elts:
            f.add("machine", "network", prefix + e.value, f"{rel}:{e.lineno}")
    text = (root / links).read_text()
    m = re.search(r"^PREFIX = \"([a-z_]+)\"", text, re.M)
    if m:
        f.add("machine", "network", f"{m.group(1)}<a>_<b>", "docker/render-app-links.py")
    # Every name joined to an app's folder name, anywhere in Machine's code,
    # is a network unless homes.tsv lists it as another kind of name.
    joined = re.compile(r"(?:\$\{(?:app|copy)\}|\{(?:app|copy)\}|\$(?:app|copy)\b|\"\$(?:app|copy)\"|%s)_([a-z][a-z0-9]*)")
    other = set(homes.get("other-name", ()))
    for p in walk(root, CODE_SKIP):
        if p.suffix == ".md":
            continue
        rel = p.relative_to(root).as_posix()
        for n, line in code_lines(p):
            for m in joined.finditer(line):
                name = f"<app>_{m.group(1)}"
                if name not in other:
                    f.add("machine", "network", name, f"{rel}:{n}")
    f.scatter("machine", "network",
              "the renderers share backbarlib.py's suffixes for app networks")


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
TRIPWIRE_CODE = re.compile(r"Getenv\b|LookupEnv\b|\bEnviron\b|ExpandEnv\b|HandleFunc\b|\.Handler\(|\.Handle\(|\bHeader\(\)|"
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


def interlock_go(root: Path, f: Found, homes: dict[str, list[str]]) -> set[str]:
    data = run_goscan(root)
    # Forbid by identity: a use of a mechanism's own object outside its home
    # fails, whatever form the use takes.
    for r in data["refs"]:
        if not in_home(homes, r["surface"], r["file"]):
            f.problem("interlock", "outside-home", f"{r['file']}:{r['line']}",
                      f"{r['what']} is used outside the {r['surface']} home ({HOMES}), in {r['func']}")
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
        f.problem("interlock", kind, f"{p['file']}#{p['func']}", f"{p['what']} (line {p['line']})")
    seen = set(data["seen"])
    # The tripwire reads testdata too, which goscan does not type-check.
    for p in walk(root, {"vendor"}):
        if p.suffix != ".go" or p.name.endswith("_test.go"):
            continue
        rel = p.relative_to(root).as_posix()
        for n, code, raw in go_code_lines(p):
            # A declaration's own name is not a use: func (g *G) SetCookie(.
            code = re.sub(r"^(\s*func\s*(?:\([^)]*\)\s*)?)[A-Za-z_]\w*", r"\1", code)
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
    in_header = in_match = False
    for n, line in enumerate(cat.read_text().splitlines(), 1):
        where = f"deploy/auth.caddy:{n}"
        m = re.match(r"^\(([a-z_][a-z0-9_]*)\)\s*\{", line)
        if m:
            f.add("interlock", "snippet", m.group(1), where)
            continue
        line = re.sub(r"(^|\s)#.*", "", line)
        if not line.strip():
            continue
        if in_header:  # a line of a header block: a name with its value, or an option
            args = line.split()
            if in_match or args == ["match", "{"]:  # which answers the block is for
                in_match = args != ["}"]
                continue
            in_header = args != ["}"]
            if in_header and args and args[0] not in ("defer", "match"):
                line = f"header {line}"
            else:
                continue
        d = CATALOGUE_DIRECTIVE.match(line)
        if not d:
            continue
        args = d.group(2).split()
        if d.group(1) == "header" and args and args[-1] == "{":
            in_header = True
            continue
        if d.group(1) == "copy_headers":
            names = [a for a in args if a != "{"]
        else:
            names = args[:1]
        if args and args[0].startswith("@"):
            names = args[1:2]  # header @matcher Name value
        if not names:
            if args:
                f.problem("interlock", "header", where, "a header directive the catalogue reader cannot parse")
            continue
        for a in names:
            a = a.lstrip("+-?>")
            if not re.fullmatch(r"[A-Za-z0-9*_.-]+", a):
                f.problem("interlock", "header", where, f"a header name the catalogue reader cannot parse: {a}")
                continue
            f.add("interlock", "header", canon_header(a), where)


# --- Machine: literals that must stay at home --------------------------------

SCAFFOLD_ANY = re.compile(r"(?<![\w.-])scaffold-(?![a-z])")


def machine_literals(root: Path, f: Found, homes: dict[str, list[str]]) -> None:
    """A scaffold- that is not a whole marker name (scaffold-{K}, scaffold-$x,
    a pattern such as scaffold-(app|roles)) may appear only in the files that
    match markers by pattern; .generated may be named only by the files listed
    as its readers and writers."""
    for p in walk(root, CODE_SKIP - {"tests", "fixtures", "testdata", "coverage"} | {"docs"}):
        rel = p.relative_to(root).as_posix()
        if p.suffix == ".md" or rel in (REGISTRY, HOMES) or rel.startswith("scripts/coverage/"):
            continue
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        tests = "/tests/" in f"/{rel}" or "/fixtures/" in rel or "/testdata/" in rel or p.name.startswith("test")
        for n, line in enumerate(text.splitlines(), 1):
            if SCAFFOLD_ANY.search(line) and not in_home(homes, "marker-pattern", rel):
                f.problem("machine", "marker", f"{rel}:{n}",
                          "a scaffold- name built at run time or matched by pattern, outside the files homes.tsv "
                          "lists as marker-pattern")
            if ".generated" in line and not tests and not in_home(homes, "generated-reference", rel):
                f.problem("machine", "generated-file", f"{rel}:{n}",
                          "names .generated outside the files homes.tsv lists as its readers and writers")


# --- Machine: what the renderers produce ------------------------------------

def _shape_dirs(root: Path, work: Path) -> list[Path]:
    """The fixture servers, and a coverage server that holds every valid
    backbar.yaml example and a declared link."""
    import shutil
    dirs = []
    for shape in sorted((root / SHAPES).iterdir()):
        if shape.is_dir():
            d = work / shape.name
            shutil.copytree(shape, d, symlinks=False)
            dirs.append(d)
    cov = work / "coverage"
    shutil.copytree(root / SHAPES / "template", cov, symlinks=False)
    (cov / "ansible").mkdir(exist_ok=True)
    (cov / "ansible" / "inventory.yml").write_text("all:\n  vars:\n    provision_data_class: health\n")
    compose = (cov / "docker-compose.yml").read_text()
    # The sign-in service, which a copy granted the directory reads its
    # members from (A10.5); the renderer refuses such a copy without it.
    shutil.copytree(root / SHAPES / "server1" / "apps" / "auth", cov / "apps" / "auth", symlinks=False)
    compose += "  - apps/auth/docker-compose.yml\n"
    for other in ("frontdesk", "wardboard"):
        (cov / "apps" / other).mkdir(parents=True)
        link = "# scaffold-link-from: frontdesk 8080 hooks -- the coverage fixture\n" if other == "wardboard" else ""
        (cov / "apps" / other / "docker-compose.yml").write_text(
            f"{link}services:\n  {other}:\n    image: registry.example/{other}:1\n")
        compose += f"  - apps/{other}/docker-compose.yml\n"
    for ex in sorted((root / EXAMPLES).glob("*.backbar.yaml")):
        name = ex.name[: -len(".backbar.yaml")]
        dec = ex.with_name(f"{name}.backbar-decisions.yaml")
        if not dec.is_file():
            continue
        d = cov / "apps" / name
        d.mkdir(parents=True)
        (d / "backbar.yaml").write_text(ex.read_text())
        (d / "backbar-decisions.yaml").write_text(dec.read_text())
        compose += f"  - apps/{name}/docker-compose.yml\n"
    (cov / "docker-compose.yml").write_text(compose)
    dirs.append(cov)
    return dirs


def machine_outputs(root: Path, f: Found, homes: dict[str, list[str]]) -> None:
    """Render the fixture servers with Machine's renderers and list what comes
    out: a name built by concatenation or an f-string cannot hide here."""
    import tempfile
    import yaml
    with tempfile.TemporaryDirectory() as tmp:
        dirs = _shape_dirs(root, Path(tmp))
        cov = dirs[-1]
        r = subprocess.run([sys.executable, "-I", "-B", str(root / "scripts/server/render-backbar-compose.py"),
                            "--root", str(cov)], capture_output=True, text=True)
        if r.returncode != 0:
            f.problem("machine", "render", f"fixture:{cov.name}", "render-backbar-compose.py failed: " + r.stderr[-300:])
        procs = []
        for d in dirs:
            (d / ".env").write_text("DOMAIN=example.org\n")
            for ex in (d / "apps").glob("*/.env.example"):
                ex.with_name(".env").write_text(ex.read_text())
            procs.append((d, subprocess.Popen(["bash", str(root / "docker/render-caddy-routes.sh"), str(d),
                                               str(d / ".generated/caddy")], stdout=subprocess.PIPE,
                                              stderr=subprocess.STDOUT, text=True, env=dict(os.environ, LC_ALL="C"))))
        for d, pr in procs:
            out, _ = pr.communicate()
            if pr.returncode != 0:
                f.problem("machine", "render", f"fixture:{d.name}", "render-caddy-routes.sh failed: " + out[-300:])
        writers = homes.get("renderer", ())
        for d in dirs:
            apps = sorted((p.name for p in (d / "apps").iterdir() if p.is_dir()), key=len, reverse=True)
            # Snippets a server defines in its own apps/*.caddy are its own.
            # The gateway's catalogue (apps/auth*/auth*.caddy) is the platform's.
            own = {m.group(1) for c in (d / "apps").glob("*/*.caddy") if not c.parent.name.startswith("auth")
                   for m in re.finditer(r"^\(([A-Za-z0-9_-]+)\)", c.read_text(), re.M)}
            gen = d / ".generated" / "caddy"
            if not gen.is_dir():
                continue
            for p in sorted(gen.rglob("*")):
                rel = p.relative_to(gen).as_posix()
                where = f"fixture:{d.name}/.generated/caddy/{rel}"
                top = rel.split("/")[0]
                if p.is_dir() or "/" in rel:
                    name = "<gateway>/" if top in apps and top.startswith("auth") else f"{top}/"
                    f.add("machine", "generated-file", f".generated/caddy/{name}", where)
                else:
                    f.add("machine", "generated-file", f".generated/caddy/{rel}", where)
                if p.is_dir():
                    continue
                text = p.read_text()
                if p.name == "app-roles.tsv":
                    for line in text.splitlines():
                        if line.startswith("@"):
                            f.add("machine", "manifest-line", line.split("\t")[0], where)
                if p.suffix == ".caddy":
                    for m in re.finditer(r"^\s*import\s+([A-Za-z0-9_-]+)", text, re.M):
                        if m.group(1) not in own:
                            f.add("machine", "snippet", m.group(1), where)
                if p.suffix == ".yml":
                    try:
                        doc = yaml.safe_load(text)
                    except yaml.YAMLError:
                        doc = None
                    nets = doc.get("networks") if isinstance(doc, dict) else None
                    for net in (nets if isinstance(nets, dict) else {}):
                        f.add("machine", "network", abstract_network(net, apps), where)
            if not writers:
                f.problem("machine", "generated-file", HOMES, "no renderer is listed")


def abstract_network(net: str, apps: list[str]) -> str:
    if net.startswith("link_"):
        return "link_<a>_<b>"
    for a in apps:
        if net.startswith(a + "_"):
            return "<app>_" + net[len(a) + 1:]
    return net


def extract(machine: Path, interlock: Path) -> Found:
    f = Found()
    homes = read_homes(machine)
    keywords = interlock_go(interlock, f, homes)
    interlock_catalogue(interlock, f)
    machine_markers(machine, f)
    machine_manifest(machine, f, keywords)
    machine_generated(machine, f, homes)
    machine_snippets(machine, f, homes)
    machine_networks(machine, f, homes)
    machine_literals(machine, f, homes)
    machine_outputs(machine, f, homes)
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
