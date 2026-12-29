#!/usr/bin/env python3
"""catalogue: the texts that Monitor shows beside each result of the CIS scan.

    catalogue.py write DS   regenerate ansible/cis/catalogue/cis-host.json
    catalogue.py check      fail when the file no longer agrees with the rule map,
                            the exception groups, the profile or the content pin

DS is the pinned ComplianceAsCode datastream (ansible/cis/content.yml). It holds
what each rule requires, why, and a repair script; the rule map holds how
Machine meets the rule or why it is left out. The texts change only when one of
these does, so they are made here and shipped with a release, and the server
never reads the 50 MB datastream for them.

The section labels are Machine's own words. The CIS benchmark's text is not
used: its licence does not allow it to be republished.
"""

from __future__ import annotations

import glob
import importlib.util
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "../../ansible/cis/catalogue/cis-host.json")
CIS_REF = "https://www.cisecurity.org/benchmark/ubuntu_linux/"
XHTML = "{http://www.w3.org/1999/xhtml}"
# A longer script is replaced by a pointer to it.
MAX_FIX = 6000
MAX_TEXT = 6000

SECTIONS = {
    "1": "Basic setup", "1.1": "File systems", "1.1.1": "Kernel modules for file systems",
    "1.1.2": "Separate partitions and their options", "1.1.2.1": "/tmp", "1.1.2.2": "/dev/shm", "1.1.2.3": "/home",
    "1.1.2.4": "/var", "1.1.2.5": "/var/tmp", "1.1.2.6": "/var/log", "1.1.2.7": "/var/log/audit",
    "1.3": "Mandatory access control", "1.3.1": "AppArmor", "1.4": "Boot loader", "1.5": "Process protection",
    "1.6": "Warning banners", "1.7": "Graphical desktop",
    "2": "Services", "2.1": "Server software", "2.2": "Client software", "2.3": "Time", "2.3.1": "One time service",
    "2.3.2": "systemd-timesyncd", "2.3.3": "chrony", "2.4": "Scheduled jobs", "2.4.1": "cron", "2.4.2": "at",
    "3": "Network", "3.1": "Network devices", "3.2": "Kernel modules for networks", "3.3": "Kernel settings for networks",
    "4": "Firewall", "4.1": "One firewall", "4.2": "UFW", "4.3": "nftables", "4.4": "iptables",
    "4.4.1": "iptables software", "4.4.2": "iptables for IPv4", "4.4.3": "iptables for IPv6",
    "5": "Access and sign-in", "5.1": "SSH server", "5.2": "Administrator rights", "5.3": "Sign-in modules (PAM)",
    "5.3.1": "PAM software", "5.3.2": "PAM profiles", "5.3.3": "PAM settings", "5.3.3.1": "Lockout after failed sign-ins",
    "5.3.3.2": "Password quality", "5.3.3.3": "Password history", "5.3.3.4": "Password storage",
    "5.4": "Accounts", "5.4.1": "Password age", "5.4.2": "Root and system accounts", "5.4.3": "Settings of a session",
    "6": "Logs and auditing", "6.1": "System logs", "6.1.1": "One log service", "6.1.2": "journald",
    "6.1.2.1": "Sending the journal elsewhere", "6.1.3": "rsyslog", "6.1.4": "Permissions of log files",
    "6.2": "Audit records", "6.2.1": "Audit service", "6.2.2": "Keeping audit records", "6.2.3": "What is recorded",
    "6.2.4": "Permissions of audit files", "6.3": "File integrity",
    "7": "Files and accounts", "7.1": "Permissions of system files", "7.2": "Users and groups",
}


# The settings that are off by default and without which Machine does not meet a
# rule: what holds when the setting is on, and when it is off. The collector
# shows the one that is true of its server.
NEEDS = {
    "baseline_cis_l2_audit_rules": (
        "The full audit rules of the benchmark's Level 2 are switched on for this server.",
        "Machine does not set this on this server, because the full audit rules of the benchmark's Level 2 are switched off "
        "(baseline_cis_l2_audit_rules). They are off by default, so that servers that aim for Level 1 stay as they are, and "
        "this server's settings do not switch them on. Machine's shorter list of audit rules applies instead."),
}
# Set by a play and not by a server: the first set-up switches it on once.
SET_BY_A_PLAY = {"baseline_initialize_aide_database"}


