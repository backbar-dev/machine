#!/usr/bin/env python3
"""Tests for rule-map.py check: a clean copy passes, and each kind of drift fails."""

import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PARTS = ["scripts/cis/rule-map.py", "ansible/cis", "ansible/roles", "ansible/files/openscap", "ansible/audit-openscap.yml",
         "docs/08-security-model.md"]


def copy() -> str:
    d = tempfile.mkdtemp()
    for p in PARTS:
        src, dst = os.path.join(REPO, p), os.path.join(d, p)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, dst)
    return d


def check(d: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, os.path.join(d, "scripts/cis/rule-map.py"), "check"],
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def edit(d: str, rel: str, old: str, new: str) -> None:
    p = os.path.join(d, rel)
    s = open(p, encoding="utf-8").read()
    assert old in s, (rel, old)
    open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))


TAGGED = "    - cis:sshd_set_max_sessions\n"
V2TAG = "    - cisv2:2.4.1.7\n"
CASES = [
    ("a selected rule missing from the map",
     lambda d: edit(d, "ansible/cis/rule-map.tsv", "sshd_set_max_sessions\timplemented\tssh-hardening\t\t5.1.18\n", ""),
     "missing from rule-map.tsv"),
    ("a tag naming an unknown rule",
     lambda d: edit(d, "ansible/roles/ssh-hardening/tasks/main.yml", TAGGED, TAGGED + "    - cis:no_such_rule\n"),
     "names a rule the map does not list"),
    ("an implemented rule with no tagged task",
     lambda d: edit(d, "ansible/roles/ssh-hardening/tasks/main.yml", TAGGED, ""),
     "no task there carries the tag cis:sshd_set_max_sessions"),
    ("an implemented rule tagged in another role",
     lambda d: edit(d, "ansible/cis/rule-map.tsv", "sshd_set_max_sessions\timplemented\tssh-hardening\t",
                    "sshd_set_max_sessions\timplemented\tbaseline-hardening\t"),
     "implemented in baseline-hardening"),
    ("a tagged rule the map marks excepted",
     lambda d: edit(d, "ansible/cis/rule-map.tsv", "sshd_set_max_sessions\timplemented\tssh-hardening\t",
                    "sshd_set_max_sessions\texcepted\tdocs/08#console-less-server\t"),
     "but the map marks the rule excepted"),
    ("an excepted rule naming an unknown section",
     lambda d: edit(d, "ansible/cis/rule-map.tsv", "grub2_password\texcepted\tdocs/08#console-less-server",
                    "grub2_password\texcepted\tdocs/08#no-such-section"),
     "no section 'no-such-section'"),
    ("a hand edit to the tailoring file",
     lambda d: edit(d, "ansible/files/openscap/ssg-ubuntu2404-tailoring.xml",
                    'content_rule_grub2_password" selected="false"/>\n', ""),
     "differs from the map"),
    ("a hand edit dropping the tailoring's profile value",
     lambda d: edit(d, "ansible/files/openscap/ssg-ubuntu2404-tailoring.xml",
                    'content_value_var_network_filtering_service" selector="ufw"/>\n', ""),
     "differs from the map"),
    ("docs/08 stating a host level the scans do not use",
     lambda d: edit(d, "docs/08-security-model.md", "**Level 2 – Server** (v1.0.0)", "**Level 1 – Server** (v1.0.0)"),
     "docs/08 states Level 1 for the host OS"),
    ("docs/08 stating a benchmark version the pin does not implement",
     lambda d: edit(d, "docs/08-security-model.md", "**Level 2 – Server** (v1.0.0)", "**Level 2 – Server** (v2.0.0)"),
     "docs/08 states v2.0.0 for the host OS"),
    ("the weekly scan defaulting to another level",
     lambda d: edit(d, "ansible/roles/notify/files/vps-cis-scan", "cis_level2_server_cloud_vps}", "cis_level1_server_cloud_vps}"),
     "vps-cis-scan's default profile scans Level 1"),
    ("a v2.0.0 recommendation no row covers",
     lambda d: edit(d, "ansible/cis/rule-map.tsv", "v2:2.1.19\tdefault\t\tNo telnet server is installed.\t2.1.19\n", ""),
     "CIS v2.0.0 2.1.19: in v2-recommendations.tsv but in no row"),
    ("a row naming a number v2.0.0 does not have",
     lambda d: edit(d, "ansible/cis/rule-map.tsv", "v2:2.1.19\tdefault\t\tNo telnet server is installed.\t2.1.19",
                    "v2:2.1.19\tdefault\t\tNo telnet server is installed.\t2.1.19,9.9.9"),
     "9.9.9 is not a CIS v2.0.0 recommendation"),
    ("an implemented v2 row with no tagged task",
     lambda d: edit(d, "ansible/roles/baseline-hardening/tasks/main.yml", V2TAG, ""),
     "no task there carries the tag cisv2:2.4.1.7"),
    ("a cisv2 tag naming an unknown number",
     lambda d: edit(d, "ansible/roles/baseline-hardening/tasks/main.yml", V2TAG, V2TAG + "    - cisv2:9.9.9\n"),
     "tag cisv2:9.9.9 names no CIS v2.0.0 recommendation"),
    ("a row without the cis_v2 column",
     lambda d: edit(d, "ansible/cis/rule-map.tsv", "sshd_set_max_sessions\timplemented\tssh-hardening\t\t5.1.18\n",
                    "sshd_set_max_sessions\timplemented\tssh-hardening\n"),
     "the fifth column names its CIS v2.0.0 numbers"),
    ("an expected v2.0.0 failure without its reason",
     lambda d: edit(d, "ansible/cis/expected-results-v2.tsv", "5.2.4\tfail\tany\tExcepted: docs/08, Passwordless sudo for deploy and admin.",
                    "5.2.4\tfail\tany"),
     "5.2.4 expects fail without saying why"),
    ("an expected v2.0.0 row citing an exception the map does not make",
     lambda d: edit(d, "ansible/cis/expected-results-v2.tsv", "1.5.8\tfail\tany\tStricter", "1.5.8\tfail\tany\tExcepted, Stricter"),
     "1.5.8 cites an exception"),
    ("a hand edit to docs/08's generated section",
     lambda d: edit(d, "docs/08-security-model.md", "(CIS v1.0.0): `grub2_password`", "(CIS v1.0.0): `grub2_password_x`"),
     "exceptions section differs from the map"),
]


def main() -> int:
    failures = 0
    d = copy()
    code, out = check(d)
    if code != 0:
        print(f"FAIL clean copy: {out}")
        failures += 1
    shutil.rmtree(d)
    for name, mutate, want in CASES:
        d = copy()
        mutate(d)
        code, out = check(d)
        if code == 0 or want not in out:
            print(f"FAIL {name}: exit {code}, wanted {want!r} in:\n{out}")
            failures += 1
        else:
            print(f"ok   {name}")
        shutil.rmtree(d)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
