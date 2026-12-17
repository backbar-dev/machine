#!/usr/bin/env python3
"""matrix: write the platform assurance matrix from each component's register.

    matrix.py write      write docs/17-assurance-matrix.md
    matrix.py check      fail when the page differs from what `write` would
                         produce, when an evidence path is missing, or when
                         the page or the register uses a forbidden word
    matrix.py refresh    fetch the gateway's ASVS register and the kit's
                         tests from GitHub (main), record what they hold in
                         docs/assurance/external.json, then write the page
    matrix.py drift      fetch the same, and fail when what they hold (not
                         merely their commit) differs from the snapshot

The rows come from docs/assurance/components.yaml. The numbers in them come
from each component's own register:

    cis-rule-map    ansible/cis/rule-map.tsv (the status column)
    audit-compose   the control lists in
                    ansible/files/compose-audit/check-compose-hardening.py
    asvs-register   backbar-dev/interlock security/asvs/register.yaml,
                    through the snapshot in docs/assurance/external.json
    kit-tests       backbar-dev/circuit's Go tests, kitlint, kitmutate and
                    the testkit access matrix, through the same snapshot
    asvs-map        docs/assurance/asvs.yaml: the ASVS requirements the kit
                    and the web layer meet, test, or leave to each app
    crypto-inventory
                    docs/assurance/crypto-inventory.yaml, through
                    scripts/assurance/crypto_inventory.py

A component may name more than one register, as a list.

`write` and `check` also cover the generated parts of docs/21-asvs.md: the
summary by chapter, the kit's and the web layer's maps, and the app author's
duties, each between its own pair of markers.

`check` runs offline, so CI never depends on another repository; `refresh`
is the only step that reads the network, and its result is committed. The
snapshot records the commit each fact was read from.

Only the standard library and PyYAML are used.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.request

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
COMPONENTS = os.path.join(REPO, "docs/assurance/components.yaml")
EXTERNAL = os.path.join(REPO, "docs/assurance/external.json")
PAGE = os.path.join(REPO, "docs/17-assurance-matrix.md")
RULE_MAP = os.path.join(REPO, "ansible/cis/rule-map.tsv")
COMPOSE_AUDIT = os.path.join(REPO, "ansible/files/compose-audit/check-compose-hardening.py")

GATEWAY_REPO = "backbar-dev/interlock"
GATEWAY_REGISTER = "security/asvs/register.yaml"
KIT_REPO = "backbar-dev/circuit"
ASVS_MAP = os.path.join(REPO, "docs/assurance/asvs.yaml")
ASVS_PAGE = os.path.join(REPO, "docs/21-asvs.md")

CIS_STATUSES = ("implemented", "default", "excepted", "notapplicable", "open")
ASVS_STATUSES = ("automated", "reviewed", "excepted", "not-applicable", "fail", "unverified")
# How the kit and the web layer stand towards a requirement (docs/21-asvs.md).
MAP_STATUSES = ("construction", "tested", "partial", "app-duty", "excepted")
MAP_PARTS = {"kit": "kit", "scaffold": "web"}
OUTSIDE_TARGET = "Outside target level."
# A word the page must never use: the matrix shows evidence, and no body has
# certified any component.
FORBIDDEN = re.compile(r"certif", re.IGNORECASE)


class MatrixError(Exception):
    pass


# --- The registers ----------------------------------------------------------

def cis_fields() -> dict[str, str]:
    counts = dict.fromkeys(CIS_STATUSES, 0)
    v2 = False
    with open(RULE_MAP, encoding="utf-8") as f:
        for line in f:
            if line.startswith("# rule\t"):
                v2 = "cis_v2" in line.rstrip("\n").split("\t")
            if line.startswith("#") or not line.strip():
                continue
            cols = line.rstrip("\n").split("\t")
            # v2:<number> rows stand for CIS v2.0.0 recommendations no
            # ComplianceAsCode rule covers; they are not rules the profile
            # selects, so they stay out of these counts.
            if cols[0].startswith("v2:"):
                continue
            status = next((c for c in cols[1:3] if c in CIS_STATUSES), None)
            if status is None:
                raise MatrixError(f"rule-map.tsv: no known status in the row for {cols[0]}")
            counts[status] += 1
    fields = {f"cis_{k}": str(v) for k, v in counts.items()}
    fields["cis_total"] = str(sum(counts.values()))
    # The map answers v2.0.0 as well once it carries a cis_v2 column.
    fields["cis_versions"] = "v1.0.0 and v2.0.0" if v2 else "v1.0.0"
    return fields


def compose_fields() -> dict[str, str]:
    spec = importlib.util.spec_from_file_location("check_compose_hardening", COMPOSE_AUDIT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    app = {name for name, _ in mod.CONTROLS} | {name for name, _ in mod.INIT_CONTROLS}
    tier = set()
    for attr in ("DB_CONTROLS", "PROXY_CONTROLS", "WEB_CONTROLS", "INTERNAL_NET_CONTROLS", "TIER_CONTROLS"):
        tier |= {c[0] for c in getattr(mod, attr)}
    return {
        "compose_controls": str(len(app | tier)),
        "compose_app": str(len(app)),
        "compose_tier": str(len(tier - app)),
    }


def load_external() -> dict:
    try:
        with open(EXTERNAL, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def asvs_fields(ext: dict) -> dict[str, str]:
    g = ext.get("gateway") or {}
    counts = g.get("statuses")
    if not counts:
        pending = (f"Pending: the gateway's ASVS register ({GATEWAY_REPO} {GATEWAY_REGISTER}) "
                   "is not published yet")
        return {"asvs_ci": pending, "asvs_person": pending}
    total = sum(counts.values())
    others = ", ".join(f"{counts[s]} {s}" for s in ASVS_STATUSES[2:] if counts.get(s))
    return {
        "asvs_ci": f"{counts.get('automated', 0)} of the {total} requirements in the gateway's ASVS register "
                   f"are checked by an automated test (register at {g['commit'][:7]})",
        "asvs_person": f"{counts.get('reviewed', 0)} requirements reviewed by a person"
                       + (f"; the rest are {others}" if others else ""),
    }


def kit_fields(ext: dict) -> dict[str, str]:
    k = ext.get("kit") or {}
    if not k.get("test_files"):
        return {"kit_ci": f"Pending: the kit's tests ({KIT_REPO}) have not been read yet"}
    parts = [f"{k['test_functions']} Go tests in {k['test_files']} files"]
    if k.get("kitlint"):
        parts.append("kitlint, with a failing fixture for each rule")
    if k.get("kitmutate"):
        parts.append("kitmutate, which turns record-level access checks off and expects the tests to fail")
    if k.get("access_matrix"):
        parts.append("the testkit access matrix")
    return {"kit_ci": "; ".join(parts) + f" (kit at {k['commit'][:7]})"}


# --- The ASVS map (docs/assurance/asvs.yaml) ---------------------------------

ASVS_ID = re.compile(r"V(\d+)\.\d+\.\d+")


def load_asvs_map() -> dict:
    """Read and check the map: known chapters, well-formed and unique IDs, a
    known status, evidence for every claim, a note for every exception, and
    every repository path it cites present."""
    with open(ASVS_MAP, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if FORBIDDEN.search(yaml.safe_dump(data)):
        raise MatrixError("asvs.yaml uses a forbidden word (certif...)")
    chapters = data.get("chapters") or {}
    problems = []
    for part in MAP_PARTS:
        seen = set()
        for e in data.get(part) or []:
            rid = str(e.get("id", ""))
            m = ASVS_ID.fullmatch(rid)
            where = f"asvs.yaml {part} {rid or '(no id)'}"
            if not m or f"V{m.group(1)}" not in chapters:
                problems.append(f"{where}: not an ASVS 5.0.0 requirement ID in a listed chapter")
                continue
            if rid in seen:
                problems.append(f"{where}: listed twice")
            seen.add(rid)
            status = e.get("status")
            if status not in MAP_STATUSES:
                problems.append(f"{where}: unknown status {status!r}")
            evidence = e.get("evidence") or []
            if status in ("construction", "tested", "partial") and not evidence:
                problems.append(f"{where}: a {status} entry names no evidence")
            if not str(e.get("note") or "").strip():
                problems.append(f"{where}: no note")
            if status == "app-duty" and not str(e.get("duty") or "").strip():
                problems.append(f"{where}: an app-duty entry states no duty")
            for ev in evidence:
                kind, _, rest = str(ev).partition(" ")
                if kind == "file":
                    if not os.path.exists(os.path.join(REPO, rest.split(" ")[0])):
                        problems.append(f"{where}: evidence path {rest} does not exist")
                elif kind not in ("kit", "gateway"):
                    problems.append(f"{where}: evidence {ev!r} is not file, kit or gateway")
    if problems:
        raise MatrixError("\n".join(problems))
    return data


def asvs_map_fields() -> dict[str, str]:
    data = load_asvs_map()
    fields = {}
    for part, prefix in MAP_PARTS.items():
        entries = data.get(part) or []
        fields[f"{prefix}_asvs_total"] = str(len(entries))
        for status in MAP_STATUSES:
            key = status.replace("app-", "")
            fields[f"{prefix}_asvs_{key}"] = str(sum(1 for e in entries if e["status"] == status))
    return fields


def crypto_fields() -> dict[str, str]:
    spec = importlib.util.spec_from_file_location(
        "crypto_inventory", os.path.join(REPO, "scripts/assurance/crypto_inventory.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    try:
        return mod.fields()
    except mod.InventoryError as e:
        raise MatrixError(f"crypto-inventory.yaml: {e}") from e


REGISTER_FIELDS = {
    "cis-rule-map": cis_fields,
    "audit-compose": compose_fields,
    "asvs-map": asvs_map_fields,
    "crypto-inventory": crypto_fields,
}


def fields_for(register: str, ext: dict) -> dict[str, str]:
    if register in REGISTER_FIELDS:
        return REGISTER_FIELDS[register]()
    if register == "asvs-register":
        return asvs_fields(ext)
    if register == "kit-tests":
        return kit_fields(ext)
    if register == "none":
        return {}
    raise MatrixError(f"components.yaml: unknown register {register!r}")


# --- The page ---------------------------------------------------------------

COLUMNS = (("ci", "Automated in CI"), ("box", "Automated on the box"),
           ("person", "Reviewed by a person"), ("external", "External"))
MISSING = "None yet."


def cell(items: list[str]) -> str:
    if not items:
        return MISSING
    return "<br>".join(f"• {i.rstrip('.')}." for i in items).replace("|", "\\|")


def render() -> str:
    with open(COMPONENTS, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    ext = load_external()
    rows, problems = [], []
    for c in data["components"]:
        registers = c.get("register", "none")
        fields = {}
        for register in registers if isinstance(registers, list) else [registers]:
            fields.update(fields_for(register, ext))
        for p in c.get("evidence") or []:
            if not os.path.exists(os.path.join(REPO, p)):
                problems.append(f"{c['name']}: evidence path {p} does not exist")
        filled = {}
        for key, _ in COLUMNS:
            try:
                filled[key] = [str(i).format_map(fields) for i in (c.get(key) or [])]
            except KeyError as e:
                raise MatrixError(f"{c['name']}: {key} names {e}, which its register does not provide") from e
        try:
            c = dict(c, standard=str(c["standard"]).format_map(fields))
        except KeyError as e:
            raise MatrixError(f"{c['name']}: standard names {e}, which its register does not provide") from e
        rows.append((c, filled))
    if problems:
        raise MatrixError("\n".join(problems))

    out = [
        "# Platform assurance matrix",
        "",
        "<!-- Generated by scripts/assurance/matrix.py from docs/assurance/components.yaml and each",
        "     component's register. Edit those, then run: python3 scripts/assurance/matrix.py write -->",
        "",
        "This page lists each part of the platform, the standard it is judged against, and the "
        "evidence that it meets that standard. The evidence is sorted by who produces it: a check "
        "in CI, a check on the server itself, a person, or someone outside the project. "
        "A cell that reads \"None yet.\" is a gap.",
        "",
        "The numbers come from each component's own register, so the page changes when the "
        "register does. CI fails when this page differs from its sources.",
        "",
        "| Component | Standard | " + " | ".join(t for _, t in COLUMNS) + " | Where the evidence lives |",
        "|---|---|" + "---|" * len(COLUMNS) + "---|",
    ]
    for c, filled in rows:
        where = "<br>".join([f"`{p}`" for p in c.get("evidence") or []]
                            + [str(p) for p in c.get("evidence_external") or []]) or MISSING
        out.append(f"| **{c['name']}** | {c['standard']} | "
                   + " | ".join(cell(filled[k]) for k, _ in COLUMNS) + f" | {where} |")
    out += ["", "## Sources outside this repository", ""]
    g, k = ext.get("gateway") or {}, ext.get("kit") or {}
    if g.get("commit"):
        state = "register found" if g.get("statuses") else "register not found"
        out.append(f"- The sign-in gateway, `{GATEWAY_REPO}` at `{g['commit'][:12]}`: {state}.")
    else:
        out.append(f"- The sign-in gateway, `{GATEWAY_REPO}`: not read yet.")
    if k.get("commit"):
        out.append(f"- The app kit, `{KIT_REPO}` at `{k['commit'][:12]}`.")
    else:
        out.append(f"- The app kit, `{KIT_REPO}`: not read yet.")
    out += ["", "`python3 scripts/assurance/matrix.py refresh` reads both again from their `main` "
            "branches and rewrites this page.", ""]
    page = "\n".join(out)
    if FORBIDDEN.search(page):
        raise MatrixError("the page uses a forbidden word (certif...); the matrix shows evidence, not certification")
    return page


# --- docs/21-asvs.md ----------------------------------------------------------

def count_phrase(counts: dict, order: tuple, labels: dict | None = None) -> str:
    labels = labels or {}
    parts = [f"{counts[s]} {labels.get(s, s)}" for s in order if counts.get(s)]
    return ", ".join(parts) if parts else "None mapped."


MAP_LABELS = {"construction": "by construction", "tested": "tested", "partial": "partly tested", "app-duty": "app's duty",
              "excepted": "excepted"}


def asvs_sections(ext: dict) -> dict[str, str]:
    data = load_asvs_map()
    chapters = data["chapters"]
    by_chapter = (ext.get("gateway") or {}).get("by_chapter") or {}
    rows = ["| Chapter | Gateway, within its target | App kit | Web layer (Caddy) |", "|---|---|---|---|"]
    for ch, name in chapters.items():
        cells = []
        g = by_chapter.get(ch)
        cells.append(count_phrase(g, ASVS_STATUSES) if g else "Not read yet.")
        for part in MAP_PARTS:
            counts: dict[str, int] = {}
            for e in data.get(part) or []:
                if e["id"].split(".")[0] == ch:
                    counts[e["status"]] = counts.get(e["status"], 0) + 1
            cells.append(count_phrase(counts, MAP_STATUSES, MAP_LABELS))
        rows.append(f"| {ch} {name} | " + " | ".join(cells) + " |")
    sections = {"summary": "\n".join(rows)}

    for part in MAP_PARTS:
        lines = ["| Requirement | Status | Evidence | Note |", "|---|---|---|---|"]
        for e in sorted(data.get(part) or [], key=lambda e: [int(n) for n in e["id"][1:].split(".")]):
            ev = "<br>".join(f"`{x}`" for x in e.get("evidence") or []) or MISSING
            note = " ".join(str(e["note"]).split()).replace("|", "\\|")
            lines.append(f"| {e['id']} | {MAP_LABELS[e['status']]} | {ev} | {note} |")
        sections[part] = "\n".join(lines)

    duties = []
    for part, heading in (("kit", "Every app built from the template"),
                          ("scaffold", "An app not built on the kit, as well as the above")):
        items = sorted((e for e in data.get(part) or [] if e.get("duty")),
                       key=lambda e: [int(n) for n in e["id"][1:].split(".")])
        duties += [f"**{heading}**", ""]
        duties += [f"- [ ] {' '.join(str(e['duty']).split())} ({e['id']})" for e in items]
        duties.append("")
    sections["duties"] = "\n".join(duties).rstrip("\n")
    return sections


def apply_sections(text: str, sections: dict[str, str]) -> str:
    for name, body in sections.items():
        begin, end = f"<!-- asvs:{name}:begin -->", f"<!-- asvs:{name}:end -->"
        pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.DOTALL)
        if len(pattern.findall(text)) != 1:
            raise MatrixError(f"docs/21-asvs.md must hold exactly one {begin} ... {end} pair")
        text = pattern.sub(lambda _: f"{begin}\n{body}\n{end}", text)
    return text


def render_asvs_page() -> tuple[str, str]:
    with open(ASVS_PAGE, encoding="utf-8") as f:
        current = f.read()
    page = apply_sections(current, asvs_sections(load_external()))
    if FORBIDDEN.search(page):
        raise MatrixError("docs/21-asvs.md uses a forbidden word (certif...)")
    return current, page


# --- Refresh from GitHub -----------------------------------------------------

def http_get(url: str) -> bytes | None:
    headers = {"User-Agent": "vps-base-template-assurance-matrix", "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def head_commit(repo: str) -> str:
    body = http_get(f"https://api.github.com/repos/{repo}/commits/main")
    if body is None:
        raise MatrixError(f"{repo} has no main branch")
    sha = json.loads(body)["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise MatrixError(f"{repo}: unexpected commit id")
    return sha


def raw(repo: str, sha: str, path: str) -> bytes | None:
    return http_get(f"https://raw.githubusercontent.com/{repo}/{sha}/{path}")


def asvs_entries(doc) -> list[dict]:
    """The register's entries: a list of mappings with a status, wherever the
    final field names put it (a top-level list, or a list under one key)."""
    if isinstance(doc, list):
        return [e for e in doc if isinstance(e, dict) and "status" in e]
    if isinstance(doc, dict):
        for v in doc.values():
            found = asvs_entries(v)
            if found:
                return found
    return []


def fetch_external() -> dict:
    ext = {}
    sha = head_commit(GATEWAY_REPO)
    body = raw(GATEWAY_REPO, sha, GATEWAY_REGISTER)
    gateway = {"commit": sha}
    if body is not None:
        entries = asvs_entries(yaml.safe_load(body))
        counts: dict[str, int] = {}
        chapters: dict[str, dict[str, int]] = {}
        for e in entries:
            s = str(e["status"]).strip().lower()
            if s not in ASVS_STATUSES:
                raise MatrixError(f"the gateway's register uses an unknown status {s!r}")
            counts[s] = counts.get(s, 0) + 1
            m = ASVS_ID.fullmatch(str(e.get("id", "")))
            if m and str(e.get("note", "")).strip() != OUTSIDE_TARGET:
                ch = chapters.setdefault(f"V{m.group(1)}", {})
                ch[s] = ch.get(s, 0) + 1
        if not counts:
            raise MatrixError("the gateway's register holds no entries with a status")
        gateway["statuses"] = {s: counts[s] for s in ASVS_STATUSES if s in counts}
        gateway["by_chapter"] = {c: {s: v[s] for s in ASVS_STATUSES if s in v}
                                 for c, v in sorted(chapters.items(), key=lambda kv: int(kv[0][1:]))}
    ext["gateway"] = gateway

    sha = head_commit(KIT_REPO)
    tree = json.loads(http_get(f"https://api.github.com/repos/{KIT_REPO}/git/trees/{sha}?recursive=1") or b"{}")
    paths = [t["path"] for t in tree.get("tree", []) if t.get("type") == "blob"]
    tests = sorted(p for p in paths if p.endswith("_test.go"))
    functions = 0
    for p in tests:
        src = (raw(KIT_REPO, sha, p) or b"").decode("utf-8", "replace")
        functions += len(re.findall(r"^func Test[A-Z_0-9]", src, re.MULTILINE))
    ext["kit"] = {
        "commit": sha,
        "test_files": len(tests),
        "test_functions": functions,
        "kitlint": any(p.startswith("cmd/kitlint/") for p in paths),
        "kitmutate": any(p.startswith("cmd/kitmutate/") for p in paths),
        "access_matrix": any(p.endswith("access-matrix.md") for p in paths),
    }
    return ext


def facts(ext: dict) -> dict:
    return {k: {f: v for f, v in (ext.get(k) or {}).items() if f != "commit"} for k in ("gateway", "kit")}


def refresh() -> None:
    ext = fetch_external()
    with open(EXTERNAL, "w", encoding="utf-8") as f:
        json.dump(ext, f, indent=2, sort_keys=True)
        f.write("\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("write", "check", "refresh", "drift"))
    a = ap.parse_args()
    try:
        if a.action == "drift":
            fresh, held = facts(fetch_external()), facts(load_external())
            if fresh != held:
                print("matrix: the gateway's register or the kit's tests have changed since the snapshot; "
                      "run python3 scripts/assurance/matrix.py refresh and commit the result", file=sys.stderr)
                print(json.dumps({"snapshot": held, "now": fresh}, indent=2, sort_keys=True), file=sys.stderr)
                return 1
            print("matrix: the snapshot of the gateway and the kit is current")
            return 0
        if a.action == "refresh":
            refresh()
        page = render()
        with open(COMPONENTS, encoding="utf-8") as f:
            if FORBIDDEN.search(f.read()):
                raise MatrixError("components.yaml uses a forbidden word (certif...)")
        asvs_current, asvs_page = render_asvs_page()
        if a.action == "check":
            try:
                with open(PAGE, encoding="utf-8") as f:
                    current = f.read()
            except FileNotFoundError:
                current = ""
            stale = [p for p, ok in ((PAGE, current == page), (ASVS_PAGE, asvs_current == asvs_page)) if not ok]
            if stale:
                print("matrix: " + " and ".join(os.path.relpath(p, REPO) for p in stale)
                      + " stale; run python3 scripts/assurance/matrix.py write", file=sys.stderr)
                return 1
            print("matrix: docs/17-assurance-matrix.md and docs/21-asvs.md match their registers")
            return 0
        with open(PAGE, "w", encoding="utf-8") as f:
            f.write(page)
        with open(ASVS_PAGE, "w", encoding="utf-8") as f:
            f.write(asvs_page)
        print(f"matrix: wrote {os.path.relpath(PAGE, REPO)} and {os.path.relpath(ASVS_PAGE, REPO)}")
        return 0
    except (MatrixError, OSError, ValueError, KeyError) as e:
        print(f"matrix: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