class Loader(yaml.SafeLoader):
    """Reads Ansible's own tags as nothing, since only tags and when: count."""


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def needed(tasks: list, off: set[str]) -> dict[str, str]:
    """The setting that each tagged rule needs, of those that are off by
    default. A rule that any task meets without it needs none."""
    found: dict[str, list[set[str]]] = {}

    def as_list(v):
        return [] if v is None else v if isinstance(v, list) else [v]

    def walk(items, tags, when):
        for t in items or []:
            tg, wh = tags + as_list(t.get("tags")), when + [str(w) for w in as_list(t.get("when"))]
            if "block" in t:
                for part in ("block", "rescue", "always"):
                    walk(t.get(part), tg, wh)
                continue
            asks = {o for o in off for w in wh if re.search(rf"\b{o}\b", w) and not re.search(rf"\bnot\s+\(?\s*{o}\b", w)}
            for tag in tg:
                if str(tag).startswith("cis:"):
                    found.setdefault(str(tag)[4:], []).append(asks)

    walk(tasks, [], [])
    out = {}
    for rule, asks in found.items():
        common = set.intersection(*asks)
        if len(common) > 1:
            sys.exit(f"{rule} needs more than one setting: {', '.join(sorted(common))}")
        if common:
            out[rule] = common.pop()
    return out


def needs() -> dict[str, str]:
    ansible, off, tasks = os.path.join(HERE, "../../ansible"), set(), []
    for path in [os.path.join(ansible, "group_vars/all.yml"), *sorted(glob.glob(os.path.join(ansible, "roles/*/defaults/main.yml")))]:
        with open(path, encoding="utf-8") as f:
            off |= {k for k, v in (yaml.load(f, Loader) or {}).items() if v is False}
    for path in sorted(glob.glob(os.path.join(ansible, "roles/*/tasks/*.yml"))):
        with open(path, encoding="utf-8") as f:
            tasks += yaml.load(f, Loader) or []
    found = needed(tasks, off - SET_BY_A_PLAY)
    if unknown := set(found.values()) - set(NEEDS):
        sys.exit(f"catalogue.py has no words for a setting that rules need: {', '.join(sorted(unknown))}")
    return found


