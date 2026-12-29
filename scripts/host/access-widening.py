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
same question asked of a server's own inventory. docs/12, "What counts as new
access".

This is a guard against an honest mistake: a grant that its author or a
reviewer did not notice. It is no defence against a malicious official
release, which has many ways to add access that this rule does not read.

A change adds access when it does any of these:
  - adds or changes a task that creates a login account or a group, joins one
    to a group, authorises a key, opens the firewall, or writes to sudoers,
    sshd's configuration, polkit's rules or the list of trusted signers;
  - adds or changes a task that gives a program in PROTECTED below, or
    Docker's socket, an owner other than root or a mode that others may write,
    with a module or with chown, chmod or install;
  - removes or changes a task that takes such access away, or that refuses a
    weaker access setting;
  - adds, changes or removes a setting that decides access (VARIABLE below).
    Taking entries out of a list of what is allowed is not reported;
  - makes Docker listen on the network;
  - changes a file that grants access (GRANT_FILE below) in any way;
  - adds a line to a script that creates an account or changes its groups;
  - changes this rule or another in RULES.

It reads what the files declare, and only under ansible/. It does not judge
whether a program became more permissive, nor whether a value reaches a grant
through another variable, a loop or an include.

The two files in EXPLAINS are not judged by their words, because they explain
the benchmarks' checks and so name commands such as useradd. That holds only
while such a file is plain data (explains_only below).
"""
import json
import re
import shlex
import subprocess
import sys

try:
    import yaml
except ImportError:
    yaml = None

RULES = ("scripts/server/inventory-widening.py", "scripts/server/machine-release.py", "scripts/host/access-widening.py")
NOT_APPLIED = re.compile(r"^ansible/(audit-[^/]*\.yml$|files/|inventory/|cis/[^/]*\.tsv$|roles/[^/]+/files/test_)")
# The texts beside each check, which only the Monitor collector reads. Each file
# is named, so a new one is judged like any other until it is added here.
# scripts/cis/test_catalogues.py fails when anything else uses them.
EXPLAINS = {"ansible/cis/catalogue/cis-host.json": "cis-host", "ansible/cis/catalogue/docker-host.json": "docker-host"}
MODULES = {"user", "group", "authorized_key"}
# Text that marks any other task as one about access.
TASK = re.compile(r"sudoers|visudo|nopasswd|authorized_?keys|allowed_signers|polkit|gpasswd|chpasswd|"
                  r"\b(user|group)(add|mod|del)\b|\badd(user|group)\b|web-?flow|"
                  r"/etc/ssh/sshd_config|permitrootlogin|passwordauthentication|trustedusercakeys|"
                  r"\bufw (--force )?(allow|limit|default|disable|reset|delete|route|insert)\b|\btcp://", re.I)
TAKES_AWAY = re.compile(r"gpasswd (-d|--delete)\b|\b(user|group)del\b")
VARIABLE = re.compile(
    r"^(deploy_(user|admin)(_|$)|deploy_(restricted_mode|access_|allow|verify_signature|two_signature|trust_|"
    r"github_webflow|stack_|repo_url)|audit_compose_exceptions$|lock_root_password$|"
    r"ssh_(allow|deny|permit|password_|challenge_?|authorized|trusted|ca_|gssapi_|pubkey_|"
    r"(use_pam|gateway_ports|listen_to|hardening_enabled)$|server_(password_|match_|permit_|revoked_|(hardening|ports|config_file)$))|"
    r"sshd_(custom_options|authenticationmethods|strict_modes)$|os_security_users_allow$|"
    r"docker_firewall_|firewall_(allowed_tcp|allowed_udp|container_to_host_|default_))")
# Settings that list what is allowed, so that a shorter list allows less.
ALLOWS = re.compile(r"^(deploy_(allowed_|github_webflow|\w+_exceptions$)|audit_compose_exceptions$|"
                    r"ssh_allow|firewall_(allowed_|container_to_host_))")
GRANT_FILE = re.compile(r"/(sudoers[^/]*|allowed_signers[^/]*|app-manage\.allow[^/]*|release\.env\.j2)$")
SCRIPT = re.compile(r"\b(user|group)(add|mod)\b|\badd(user|group)\b|gpasswd\s+(-a|--add|-M)|NOPASSWD|\bchpasswd\b")
# Root's programs and settings, and the socket that is as good as root.
PROTECTED = re.compile(r"/usr/local/(s?bin|lib/vps-[\w-]+)(/|\b)|/etc/vps-scaffold\b|docker\.sock\b")
# Keys that say how a task is run or reported, never what it grants.
IGNORED = {"name", "tags", "register", "changed_when", "failed_when", "until", "retries", "delay", "no_log",
           "check_mode", "notify", "loop_control"}
NESTED = ("block", "rescue", "always")
# Ansible also reads settings from a file with .json or no extension, and from
# host_vars/ under a host's name, which has dots. A README beside them is not
# one, but Ansible does read a file called README in a folder below them.
SETTINGS_FILE = re.compile(
    r"\.ya?ml$|/(group_vars|host_vars|defaults|vars)/(.*/)?[^/.][^/]*\.json$|/(defaults|vars)/(.*/)?[^/.~]+$|"
    r"/(group|host)_vars/((?!README$)|.+/)[^/.~]+$|/host_vars/(?!README)[^/.][^/]*[^/~]$")
TASK_LISTS = ("tasks", "pre_tasks", "post_tasks", "handlers")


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


def dicts(node):
    if isinstance(node, dict):
        yield node
    for value in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from dicts(value)


def strings(node):
    """Every string in NODE. The words of a command given as a list are joined."""
    if isinstance(node, str):
        yield node
    if isinstance(node, list) and all(isinstance(v, str) for v in node):
        yield " ".join(node)
    for value in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from strings(value)


def loose_mode(mode):
    """Whether MODE lets an account other than root write, or is setuid."""
    if re.fullmatch(r"(0o?)?[0-7]{3,4}", mode):
        return bool(int(mode.replace("o", ""), 8) & 0o6022)
    return any("s" in what or "w" in what and who != "u"
               for who, what in re.findall(r"([ugoa]*)[+=]([rwxXst]+)", mode))


def plain(task):
    """TASK with "action: MODULE ..." and local_action written as MODULE."""
    out = {}
    for key, args in task.items():
        if key in ("action", "local_action"):
            if isinstance(args, dict):
                key, args = str(args.get("module", key)), {k: v for k, v in args.items() if k != "module"}
            elif isinstance(args, str) and args.strip():
                key, _, args = args.strip().partition(" ")
                try:
                    words = shlex.split(args)
                except ValueError:
                    words = [args]
                if all(re.match(r"\w+=", w) for w in words):
                    args = dict(w.split("=", 1) for w in words)
        out[key] = args
    return out


def loose_owner(task):
    """A task that lets an account other than root write a root program."""
    if not PROTECTED.search(text(task)):
        return False
    for line in strings(task):
        # A value that is not plain, such as a variable, counts as loose.
        for owner in re.findall(r"\bchown\s+(?:-\S+\s+)*[\"']?([^\s:\"']*)", line):
            if owner not in ("", "root", "0"):
                return True
        for mode in re.findall(r"\bchmod\s+(?:-[a-zA-Z-]*\s+)*[\"']?([^\s\"']+)", line):
            if loose_mode(mode) or not re.fullmatch(r"[0-7]{3,4}|[ugoa]*[-+=][-+=,ugoarwxXst]*", mode):
                return True
        # install names both in its options. "apt-get install" is another command.
        for options in re.findall(r"(?:^|[;&|(/]\s*|\b(?:sudo|then|do|command)\s+)install\s([^;&|]*)", line):
            if any(owner not in ("root", "0") for owner in
                   re.findall(r"(?:^|\s)(?:-[bcCdDpsTvZ]*o\s*|--owner[=\s])[\"']?([^\s\"']*)", options)):
                return True
            if any(loose_mode(mode) or "{{" in mode for mode in
                   re.findall(r"(?:^|\s)(?:-[bcCdDpsTvZ]*m\s*|--mode[=\s])[\"']?([^\s\"']*)", options)):
                return True
    for args in dicts(task):
        # "{{ item.owner }}" is judged where the loop gives its value.
        if "owner" in args and str(args["owner"]) not in ("root", "0") and "item" not in str(args["owner"]):
            return True
        mode = args.get("mode", "")
        mode = oct(mode) if isinstance(mode, int) else str(mode)  # an unquoted 0755 is read as a number
        if loose_mode(mode):
            return True
    return False


def ufw(task):
    """None for a task without the ufw module, else whether it opens the
    firewall. Only a plain refusal does not."""
    for key, args in task.items():
        if key.rsplit(".", 1)[-1] == "ufw":
            words = [args.get(k) for k in ("rule", "default", "policy") if k in args] if isinstance(args, dict) else []
            refuses = words and all(w in ("deny", "reject") for w in words) and not args.get("delete")
            return not refuses or args.get("state") in ("disabled", "reset")
    return None


class Access:
    """What one commit's changed files declare about access. "grants" may only
    shrink between two commits, "guards" may only grow, and a setting may not
    change except to allow less."""

    def __init__(self):
        self.grants, self.guards, self.settings = {}, {}, {}
        self.path = ""

    def setting(self, name, value):
        self.settings.setdefault((self.path, name), []).append(value)

    def task(self, task, around):
        label = str(task.get("name") or "an unnamed task")
        body = plain({k: v for k, v in task.items() if k not in IGNORED})
        modules = {k.rsplit(".", 1)[-1] for k in body}
        key = text([around, body])
        if modules & {"fail", "assert"}:
            conditions = [around, task.get("when"), [v.get("that") for v in body.values() if isinstance(v, dict)]]
            if any(VARIABLE.match(word) for word in re.findall(r"\w+", text(conditions))):
                self.guards[text(conditions)] = f"the check '{label}' is removed or changed"
            return
        opens = ufw(body)
        if opens is False:
            self.guards[key] = f"the task '{label}', which refuses traffic, is removed or changed"
        if modules & MODULES or TASK.search(key):
            absent = any(isinstance(v, dict) and v.get("state") == "absent" for v in body.values())
            takes = absent or TAKES_AWAY.search(key)
            if takes:
                self.guards[key] = f"the task '{label}', which takes access away, is removed or changed"
            # One task can take access from one account and give it to another.
            opens = opens or not (absent or service_account(body)) and (
                not takes or bool(TASK.search(TAKES_AWAY.sub("", key))))
        if opens or loose_owner(body):
            self.grants[key] = f"the task '{label}' is new or changed"

    def tasks(self, node, around=()):
        """A list of tasks. Every mapping in it is a task or a block."""
        for item in node if isinstance(node, list) else ():
            if not isinstance(item, dict):
                continue
            if set(item) & set(NESTED):
                outer = {k: v for k, v in item.items() if k not in IGNORED and k not in NESTED}
                for k in NESTED:
                    self.tasks(item.get(k), (*around, outer))
                self.walk(outer)
            else:
                self.task(item, around)
                self.walk(item)

    def walk(self, node):
        """Settings anywhere in a file, and the task lists of a playbook."""
        for item in node if isinstance(node, list) else ():
            self.walk(item)
        for key, value in node.items() if isinstance(node, dict) else ():
            if VARIABLE.match(str(key)):
                self.setting(str(key), value)
            # The shorthand "set_fact: name=value": each name has the whole line as its value.
            if str(key).rsplit(".", 1)[-1] in ("set_fact", "action", "local_action") and isinstance(value, str):
                for name in filter(VARIABLE.match, re.findall(r"(?<!\S)(\w+)=", value)):
                    self.setting(name, value)
            if key == "docker_daemon_config" and isinstance(value, dict) and "hosts" in value:
                self.setting("docker_daemon_config.hosts", value["hosts"])
            if key in TASK_LISTS:
                self.tasks(value)
            else:
                self.walk(value)

    def file(self, path, content):
        self.path = path
        if SETTINGS_FILE.search(path) and "/files/" not in path:
            for doc in [json.loads(content)] if path.endswith(".json") else yaml.load_all(content, Loader=Loader):
                # A tasks file is a list of tasks, and a playbook a list of plays.
                plays = isinstance(doc, list) and any(
                    isinstance(d, dict) and ({"hosts", "roles", *TASK_LISTS} & set(d)
                                             or any(str(k).endswith("import_playbook") for k in d)) for d in doc)
                (self.tasks if isinstance(doc, list) and not plays else self.walk)(doc)
            return
        if GRANT_FILE.search(path):
            # Comments count too: sudo reads "#1001 ALL=(ALL) ALL" as a rule.
            self.grants[text([path, content])] = f"{path}, which grants access, changed"
        for line in map(str.strip, content.splitlines()):
            if SCRIPT.search(line) and not line.startswith("#"):
                self.grants[line] = f"{path} has a new line that changes an account ({line[:60]})"


def once(pairs):
    """An object of a JSON file, refused when it gives one name twice."""
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a name is given twice")
    return dict(pairs)


def texts(node, names, empty=(), also=()):
    """Whether NODE holds exactly NAMES, each a string. Those in EMPTY may be
    null, and those in ALSO may be missing."""
    return isinstance(node, dict) and set(node) - set(also) == set(names) and all(
        isinstance(v, str) or v is None and k in empty for k, v in node.items())


def explains_only(path, mode, content):
    """Whether PATH is one of EXPLAINS and is plain data: an ordinary file that is
    neither executable nor a link, and holds the catalogue's fields and no other."""
    if path not in EXPLAINS or mode != "100644":
        return False
    try:
        doc = json.loads(content, object_pairs_hook=once)
    except (ValueError, RecursionError):
        return False
    return (isinstance(doc, dict) and set(doc) == {"schema", "suite", "version", "source", "sections", "checks", "left_out"}
            and doc["schema"] == "backbar.check-catalogue/1" and doc["suite"] == EXPLAINS[path]
            and isinstance(doc["version"], str)
            and texts(doc["source"], ("name", "version", "licence", "notice", "url"))
            and isinstance(doc["sections"], dict) and texts(doc["sections"], doc["sections"])
            and isinstance(doc["checks"], dict) and all(
                texts(c, ("title", "section", "severity", "requires", "why", "fix", "met_by", "met_by_text"),
                      ("severity", "fix", "met_by", "met_by_text"), ("needs", "when_off")) for c in doc["checks"].values())
            and isinstance(doc["left_out"], list) and all(
                texts(x, ("id", "title", "section", "severity", "reason"), ("severity",)) for x in doc["left_out"]))


