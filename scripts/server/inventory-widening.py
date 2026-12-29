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
or a setting that holds rules for AIDE or the firewall, or kernel settings
(CHANGES below), or a change to a setting of sshd, of the hardening or of another
guard that does not tighten it (PREFIXES, GUARDS and NARROWED below), or
deploy_auto_update turned off, or
deploy_two_signature turned off, or a host_apply_release_wait_days that is lower
than before or is not a plain whole number. The comparison is made for the
whole file and for each host in it.

These rules protect against mistakes and against a server that is weakened
unnoticed. They do not hold back a person whose commits the server accepts
(docs/05, "The access guard under the flip").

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
           # These hold rules or kernel settings that can weaken the server.
           "baseline_host_sysctls": "",
           "baseline_aide_rule_overrides": "", "firewall_ufw_drop_default_lines": ""}
# So does any change to a setting that begins like this, or that is named in
# GUARDS, unless its new value is the one given here, which tightens.
PREFIXES = ("ssh_", "sshd_", "os_", "sftp_", "ufw_", "sysctl_")
GUARDS = {
    "docker_daemon_config": None, "docker_apt_key_fingerprint": None, "deploy_release_key_source": None,
    "deploy_stack_gate": "enforce", "docker_firewall_enabled": True, "baseline_enable_aide": True,
    "lock_root_password": True, "host_apply_check_first": True,
    "firewall_default_incoming_policy": "deny", "firewall_default_outgoing_policy": "deny",
    "firewall_default_routed_policy": "deny",
    "ssh_permit_root_login": False, "ssh_password_authentication": False, "ssh_server_password_login": False,
    "ssh_challenge_response_authentication": False, "ssh_challengeresponseauthentication": False,
    "ssh_x11_forwarding": False, "ssh_allow_tcp_forwarding": False, "ssh_allow_agent_forwarding": False,
    "ssh_gateway_ports": False, "ssh_permit_tunnel": False, "ssh_server_permit_environment_vars": False,
    "sshd_strict_modes": True, "ssh_server_hardening": True, "ssh_hardening_enabled": True,
    "os_hardening_enabled": True, "os_auditd_enabled": True, "os_security_suid_sgid_enforce": True,
}
# What the role uses where the inventory is silent, if that is not the value above.
SILENT = {"deploy_stack_gate": "warn"}
# A list that may lose an entry without a person, with the role's default.
NARROWED = {"ssh_allow_users": {"deploy", "admin"},
            "deploy_github_webflow_fingerprints": {"968479A1AFF927E37D1A566BB5690EEEBB952194"}}
AUTO_UPDATE = "deploy_auto_update"  # off by default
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


def collect(doc, out, names=False):
    """Every value each watched variable takes anywhere in the inventory. NAMES:
    the keys of DOC are hosts or groups, such as a host called ssh_server."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if watched(k) and not (names and guarded(k)):
                out.setdefault(k, []).append(v)
            collect(v, out, k in ("hosts", "children"))
    elif isinstance(doc, list):
        for v in doc:
            collect(v, out)


def truth(v):
    return str(v).strip().lower() in ("true", "yes", "1", "on")


def wait(v, unclear):
    """The days that V says, or UNCLEAR, as for a template that Ansible fills in."""
    return int(str(v)) if re.fullmatch(r"[0-9]|[12][0-9]|30", str(v)) else unclear


def guarded(k):
    return k in GUARDS or k in NARROWED or (isinstance(k, str) and k.startswith(PREFIXES))


def tight(k, v):
    """V is the value of K that tightens."""
    want = GUARDS.get(k)
    if isinstance(want, bool):
        return str(v).strip().lower() in (("true", "yes", "1", "on") if want else ("false", "no", "0", "off"))
    return want is not None and v == want


def entries(k, v):
    """The entries of a list that NARROWED names, or None if V is not a plain one."""
    if k == "ssh_allow_users":  # an empty one admits every account
        v = v.split() if isinstance(v, str) and v.strip() else None
    if not isinstance(v, list) or not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", x) for x in v):
        return None
    return set(v)


def loosened(k, was, now, one_host):
    """K changes to a value that does not tighten. The lists WAS and NOW hold its
    values, on one host or in the whole file, and are empty where it is absent."""
    if was == now:
        return False
    if k in NARROWED:
        old = [entries(k, v) for v in was] or [NARROWED[k]]
        new = [entries(k, v) for v in now] or [NARROWED[k]]
        if None in new:
            return True
        # An old value that is not a plain list may have admitted fewer.
        enough = all if one_host else any
        return not all(enough(o is not None and n <= o for o in old) for n in new)
    silent = [SILENT[k]] if k in SILENT else [GUARDS[k]] if GUARDS.get(k) is not None else ["(the default)"]
    was, now = was or silent, now or silent
    if one_host:
        return was != now and not all(tight(k, v) for v in now)
    left = [str(v) for v in was]
    for v in now:
        if str(v) in left:
            left.remove(str(v))
        elif not tight(k, v):
            return True
    return False


def watched(k):
    return guarded(k) or k in KEYS + SECURE_TRUE + LOOSE_FALSE + LISTS + (*CHANGES, TWO_SIGNATURE, AUTO_UPDATE, RELEASE_WAIT) \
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
            reasons += widened(old_hosts[host], now, True)
        was, days = old_hosts.get(host, {}).get(RELEASE_WAIT, [USUAL_WAIT]), now.get(RELEASE_WAIT, [USUAL_WAIT])
        if was != days and min(wait(v, 0) for v in days) < max(wait(v, USUAL_WAIT) for v in was):
            reasons.append(f"{RELEASE_WAIT} may shorten the wait for a release")
    reasons = list(dict.fromkeys(reasons))
    for r in reasons:
        print(r)
    return 1 if reasons else 0


def widened(old, new, one_host=False):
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
    for k in sorted({k for k in (*old, *new) if guarded(k)}):
        if loosened(k, old.get(k, []), new.get(k, []), one_host):
            reasons.append(f"{k} changes")
    was, now = old.get(AUTO_UPDATE, []), new.get(AUTO_UPDATE, [])
    if one_host and was != now and any(map(truth, was)) and not (now and all(map(truth, now))):
        reasons.append(f"{AUTO_UPDATE} is turned off")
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