def rule_map():
    spec = importlib.util.spec_from_file_location("rule_map", os.path.join(HERE, "rule-map.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pinned() -> str:
    with open(os.path.join(HERE, "../../ansible/cis/content.yml"), encoding="utf-8") as f:
        return re.search(r'^openscap_ssg_version: "([\d.]+)"', f.read(), re.M).group(1)


def how(met: tuple) -> dict:
    """The fields of a check that say how it is met."""
    return dict(zip(("met_by", "met_by_text", "needs", "when_off"), met))


def answers(rm) -> tuple[dict, dict]:
    """How Machine meets each rule, and why it leaves the others out."""
    errors: list[str] = []
    groups, met, left, need = rm.load_groups(), {}, {}, needs()
    for rule, row in rm.load_map(errors).items():
        if rule.startswith("v2:"):
            continue
        status, where = row["status"], row["where"]
        if status == "excepted":
            left[rule] = groups[where.partition("#")[2]]["text"].replace("`", "")
        elif status == "implemented":
            met[rule] = ("machine", f"Machine sets this in its role {where}.")
            if rule in need:
                on, off = NEEDS[need[rule]]
                met[rule] = ("machine", f"{met[rule][1]} {on}", need[rule], off)
        else:
            by = {"default": "ubuntu", "notapplicable": "not applicable", "open": "open"}[status]
            met[rule] = (by, row["reason"].replace("`", ""))
    if errors:
        sys.exit("\n".join(errors))
    return met, left


def plain(node, values) -> str:
    """The node's text with its line breaks. The benchmark's own values stand in
    the place of their names."""
    out = []

    def walk(n):
        tag = n.tag.rpartition("}")[2]
        if tag == "sub":
            out.append(values.get(n.get("idref"), "(a value set by the profile)"))
        if tag in ("br", "pre", "ul", "p"):
            out.append("\n")
        if tag == "li":
            out.append("\n- ")
        out.append(n.text or "")
        for c in n:
            walk(c)
            out.append(c.tail or "")
        if tag in ("pre", "ul", "p"):
            out.append("\n")

    walk(node)
    text = "\n".join(line.rstrip() for line in "".join(out).split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def chosen_values(root, rm) -> dict[str, str]:
    """Each value as the tailored Level 2 profile sets it."""
    pick = {}
    for p in root.iter(rm.XCCDF + "Profile"):
        if p.get("id") == rm.PROFILE_PREFIX + "cis_level2_server":
            pick = {r.get("idref"): r.get("selector") for r in p.iter(rm.XCCDF + "refine-value")}
    pick.update({rm.VALUE_PREFIX + v: s for v, s in rm.load_values([])})
    out = {}
    for v in root.iter(rm.XCCDF + "Value"):
        by = {x.get("selector"): x.text or "" for x in v.findall(rm.XCCDF + "value")}
        out[v.get("id")] = by.get(pick.get(v.get("id")), by.get(None, ""))
    return out


def notice() -> str:
    """The licence of the content, which has to go with its texts."""
    with open(os.path.join(HERE, "../../ansible/cis/LICENSE.ComplianceAsCode"), encoding="utf-8") as f:
        return f.read().strip()


def build(datastream: str) -> dict:
    rm = rule_map()
    met, left = answers(rm)
    root = ET.parse(datastream).getroot()
    values = chosen_values(root, rm)
    checks, out_of_scan = {}, []
    profile = rm.load_profile()
    for r in root.iter(rm.XCCDF + "Rule"):
        rule = r.get("id")[len(rm.RULE_PREFIX):]
        if rule not in profile:
            continue
        section = next(x.text for x in r.findall(rm.XCCDF + "reference") if x.get("href") == CIS_REF)
        head = {"title": plain(r.find(rm.XCCDF + "title"), values), "section": section, "severity": r.get("severity")}
        if rule in left:
            out_of_scan.append({"id": r.get("id"), **head, "reason": left[rule]})
            continue
        fix = next((plain(f, values) for f in r.findall(rm.XCCDF + "fix") if f.get("system") == "urn:xccdf:fix:script:sh"), None)
        if fix and len(fix) > MAX_FIX:
            fix = f"The repair is a script of {fix.count(chr(10)) + 1} lines. ComplianceAsCode publishes it with this rule."
        texts = {k: plain(r.find(rm.XCCDF + n), values) for k, n in (("requires", "description"), ("why", "rationale"))}
        for k, v in texts.items():
            if len(v) > MAX_TEXT:
                texts[k] = v[:MAX_TEXT].rsplit("\n", 1)[0] + "\n…"
        checks[r.get("id")] = {**head, **texts, "fix": fix or None, **how(met[rule])}
    return {"schema": "backbar.check-catalogue/1", "suite": "cis-host", "version": pinned(),
            "source": {"name": "ComplianceAsCode", "version": pinned(), "licence": "BSD-3-Clause", "notice": notice(),
                       "url": "https://github.com/ComplianceAsCode/content"},
            "sections": SECTIONS, "checks": checks,
            "left_out": sorted(out_of_scan, key=lambda x: [int(n) for n in x["section"].split(".")])}


def check() -> list[str]:
    rm = rule_map()
    met, left = answers(rm)
    with open(OUT, encoding="utf-8") as f:
        doc = json.load(f)
    n = len(rm.RULE_PREFIX)
    bad = []
    if doc["version"] != pinned():
        bad.append(f"it is for content {doc['version']}, and {pinned()} is pinned")
    fields = ("met_by", "met_by_text", "needs", "when_off")
    if {k[n:]: {f: c[f] for f in fields if f in c} for k, c in doc["checks"].items()} != {r: how(m) for r, m in met.items()}:
        bad.append("its rules, or how they are met, differ from rule-map.tsv")
    if {x["id"][n:]: x["reason"] for x in doc["left_out"]} != left:
        bad.append("the rules it leaves out, or the reasons, differ from the rule map and the exception groups")
    if doc["source"]["notice"] != notice() or doc["sections"] != SECTIONS:
        bad.append("its licence or its section labels are old")
    return bad


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "write":
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(json.dumps(build(argv[2]), indent=1, ensure_ascii=False, sort_keys=True) + "\n")
        return 0
    if argv[1:] == ["check"]:
        bad = check()
        for b in bad:
            print(f"ansible/cis/catalogue/cis-host.json: {b}. Run scripts/cis/catalogue.py write with the pinned datastream.", file=sys.stderr)
        return 1 if bad else 0
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
