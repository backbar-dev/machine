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
have (SOURCES below), or any change to which repository and branch the server
deploys or whether it trusts GitHub's merge commits (CHANGES below), or
deploy_two_signature turned off, or a host_apply_release_wait_days that is lower
than before or is not a plain whole number.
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
CHANGES = {"deploy_repo_url": "", "deploy_branch": "main", "deploy_trust_github_merges": True}
TWO_SIGNATURE = "deploy_two_signature"  # off by default
# The days before an official release may change the files that guard the server.
RELEASE_WAIT, USUAL_WAIT = "host_apply_release_wait_days", 3
# host_apply_* is the Ansible that root runs; the rest are other root tools.
SOURCES = re.compile(r"host_apply_(ansible_core_[a-z0-9_]+|galaxy_artifacts|collections)"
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
            if k in KEYS + SECURE_TRUE + LOOSE_FALSE + LISTS + (*CHANGES, TWO_SIGNATURE, RELEASE_WAIT) or (isinstance(k, str) and SOURCES.fullmatch(k)):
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


def main(old_path, new_path):
    old, new = {}, {}
    collect(load(old_path), old)
    collect(load(new_path), new)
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
    was, now = old.get(RELEASE_WAIT, [USUAL_WAIT]), new.get(RELEASE_WAIT, [USUAL_WAIT])
    if was != now and min(wait(v, 0) for v in now) < max(wait(v, USUAL_WAIT) for v in was):
        reasons.append(f"{RELEASE_WAIT} may shorten the wait for a release")
    for k in new:
        if SOURCES.fullmatch(k) and any(v not in old.get(k, []) for v in new[k]):
            reasons.append(f"{k} changes where a root tool comes from, or its checksum")
    for r in reasons:
        print(r)
    return 1 if reasons else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: inventory-widening.py OLD NEW")
    sys.exit(main(sys.argv[1], sys.argv[2]))
