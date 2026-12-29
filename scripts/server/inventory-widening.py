#!/usr/bin/python3 -I
"""inventory-widening.py OLD NEW: say whether a change to ansible/inventory.yml
widens access, which a server never applies unattended.

Prints one reason per line and exits 1 when the change widens access, and
prints nothing and exits 0 when it does not (a reduction, or any other
change). Run by vps-host-apply from the scaffold the last play applied, never
from the one being judged (docs/12, "The access guard").

Widening means: a new or changed deploy_admin_public_key or
deploy_user_public_key (a key is being added), a new entry under
deploy_access_exceptions, deploy_allowed_signers, deploy_stack_exceptions or
audit_compose_exceptions, deploy_restricted_mode or
deploy_verify_signature moved away from true (an absent key counts as true,
the role default), or deploy_allow_direct_docker_for_admin moved to true, or a command added to
deploy_allowed_app_manage_commands (deploy's sudo on vps-app-manage), or a new
value for where root's own tools are downloaded from or the checksum they must
have (SOURCES below; the image of the vulnerability scanner is one of them), or any change to which repository and branch the server
deploys, whether it trusts GitHub's merge commits, the names of its accounts,
or a setting that holds lines for sshd, AIDE or the firewall, or kernel
settings (CHANGES below), or
deploy_two_signature turned off, or a host_apply_release_wait_days that is lower
than before or is not a plain whole number. The comparison is made for the
whole file and for each host in it.

inventory-widening.py --release-wait HOST INVENTORY prints how many days that
inventory makes HOST wait for a release.
"""
import re
import sys

try:
    import yaml
except ImportError:
    yaml = None

KEYS = ("deploy_admin_public_key", "deploy_user_public_key")
LISTS = ("deploy_access_exceptions", "deploy_allowed_signers", "deploy_stack_exceptions", "audit_compose_exceptions",
         "deploy_allowed_app_manage_commands")
SECURE_TRUE = ("deploy_restricted_mode", "deploy_verify_signature")
LOOSE_FALSE = ("deploy_allow_direct_docker_for_admin",)
# Any change to these needs a person. An absent setting has the role's default.
CHANGES = {"deploy_repo_url": "", "deploy_branch": "main", "deploy_trust_github_merges": True,
           "deploy_user": "deploy", "deploy_admin_user": "admin",
           # These hold lines or kernel settings that can weaken the server.
           "sshd_custom_options": "", "sysctl_overwrite": "", "baseline_host_sysctls": "",
           "baseline_aide_rule_overrides": "", "firewall_ufw_drop_default_lines": ""}
TWO_SIGNATURE = "deploy_two_signature"  # off by default
# The days before an official release may change the files that guard the server.
RELEASE_WAIT, USUAL_WAIT = "host_apply_release_wait_days", 3
# host_apply_* is the Ansible that root runs; the rest are other root tools.
SOURCES = re.compile(r"host_apply_(ansible_core_[a-z0-9_]+|galaxy_artifacts|collections)"
                     r"|(vuln_scan|audit_vuln)_trivy_image"
                     r"|[a-z0-9_]+_(checksums?|sha256|release_urls|binary_src)")