def allows_less(name, old, new):
    """Whether the change only takes entries out of a list of what is allowed."""
    if not ALLOWS.match(name) or len(old) != 1 or len(new) != 1:
        return False
    old, new = old[0], new[0]
    if isinstance(old, dict) and isinstance(new, dict):
        return all(k in old and (old[k] == v or allows_less(name, [old[k]], [v])) for k, v in new.items())
    # An empty list of accounts sshd may let in lets in every account.
    return isinstance(old, list) and isinstance(new, list) and bool(new or not name.startswith("ssh_")) \
        and all(v in old for v in new)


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
            reasons.append(f"{path}, which decides when a person is asked, changed")
            continue
        if NOT_APPLIED.match(path):
            continue
        old_mode, new_mode, old_blob, new_blob = meta.split()[:4]
        for side, mode, blob in ((before, old_mode, old_blob), (after, new_mode, new_blob)):
            if set(blob) != {"0"}:
                content = git(git_dir, "cat-file", "blob", blob)
                # Texts that were not judged before do not count as known
                # either, so they are reported once the file is more than data.
                if not explains_only(path, mode, content):
                    side.file(path, content)
    reasons += [why for key, why in after.grants.items() if key not in before.grants]
    reasons += [why for key, why in before.guards.items() if key not in after.guards]
    for path, name in sorted({**before.settings, **after.settings}):
        was, now = before.settings.get((path, name)), after.settings.get((path, name))
        if was == now or was and now and allows_less(name, was, now):
            continue
        change = "is no longer set" if now is None else "is set" if was is None else "has a new value"
        reasons.append(f"{name} {change} in {path}")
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
