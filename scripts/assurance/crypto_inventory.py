#!/usr/bin/env python3
"""crypto_inventory: check the cryptographic inventory and write its page.

    crypto_inventory.py write    write the generated parts of
                                 docs/23-crypto-inventory.md
    crypto_inventory.py check    fail when an entry breaks a rule, or when the
                                 page differs from what `write` would produce

The inventory is docs/assurance/crypto-inventory.yaml (its header lists the
fields). The rules:

  - every field is present and non-empty, and every id is unique;
  - component, exposure, pq_status and asd_target take a listed value;
  - an entry that is vulnerable, or below ASD's target, names its
    replacement and the blocker in the way of it;
  - every entry says how it was verified, or what was not verified;
  - a path in `where` exists in this repository, and a <repo>:<path> names a
    known repository;
  - nothing claims the platform is safe from a quantum attacker.

The generated parts of the page sit between <!-- crypto:<name>:begin --> and
<!-- crypto:<name>:end --> markers; the prose around them is written by hand.
The assurance matrix (scripts/assurance/matrix.py) counts the inventory
through `fields()`.

Only the standard library and PyYAML are used; nothing reads the network.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
INVENTORY = os.path.join(REPO, "docs/assurance/crypto-inventory.yaml")
PAGE = os.path.join(REPO, "docs/23-crypto-inventory.md")

REQUIRED = ("id", "name", "component", "exposure", "purpose", "algorithm", "key_size",
            "library", "lifetime", "pq_status", "asd_target", "where")
COMPONENTS = ("scaffold", "kit", "template", "block", "induction", "monitor", "gateway", "external")
EXPOSURES = {
    "transit": "In transit",
    "rest": "At rest",
    "signature": "Signatures",
    "integrity": "Integrity",
}
PQ_STATUSES = {
    "vulnerable": "Vulnerable",
    "hybrid": "Hybrid",
    "symmetric": "Symmetric",
    "n/a": "Not applicable",
}
ASD = {"met": "Met", "below": "Below", "n/a": "Not applicable"}
# The repositories a <repo>:<path> entry may name.
REPOS = {
    "vps-app-kit": "backbar-dev/circuit",
    "vps-scaffold-auth": "backbar-dev/interlock",
    "vps-static-site-template": "backbar-dev/block",
    "vps-app-template": "backbar-dev/gas",
    "monitor": "backbar-dev/monitor",
    "monitor-collector": "backbar-dev/monitor-collector",
    "induction": "backbar-dev/induction",
}
# Phrasings that would claim more than any entry shows. The platform moves
# what it controls to hybrids; it never claims to be safe from a quantum
# attacker.
OVERCLAIM = re.compile(
    r"quantum[- ](safe|proof|secure|resistant\s+platform)|fully\s+post[- ]quantum|"
    r"post[- ]quantum[- ](secure|safe|ready\s+platform)|immune\s+to\s+quantum",
    re.IGNORECASE)


class InventoryError(Exception):
    pass


def text(v) -> str:
    return " ".join(str(v).split()) if v is not None else ""


def load(path: str = INVENTORY) -> dict:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    problems = []
    raw = yaml.safe_dump(data, sort_keys=False)
    m = OVERCLAIM.search(raw)
    if m:
        problems.append(f"crypto-inventory.yaml claims too much: {m.group(0)!r}")
    seen = set()
    entries = data.get("mechanisms") or []
    if not entries:
        problems.append("crypto-inventory.yaml lists no mechanisms")
    for e in entries:
        eid = text(e.get("id")) or "(no id)"
        where = f"crypto-inventory.yaml {eid}"
        for k in REQUIRED:
            if not e.get(k):
                problems.append(f"{where}: {k} is missing")
        if eid in seen:
            problems.append(f"{where}: listed twice")
        seen.add(eid)
        for k, allowed in (("component", COMPONENTS), ("exposure", EXPOSURES),
                           ("pq_status", PQ_STATUSES), ("asd_target", ASD)):
            if e.get(k) and e[k] not in allowed:
                problems.append(f"{where}: {k} {e[k]!r} is not one of {', '.join(allowed)}")
        needs_plan = e.get("pq_status") in ("vulnerable", "hybrid") or e.get("asd_target") == "below"
        if needs_plan:
            for k in ("replacement", "blocker"):
                if not text(e.get(k)):
                    problems.append(f"{where}: a {e.get('pq_status')} entry, {e.get('asd_target')} "
                                    f"ASD's target, must name its {k}")
        if not text(e.get("verified")) and not text(e.get("unverified")):
            problems.append(f"{where}: says neither how it was verified nor what was not")
        for w in e.get("where") or []:
            w = str(w)
            repo, sep, rest = w.partition(":")
            if sep:
                if repo not in REPOS:
                    problems.append(f"{where}: {repo!r} is not a known repository ({', '.join(REPOS)})")
                elif not rest:
                    problems.append(f"{where}: {w!r} names no path")
            elif not os.path.exists(os.path.join(REPO, w)):
                problems.append(f"{where}: {w} does not exist in this repository")
    for link in data.get("linked") or []:
        for k in ("name", "repo", "path", "note"):
            if not text(link.get(k)):
                problems.append(f"crypto-inventory.yaml linked {link.get('name', '?')}: {k} is missing")
    if problems:
        raise InventoryError("\n".join(problems))
    return data


def fields(path: str = INVENTORY) -> dict[str, str]:
    """The counts the assurance matrix shows."""
    entries = load(path)["mechanisms"]
    out = {"crypto_total": str(len(entries))}
    for s in PQ_STATUSES:
        out[f"crypto_{s.replace('/', '')}"] = str(sum(1 for e in entries if e["pq_status"] == s))
    out["crypto_below"] = str(sum(1 for e in entries if e["asd_target"] == "below"))
    return out


def cell(v) -> str:
    return text(v).replace("|", "\\|") or "None."


def where_cell(items) -> str:
    out = []
    for w in items or []:
        repo, sep, rest = str(w).partition(":")
        out.append(f"{REPOS[repo]} `{rest}`" if sep else f"`{w}`")
    return "<br>".join(out)


def sections(data: dict) -> dict[str, str]:
    entries = data["mechanisms"]
    rows = ["| Exposure | " + " | ".join(PQ_STATUSES.values()) + " | Below ASD's target |",
            "|---|" + "---|" * (len(PQ_STATUSES) + 1)]
    for exp, label in EXPOSURES.items():
        mine = [e for e in entries if e["exposure"] == exp]
        counts = [str(sum(1 for e in mine if e["pq_status"] == s)) for s in PQ_STATUSES]
        rows.append(f"| {label} | " + " | ".join(counts)
                    + f" | {sum(1 for e in mine if e['asd_target'] == 'below')} |")
    total = [str(sum(1 for e in entries if e["pq_status"] == s)) for s in PQ_STATUSES]
    rows.append("| **All** | " + " | ".join(f"**{c}**" for c in total)
                + f" | **{sum(1 for e in entries if e['asd_target'] == 'below')}** |")
    out = {"summary": "\n".join(rows)}

    order = list(PQ_STATUSES)
    for exp in EXPOSURES:
        mine = sorted((e for e in entries if e["exposure"] == exp),
                      key=lambda e: (order.index(e["pq_status"]), e["id"]))
        lines = []
        for e in mine:
            lines += [
                f"#### {text(e['name'])}",
                "",
                "| | |",
                "|---|---|",
                f"| Post-quantum status | **{PQ_STATUSES[e['pq_status']]}**; ASD's long-term target: "
                f"{ASD[e['asd_target']].lower()} |",
                f"| Purpose | {cell(e['purpose'])} |",
                f"| Algorithm | {cell(e['algorithm'])} |",
                f"| Key or output size | {cell(e['key_size'])} |",
                f"| Library and version | {cell(e['library'])} |",
                f"| Lifetime and rotation | {cell(e['lifetime'])} |",
                f"| Replacement | {cell(e.get('replacement'))} |",
                f"| Blocker | {cell(e.get('blocker'))} |",
                f"| Verified | {cell(e.get('verified')) if e.get('verified') else 'Not verified.'} |",
            ]
            if e.get("unverified"):
                lines.append(f"| Not verified | {cell(e['unverified'])} |")
            lines += [f"| Where | {where_cell(e['where'])} |", f"| Component | {e['component']} (`{e['id']}`) |", ""]
        out[exp] = "\n".join(lines).rstrip("\n")

    links = [f"- **{text(l['name'])}**: {l['repo']} `{l['path']}`. {text(l['note'])}"
             for l in data.get("linked") or []]
    out["linked"] = "\n".join(links) or "None."
    return out


def apply_sections(page: str, secs: dict[str, str]) -> str:
    for name, body in secs.items():
        begin, end = f"<!-- crypto:{name}:begin -->", f"<!-- crypto:{name}:end -->"
        pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.DOTALL)
        if len(pattern.findall(page)) != 1:
            raise InventoryError(f"docs/23-crypto-inventory.md must hold exactly one {begin} ... {end} pair")
        page = pattern.sub(lambda _: f"{begin}\n{body}\n{end}", page)
    return page


def render(inventory: str = INVENTORY, page_path: str = PAGE) -> tuple[str, str]:
    data = load(inventory)
    with open(page_path, encoding="utf-8") as f:
        current = f.read()
    page = apply_sections(current, sections(data))
    m = OVERCLAIM.search(page)
    if m:
        raise InventoryError(f"docs/23-crypto-inventory.md claims too much: {m.group(0)!r}")
    return current, page


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("write", "check"))
    a = ap.parse_args()
    try:
        current, page = render()
    except (InventoryError, OSError, yaml.YAMLError) as e:
        print(f"crypto-inventory: {e}", file=sys.stderr)
        return 1
    if a.action == "check":
        if current != page:
            print("crypto-inventory: docs/23-crypto-inventory.md is stale; run "
                  "python3 scripts/assurance/crypto_inventory.py write", file=sys.stderr)
            return 1
        print("crypto-inventory: the inventory keeps its rules and docs/23 matches it")
        return 0
    with open(PAGE, "w", encoding="utf-8") as f:
        f.write(page)
    print("crypto-inventory: wrote docs/23-crypto-inventory.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