def load(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if yaml is None:
        raise SystemExit("inventory-widening: PyYAML is missing")
    return yaml.safe_load(text) or {}


def collect(doc, out):
    """Every value each watched variable takes anywhere in the inventory."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if watched(k):
                out.setdefault(k, []).append(v)
            collect(v, out)
    elif isinstance(doc, list):
        for v in doc:
            collect(v, out)


def truth(v):
    return str(v).strip().lower() in ("true", "yes", "1", "on")


def wait(v, unclear):
    """The days that V says, or UNCLEAR, as for a template that Ansible fills in."""
    return int(str(v)) if re.fullmatch(r"[0-9]|[12][0-9]|30", str(v)) else unclear


def watched(k):
    return k in KEYS + SECURE_TRUE + LOOSE_FALSE + LISTS + (*CHANGES, TWO_SIGNATURE, RELEASE_WAIT) \
        or (isinstance(k, str) and SOURCES.fullmatch(k))


def mapping(v):
    return v if isinstance(v, dict) else {}


def by_host(doc):
    """{host: {name: values}}: the watched settings that each host has. A value
    on the host counts before those of its groups, as in Ansible. Several groups
    can set the same name, and then all of their values are kept."""
    group_vars, members, parents, host_vars = {}, {}, {}, {}

    def read(name, group):
        group = mapping(group)
        group_vars.setdefault(name, []).append(mapping(group.get("vars")))
        for host, own in mapping(group.get("hosts")).items():
            host_vars.setdefault(str(host), []).append(mapping(own))
            members.setdefault(str(host), set()).add(name)
        for child, body in mapping(group.get("children")).items():
            parents.setdefault(child, set()).add(name)
            read(child, body)

    for top, group in mapping(doc).items():
        read(top, group)
    out = {}
    for host, own in host_vars.items():
        # Ansible puts a host that is in no other group into "ungrouped".
        above, todo = {"all"}, list(members[host] if members[host] - {"all"} else {"ungrouped"})
        while todo:
            name = todo.pop()
            if name not in above or name == "all":
                above.add(name)
                todo += [p for p in parents.get(name, ()) if p not in above]
        out[host] = {}
        for level in ([v for name in sorted(above, key=str) for v in group_vars.get(name, [])], own):
            found = {}
            for settings in level:
                for k, v in settings.items():
                    if watched(k):
                        found.setdefault(k, []).append(v)
            out[host].update(found)
    return out


def release_wait(host, path):
    """The longest wait for a release that the inventory at PATH can give HOST."""
    values = by_host(load(path)).get(host, {}).get(RELEASE_WAIT, [USUAL_WAIT])
    print(max(wait(v, USUAL_WAIT) for v in values))
    return 0


def main(old_path, new_path):
    before, after = load(old_path), load(new_path)
    old, new = {}, {}
    collect(before, old)
    collect(after, new)
    reasons = widened(old, new)
    # Host by host as well: two servers' values can change places in one file.
    old_hosts = by_host(before)
    for host, now in by_host(after).items():
        if host in old_hosts:
            reasons += widened(old_hosts[host], now)
        was, days = old_hosts.get(host, {}).get(RELEASE_WAIT, [USUAL_WAIT]), now.get(RELEASE_WAIT, [USUAL_WAIT])
        if was != days and min(wait(v, 0) for v in days) < max(wait(v, USUAL_WAIT) for v in was):
            reasons.append(f"{RELEASE_WAIT} may shorten the wait for a release")
    reasons = list(dict.fromkeys(reasons))
    for r in reasons:
        print(r)
    return 1 if reasons else 0


def widened(old, new):
    """Why the values in NEW, {name: values}, add access to those in OLD."""
    reasons = []
    for k in KEYS:
        o = {str(v).strip() for v in old.get(k, []) if str(v).strip() not in ("", "None")}
        n = {str(v).strip() for v in new.get(k, []) if str(v).strip() not in ("", "None")}
        if n - o:
            reasons.append(f"{k} adds or changes a key")
    for k in LISTS:
        def items(d):
            out = set()
            for v in d.get(k, []):
                if isinstance(v, list):
                    out |= {repr(x) for x in v}
                elif isinstance(v, dict):
                    for a, b in v.items():
                        if isinstance(b, (list, tuple)):
                            out |= {repr((a, x)) for x in b}
                        else:
                            out.add(repr((a, b)))
            return out
        if items(new) - items(old):
            reasons.append(f"{k} gains an entry")
    for k in SECURE_TRUE:
        o = all(truth(v) for v in old.get(k, [True])) if old.get(k) else True
        n = all(truth(v) for v in new.get(k, [True])) if new.get(k) else True
        if o and not n:
            reasons.append(f"{k} is turned off")
        elif not o and not n and old.get(k) != new.get(k):
            reasons.append(f"{k} changes while off")
    for k in LOOSE_FALSE:
        o = any(truth(v) for v in old.get(k, []))
        n = any(truth(v) for v in new.get(k, []))
        if n and not o:
            reasons.append(f"{k} is turned on")
    for k, default in CHANGES.items():
        if [str(v) for v in old.get(k, [default])] != [str(v) for v in new.get(k, [default])]:
            reasons.append(f"{k} changes")
    was, now = old.get(TWO_SIGNATURE, []), new.get(TWO_SIGNATURE, [])
    if was != now and any(map(truth, was)) and not (now and all(map(truth, now))):
        reasons.append(f"{TWO_SIGNATURE} is turned off")
    for k in new:
        if SOURCES.fullmatch(k) and any(v not in old.get(k, []) for v in new[k]):
            reasons.append(f"{k} changes where a root tool comes from, or its checksum")
    return reasons


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--release-wait":
        sys.exit(release_wait(sys.argv[2], sys.argv[3]))
    if len(sys.argv) != 3:
        raise SystemExit("usage: inventory-widening.py OLD NEW | --release-wait HOST INVENTORY")
    sys.exit(main(sys.argv[1], sys.argv[2]))
