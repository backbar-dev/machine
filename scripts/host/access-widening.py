#!/usr/bin/python3 -I
"""access-widening.py: say whether a change to Machine's host layer adds
access, which a server never applies unattended.

    access-widening.py [--git-dir DIR] OLD NEW

OLD and NEW are Machine commits. Prints one reason per line and exits 1 when
the change under ansible/ adds access, prints nothing and exits 0 when it does
not, and exits 2 when it cannot judge. vps-host-apply runs the copy from the
scaffold the last play applied, never the one being judged, and treats
anything but a clean 0 as "a person decides". Machine's CI runs the same rule
on a pull request (upgrading-notes.py pr-check). inventory-widening.py is the
same question asked of a server's own inventory. docs/12, "What still needs a
person".

A change adds access when it does any of these:
  - adds or changes a task that creates a login account or a group, joins one
    to a group, authorises a key, or writes to sudoers, polkit's rules or the
    list of trusted signers;
  - removes or changes a task that takes such access away, or that refuses a
    weaker access setting;
  - gives a setting that decides access (VARIABLE below) a value it did not
    have;
  - changes a template that grants access (GRANT_FILE below), comments aside;
  - adds a line to a script that creates an account or changes its groups;
  - changes this rule or inventory-widening.py.

It reads what the files declare. It does not judge whether a program such as
the deploy wrapper became more permissive: such a change applies only from an
official release (machine-release.py).
"""
import json
import re
import subprocess
import sys

try:
    import yaml
except ImportError:
    yaml = None

RULES = ("scripts/server/inventory-widening.py", "scripts/host/access-widening.py")
NOT_APPLIED = re.compile(r"^ansible/(audit-[^/]*\.yml$|files/|inventory/|cis/|roles/[^/]+/files/test_)")
MODULES = {"user", "group", "authorized_key"}
# Text that marks any other task as one about access.
TASK = re.compile(r"sudoers|visudo|nopasswd|authorized_?keys|allowed_signers|polkit|gpasswd|chpasswd|"
                  r"\b(user|group)(add|mod|del)\b|\badd(user|group)\b|web-?flow", re.I)
TAKES_AWAY = re.compile(r"gpasswd -d|\b(user|group)del\b")
VARIABLE = re.compile(
    r"^(deploy_(user|admin)(_|$)|deploy_(restricted_mode|access_|allow|verify_signature|two_signature|trust_|"
    r"github_webflow|stack_|repo_url)|audit_compose_exceptions$|lock_root_password$|"
    r"ssh_(allow|deny|permit|password_|challenge_|authorized|trusted|ca_)|sshd_custom_options$|"
    r"firewall_(allowed_tcp|allowed_udp|default_incoming|default_routed))")
GRANT_FILE = re.compile(r"/(sudoers[^/]*|allowed_signers[^/]*|app-manage\.allow[^/]*|release\.env\.j2)$")
SCRIPT = re.compile(r"\b(user|group)(add|mod)\b|\badd(user|group)\b|gpasswd\s+(-a|--add|-M)|NOPASSWD|\bchpasswd\b")
# Keys that say how a task is run or reported, never what it grants.
IGNORED = {"name", "tags", "register", "changed_when", "failed_when", "until", "retries", "delay", "no_log",
           "check_mode", "notify", "loop_control"}
NESTED = ("block", "rescue", "always")


class Loader(yaml.SafeLoader if yaml else object):
    """Safe loading that also reads Ansible's own tags (!unsafe, !vault) as data."""


def other_tag(loader, _suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


if yaml:
    Loader.add_multi_constructor("!", other_tag)


def text(value):
    return json.dumps(value, sort_keys=True, default=str)


def service_account(task):
    """A user task for an account nobody can sign in to and that joins no group."""
    for key, args in task.items():
        if key.rsplit(".", 1)[-1] == "user" and isinstance(args, dict):
            return (str(args.get("shell", "")).endswith(("/nologin", "/false"))
                    and not {"groups", "group", "password", "append"} & set(args))
    return False


class Access:
    """What one commit's changed files declare about access. "grants" may only
    shrink between two commits, and "guards" may only grow."""

    def __init__(self):
        self.grants, self.guards = {}, {}

    def task(self, task, around):
        label = str(task.get("name") or "an unnamed task")
        body = {k: v for k, v in task.items() if k not in IGNORED}
        modules = {k.rsplit(".", 1)[-1] for k in body}
        key = text([around, body])
        if modules & {"fail", "assert"}:
            conditions = [around, task.get("when"), [v.get("that") for v in body.values() if isinstance(v, dict)]]
            if any(VARIABLE.match(word) for word in re.findall(r"\w+", text(conditions))):
                self.guards[text(conditions)] = f"the check '{label}' is removed or changed"
        elif modules & MODULES or TASK.search(key):
            absent = any(isinstance(v, dict) and v.get("state") == "absent" for v in body.values())
            if absent or TAKES_AWAY.search(key):
                self.guards[key] = f"the task '{label}', which takes access away, is removed or changed"
            elif not service_account(body):
                self.grants[key] = f"the task '{label}' is new or changed"

    def walk(self, node, around=()):
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict) and not set(item) & set(NESTED) and (
                        any("." in str(k) for k in item) or ("name" in item and set(item) & MODULES)):
                    self.task(item, around)
                self.walk(item, around)
        elif isinstance(node, dict):
            for key, value in node.items():
                if VARIABLE.match(str(key)):
                    values = value if isinstance(value, list) else [value]
                    for v in values:
                        self.grants[text([key, v])] = f"{key} has a new value"
            nested = [k for k in NESTED if isinstance(node.get(k), list)]
            if nested:
                outer = {k: v for k, v in node.items() if k not in IGNORED and k not in NESTED}
                around = (*around, outer)
                for k in nested:
                    self.walk(node[k], around)
                self.walk({k: v for k, v in outer.items() if k == "vars"}, around)
                return
            for value in node.values():
                self.walk(value, around)

    def file(self, path, content):
        if re.search(r"\.ya?ml$", path) and "/files/" not in path:
            for doc in yaml.load_all(content, Loader=Loader):
                self.walk(doc)
            return
        lines = [line.strip() for line in content.splitlines()]
        lines = [line for line in lines if line and not line.startswith("#")]
        if GRANT_FILE.search(path):
            self.grants[text([path, lines])] = f"{path}, which grants access, changed"
        for line in lines:
            if SCRIPT.search(line):
                self.grants[line] = f"{path} has a new line that changes an account ({line[:60]})"


def git(git_dir, *args):
    env = {"PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/nonexistent",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1"}
    where = ["--git-dir", git_dir] if git_dir else []
    return subprocess.run(["git", *where, "-c", "core.hooksPath=/dev/null", *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env).stdout.decode("utf-8", "replace")


def compare(git_dir, old, new):
    """The reasons the change from OLD to NEW adds access."""
    if yaml is None:
        raise ValueError("PyYAML is missing")
    reasons = []
    before, after = Access(), Access()
    for item in git(git_dir, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new, "--",
                    "ansible", *RULES).split("\0:"):
        meta, _, path = item.rstrip("\0").lstrip(":").partition("\0")
        if not path:
            continue
        if path in RULES:
            reasons.append(f"{path}, which decides what counts as new access, changed")
            continue
        if NOT_APPLIED.match(path):
            continue
        old_blob, new_blob = meta.split()[2:4]
        for side, blob in ((before, old_blob), (after, new_blob)):
            if set(blob) != {"0"}:
                side.file(path, git(git_dir, "cat-file", "blob", blob))
    reasons += [why for key, why in after.grants.items() if key not in before.grants]
    reasons += [why for key, why in before.guards.items() if key not in after.guards]
    return list(dict.fromkeys(reasons))


def main(argv):
    git_dir = ""
    if argv[:1] == ["--git-dir"] and len(argv) > 1:
        git_dir, argv = argv[1], argv[2:]
    if len(argv) != 2 or not all(re.fullmatch(r"[^-\s]\S*", rev) for rev in argv):
        print("usage: access-widening.py [--git-dir DIR] OLD NEW", file=sys.stderr)
        return 2
    try:
        reasons = compare(git_dir, *argv)
    except (OSError, ValueError, subprocess.CalledProcessError, getattr(yaml, "YAMLError", ValueError)) as err:
        print(f"the change could not be read ({type(err).__name__})")
        return 2
    for reason in reasons:
        print(reason)
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
