#!/usr/bin/env python3
"""upgrading-notes: read the classification lines in the upgrade notes.

Each upgrade note is a file of its own in upgrading.d/, named
<YYYY-MM-DD>-<slug>.md, so that pull requests adding notes never touch the
same lines. A note opens with its "##" heading, which starts with the date in
its file name, and carries exactly one line of the form

    Auto-apply: yes
    Auto-apply: no — <the operator action>

"yes" means a server may apply the host layer for this note by itself, with
no person acting first. "no" means a person must act before (or instead of)
the unattended site play, and the text after the dash names the action. The
action is something only a person can do: approving new access, a data change
that cannot be undone, spending, or a choice about one server. A note without
the line is an error, never a "yes".

The heading identifies a note: a server compares the headings of the scaffold
it last applied with those of the scaffold it has deployed, so a heading must
never change once merged. The notes are read newest first, in reverse order
of file name. Within one date the order carries no meaning; the numbered
names (2026-12-06-01-...) keep the order the notes had in the single file.

Until December 2026 the notes were "##" entries in UPGRADING.md, after the
introduction's first line of "---", newest first. That file is now a short
introduction, and a dated entry in it is an error. A scaffold commit from
before the change is still read in the old layout, so a server can compare
the scaffold it last applied with one in either layout.

    upgrading-notes.py check [ROOT]
        Fail when a note lacks the line, carries it twice, or carries a value
        other than the two forms above, when a heading repeats, when a file
        name or heading breaks the rules above, or when UPGRADING.md carries
        a dated entry. ROOT is the scaffold checkout (default ".").

    upgrading-notes.py show [--since YYYY-MM-DD] [ROOT]
        Print the notes newest first, each followed by a blank line; with
        --since, only the notes dated on or after that day.

    upgrading-notes.py new OLD_REV NEW_REV
        Print, as JSON, the notes at NEW_REV (a commit in the repository in
        the current directory) whose heading is not at OLD_REV ("-" for
        none): [{"heading": ..., "auto_apply": true|false, "action": ...}].
        Fails (exit 1) if the notes at NEW_REV do not pass "check".

    upgrading-notes.py pr-check BASE [HEAD]
        For a pull request: run "check" on the notes at HEAD; fail when a
        heading at the merge base of BASE and HEAD is gone at HEAD; and, when
        the diff against the merge base touches the host layer (see
        HOST_LAYER below), require the pull request to add at least one file
        to upgrading.d/ with a new heading. A pull request whose author,
        given in PR_AUTHOR, is one of the Renovate identities in
        RENOVATE_AUTHORS (space-separated; default "renovate[bot]") is exempt
        from that requirement: Renovate changes only digest and version pins.
        A change to a file in TRUST_FILES (vps-host-apply) needs a note
        wherever the file lives. A change that adds access
        (scripts/host/access-widening.py) needs a new note that says
        "Auto-apply: no". A new "Auto-apply: no" note fails when its only
        action is to review the change and run the apply (idle_action below),
        because a server does that by itself.

    upgrading-notes.py plan --git-dir DIR --applied A --deployed D
                            --scaffold RELEASE_SCAFFOLD
        For vps-host-apply, on the box, as root: decide whether a person must
        act before the host layer moves from scaffold A to scaffold D. Reads
        the changed files from the git directory DIR (root's scaffold mirror),
        A's notes from DIR in either layout, and D's notes and
        ansible/host-apply-needs-person.tsv from RELEASE_SCAFFOLD. Prints JSON:
        {"reasons": [...], "actions": [...], "gated": [...],
        "gated_roles": [...]}. Any reason means a person must act; "actions"
        are the new notes' "Auto-apply: no" texts, newest first. "gated" are
        the reasons that come from host-apply-needs-person.tsv alone, and
        "gated_roles" the roles their changed files belong to ("ALL" for a
        file outside a role): when every reason is gated, vps-host-apply asks
        a check run whether those roles change anything on the server
        (scripts/host/gated-changes.py). Exits 0 whenever it could decide,
        and the reasons then say why not.

Only the standard library is used, and nothing in a note is ever evaluated
or passed to a shell.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
import sys

LINE = re.compile(r"^Auto-apply:\s*(.*?)\s*$")
NO = re.compile(r"^no\s+—\s+(\S.*)$")
NOTES_DIR = "upgrading.d"
INDEX = "UPGRADING.md"
NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})-[a-z0-9][a-z0-9-]*\.md$")
DATED = re.compile(r"^## \d{4}-\d{2}-\d{2}")
HOW_TO_MOVE = ("move it, unchanged from its '## ' heading to its last line, into a new file "
               f"{NOTES_DIR}/<YYYY-MM-DD>-<slug>.md (docs/12, \"Writing an upgrade note\")")

# Paths whose change reaches a server only through a site play.
HOST_LAYER = re.compile(r"^ansible/")
NOT_HOST_LAYER = [
    re.compile(r"^ansible/audit-[^/]+\.yml$"),
    re.compile(r"^ansible/files/"),
    re.compile(r"^ansible/inventory/"),
    re.compile(r"^ansible/host-expectations\.tsv$"),
    re.compile(r"^ansible/host-apply-needs-person\.tsv$"),
    re.compile(r"^ansible/roles/[^/]+/files/test_[^/]+$"),
]
NEEDS_PERSON = "ansible/host-apply-needs-person.tsv"
HOST_APPLY = "ansible/roles/host-apply/files/vps-host-apply"


def is_host_layer(path: str) -> bool:
    return bool(HOST_LAYER.match(path)) and not any(x.match(path) for x in NOT_HOST_LAYER)


def _scan(text: str, intro: bool = True):
    """Walk a text once. Returns the entries, each [line, heading,
    [(line, value)]], every "##" heading outside fences (after the
    introduction's first "---" line when intro is true); the line numbers of
    Auto-apply lines before the first entry; and, when intro is false, the
    line numbers of any other text before the first heading."""
    entries: list[list] = []
    stray: list[int] = []
    lead: list[int] = []
    in_fence = False
    fragment = not intro
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            in_fence = not in_fence
            if fragment and not entries:
                lead.append(n)
            continue
        if in_fence:
            if fragment and not entries:
                lead.append(n)
            continue
        if intro:
            if line.strip() == "---":
                intro = False
            elif LINE.match(line):
                stray.append(n)
            continue
        if line.startswith("## "):
            entries.append([n, line[3:].strip(), []])
            continue
        m = LINE.match(line)
        if m and entries:
            entries[-1][2].append((n, m.group(1)))
        elif m and fragment:
            stray.append(n)
        elif fragment and not entries and line.strip():
            lead.append(n)
    return entries, stray, lead


def _classify(raw: list[tuple[str, int, str, list]], errors: list[str]) -> list[dict]:
    """The classified notes, in the order given; problems are appended to
    errors. raw holds (where, line, heading, [(line, value)]), and "where"
    prefixes each message's line number."""
    seen = set()
    out = []
    for where, n0, heading, values in raw:
        if heading in seen:
            errors.append(f"{where}{n0}: the heading '{heading}' appears twice; headings identify entries")
        seen.add(heading)
        if not values:
            errors.append(f"{where}{n0}: '{heading}' has no 'Auto-apply:' line")
            continue
        if len(values) > 1:
            errors.append(f"{where}{n0}: '{heading}' has more than one 'Auto-apply:' line")
            continue
        n, value = values[0]
        if value == "yes":
            out.append({"heading": heading, "auto_apply": True, "action": ""})
            continue
        m = NO.match(value)
        if not m:
            errors.append(f"{where}{n}: 'Auto-apply: {value}' must be 'yes' or 'no — <the operator action>'")
            continue
        out.append({"heading": heading, "auto_apply": False, "action": m.group(1)})
    return out


class Notes:
    """The notes of one scaffold commit: the raw headings in order, newest
    first; the classified notes; the problems found; the file holding each
    heading; and the layout ("fragments", "file" or "none")."""

    def __init__(self, raw, errors, files, layout):
        self.raw = raw
        self.errors = errors
        self.files = files
        self.layout = layout
        self.entries = _classify(raw, errors)

    def headings(self) -> set[str]:
        """Every heading, classified or not: an older file that predates the
        classification lines still names its entries."""
        return {h for _, _, h, _ in self.raw}


# --- the old layout: every entry in UPGRADING.md ------------------------------

def from_old_file(text: str) -> Notes:
    entries, stray, _ = _scan(text)
    errors = [f"line {n}: an Auto-apply line in the introduction, before the first '---'" for n in stray]
    return Notes([("line ", n, h, v) for n, h, v in entries], errors, {}, "file")


def headings(text: str) -> set[str]:
    """Every entry's heading in an old-layout UPGRADING.md."""
    return from_old_file(text).headings()


def parse(text: str) -> tuple[list[dict], list[str]]:
    """The entries of an old-layout UPGRADING.md in order, and the problems
    found."""
    notes = from_old_file(text)
    return notes.entries, notes.errors


# --- the current layout: one file per note in upgrading.d/ --------------------

def index_errors(text: str) -> list[str]:
    """A dated entry left in UPGRADING.md, as a pull request from before the
    change adds one."""
    errors = []
    in_fence = False
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and DATED.match(line):
            errors.append(f"{INDEX} line {n}: '{line[3:].strip()}' is an upgrade note in {INDEX}; {HOW_TO_MOVE}")
    return errors


def from_fragments(files: dict[str, str | None], index: str | None) -> Notes:
    """files maps each name in upgrading.d/ to its text, or to None when it
    is not a regular file; index is UPGRADING.md's text, if it exists."""
    errors: list[str] = []
    raw = []
    owner: dict[str, str] = {}
    for name in sorted(files, reverse=True):
        text = files[name]
        where = f"{NOTES_DIR}/{name}"
        m = NAME.match(name)
        if not m:
            errors.append(f"{where}: a note's file name must be <YYYY-MM-DD>-<slug>.md, the slug in lower-case letters, digits and hyphens")
            continue
        if text is None:
            errors.append(f"{where}: not a regular file")
            continue
        entries, stray, lead = _scan(text, intro=False)
        if lead or not entries:
            errors.append(f"{where}: a note must open with its '## {m.group(1)} — <title>' heading")
            continue
        if stray:
            errors.append(f"{where} line {stray[0]}: an Auto-apply line before the heading")
        if len(entries) > 1:
            errors.append(f"{where} line {entries[1][0]}: a second '##' heading; each note is a file of its own")
            continue
        n, heading, values = entries[0]
        if not heading.startswith(m.group(1)):
            errors.append(f"{where} line {n}: the heading must start with the file name's date, {m.group(1)}")
        raw.append((f"{where} line ", n, heading, values))
        owner.setdefault(heading, name)
    if index is not None:
        errors += index_errors(index)
    return Notes(raw, errors, owner, "fragments")


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def load_dir(root: str) -> Notes:
    """The notes of a scaffold checkout or release export, in the current
    layout only: this script ships beside them."""
    d = os.path.join(root, NOTES_DIR)
    if not os.path.isdir(d) or os.path.islink(d):
        return Notes([], [f"{NOTES_DIR}/ is missing"], {}, "none")
    files: dict[str, str | None] = {}
    for name in os.listdir(d):
        p = os.path.join(d, name)
        files[name] = read(p) if stat.S_ISREG(os.lstat(p).st_mode) else None
    ip = os.path.join(root, INDEX)
    index = read(ip) if os.path.isfile(ip) and not os.path.islink(ip) else None
    return from_fragments(files, index)


def _git_env(git_dir: str | None):
    if not git_dir:
        return ["git"], None
    # Root's mirror: no system or global configuration, no hooks and no
    # replacement objects, as vps-release reads it.
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/nonexistent",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_NO_REPLACE_OBJECTS": "1"}
    return ["git", "--git-dir", git_dir, "-c", "core.hooksPath=/dev/null"], env


def git_bytes(*args: str, git_dir: str | None = None, data: bytes | None = None) -> bytes:
    cmd, env = _git_env(git_dir)
    return subprocess.run(cmd + list(args), check=True, input=data, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env).stdout


def git(*args: str, git_dir: str | None = None) -> str:
    return git_bytes(*args, git_dir=git_dir).decode("utf-8")


def load_rev(rev: str, git_dir: str | None = None) -> Notes:
    """The notes at a commit, in whichever layout it has. Raises
    CalledProcessError when the commit cannot be read."""
    git("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}", git_dir=git_dir)
    try:
        listing = git_bytes("ls-tree", "-z", f"{rev}:{NOTES_DIR}", git_dir=git_dir)
    except subprocess.CalledProcessError:
        try:
            return from_old_file(git("show", f"{rev}:{INDEX}", git_dir=git_dir))
        except subprocess.CalledProcessError:
            return Notes([], [], {}, "none")
    blobs: dict[str, str] = {}
    files: dict[str, str | None] = {}
    for item in listing.split(b"\0"):
        if not item:
            continue
        meta, _, name_b = item.partition(b"\t")
        mode, kind, oid = meta.decode("ascii").split()
        name = name_b.decode("utf-8")
        if kind == "blob" and mode in ("100644", "100755"):
            blobs[name] = oid
        else:
            files[name] = None
    if blobs:
        names = sorted(blobs)
        out = git_bytes("cat-file", "--batch", git_dir=git_dir,
                        data="".join(blobs[n] + "\n" for n in names).encode("ascii"))
        # Each object comes back as "<oid> blob <size>\n<content>\n".
        pos = 0
        for name in names:
            nl = out.index(b"\n", pos)
            size = int(out[pos:nl].split()[2])
            files[name] = out[nl + 1:nl + 1 + size].decode("utf-8")
            pos = nl + 1 + size + 1
    try:
        index = git("show", f"{rev}:{INDEX}", git_dir=git_dir)
    except subprocess.CalledProcessError:
        index = None
    return from_fragments(files, index)


# --- commands -------------------------------------------------------------------

def report(notes: Notes) -> bool:
    for e in notes.errors:
        print(f"upgrading-notes: {INDEX}: {e}" if e.startswith("line ") else f"upgrading-notes: {e}", file=sys.stderr)
    return not notes.errors


def cmd_check(root: str = ".") -> int:
    notes = load_dir(root)
    if not report(notes):
        return 1
    print(f"upgrading-notes: {NOTES_DIR}: {len(notes.entries)} notes, each classified")
    return 0


def cmd_show(argv: list[str]) -> int:
    since, root = "", "."
    it = iter(argv)
    for a in it:
        if a == "--since":
            since = next(it, "")
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", since):
                print("upgrading-notes: show: --since takes YYYY-MM-DD", file=sys.stderr)
                return 2
        else:
            root = a
    notes = load_dir(root)
    if not report(notes):
        return 1
    d = os.path.join(root, NOTES_DIR)
    for name in sorted(notes.files.values(), reverse=True):
        if name[:10] >= since:
            sys.stdout.write(read(os.path.join(d, name)) + "\n")
    return 0


def cmd_new(old_rev: str, new_rev: str) -> int:
    known = load_rev(old_rev).headings() if old_rev != "-" else set()
    notes = load_rev(new_rev)
    if not report(notes):
        return 1
    print(json.dumps([e for e in notes.entries if e["heading"] not in known]))
    return 0


def trust_globs(rev: str) -> list[str]:
    """The TRUST_FILES globs in vps-host-apply at REV (a bash array: one word
    a line, quotes allowed, comments skipped). Empty when the file is absent at
    REV; raises ValueError when the file is there but the array is not, or is
    empty, because a list that silently reads as empty would let every change
    through."""
    try:
        text = git("show", f"{rev}:{HOST_APPLY}")
    except subprocess.CalledProcessError:
        try:
            git("cat-file", "-e", f"{rev}:{HOST_APPLY}")
        except subprocess.CalledProcessError:
            return []
        raise ValueError(f"{HOST_APPLY} at {rev} could not be read")
    m = re.search(r"^TRUST_FILES=\(\n(.*?)^\)", text, re.S | re.M)
    if not m:
        raise ValueError(f"{HOST_APPLY} at {rev} has no TRUST_FILES=( ... ) block this check can read")
    globs: list[str] = []
    for line in m.group(1).splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            globs.extend(shlex.split(line))
    if not globs:
        raise ValueError(f"{HOST_APPLY} at {rev} has an empty TRUST_FILES list")
    return globs


def on_boundary_list(path: str, globs: list[str]) -> bool:
    """Whether PATH matches a TRUST_FILES glob (bash's [[ $p == $glob ]]: a * also crosses a slash)."""
    return any(fnmatch.fnmatchcase(path, g) for g in globs)


# The parts of an "Auto-apply: no" action that give a person nothing to do that
# the server cannot: reading the change, starting the apply, and saying why.
IDLE = re.compile(
    r"^(?:(?:and|then|please|first)\s+)*(?:$|"
    r"(?:run |apply (?:it |the change |this )?with |before applying it with )?`?(?:sudo )?vps-host-apply --notes-done`?(?: (?:after|once|when) .*)?$|"
    r"(?:review|read|inspect)(?: first| .*\b(?:change|update|bump|release|diff|tasks?|scripts?|role|gate)\b.*)?$|check the changes?$|"
    r"(?:apply|run) the (?:site|host) (?:play|update)$|"
    r"(?:after|once|when|before) (?:the |this |it )?(?:\w+ ){0,2}(?:deploy|deploys|deployed|deployment|updating|applying)(?: it)?$|"
    r"(?:which|so the server|this change|this|the host|the [\w-]+ role) (?:(?:touches|enforces|holds|asks|checks|installs)\b|"
    r"changes (?:[\w-]+ ){1,3}(?:classifier|files?|gate|role|rules?|scripts?)\b))", re.I)


def idle_action(action: str) -> bool:
    """Whether a note's action asks only for a review and the apply itself. It
    is a check on wording, so it catches the habit and not every phrasing."""
    parts = re.split(r"[.;:,]\s+|[.;:,]$|"
                     r"\s+(?:and|then)\s+(?=(?:run|apply|check|review|read)\b|\w+ (?:the|your|a|an|each|every|it|its)\b)", action.strip())
    return all(IDLE.match(p.strip()) for p in parts if p is not None)


def added_access(base: str, head: str) -> list[str]:
    """Why the change adds access, by the rule a server applies to it."""
    rule = os.path.join(os.path.dirname(os.path.abspath(__file__)), "host", "access-widening.py")
    run = subprocess.run([sys.executable, "-I", "-B", rule, "--git-dir", git("rev-parse", "--absolute-git-dir").strip(),
                          base, head], capture_output=True, text=True)
    if run.returncode == 0:
        return []
    return run.stdout.splitlines() or ["the change could not be judged"]


def cmd_pr_check(base: str, head: str = "HEAD") -> int:
    rc = 0
    notes = load_rev(head)
    if notes.layout != "fragments":
        print(f"upgrading-notes: {head} has no {NOTES_DIR}/ directory", file=sys.stderr)
        return 1
    if not report(notes):
        rc = 1
    mb = git("merge-base", base, head).strip()
    base_headings = load_rev(mb).headings()
    for h in sorted(base_headings - notes.headings()):
        print(f"upgrading-notes: the note '{h}' is gone or its heading changed. Servers identify a note "
              "by its heading, so a merged heading must stay as it is.", file=sys.stderr)
        rc = 1
    changed = [p for p in git("diff", "--name-only", f"{mb}..{head}").splitlines() if p]
    try:
        globs = sorted(set(trust_globs(mb)) | set(trust_globs(head)))
    except ValueError as err:
        print(f"upgrading-notes: {err}", file=sys.stderr)
        return 1
    # A change to a TRUST_FILE (vps-host-apply) alters what a server enforces,
    # wherever the file lives, so it needs a note of its own.
    boundary_paths = [p for p in changed if on_boundary_list(p, globs)]
    host = [p for p in changed if is_host_layer(p) or p in boundary_paths]
    if not host:
        print("upgrading-notes: no host-layer change; no entry required")
        return rc
    author = os.environ.get("PR_AUTHOR", "")
    renovate = os.environ.get("RENOVATE_AUTHORS", "renovate[bot]").split()
    if author and author in renovate:
        print(f"upgrading-notes: a Renovate pull request ({author}) moves pins only; no entry required")
        return rc
    added_files = {os.path.basename(p) for p in git(
        "diff", "--name-only", "--diff-filter=A", f"{mb}..{head}", "--", f"{NOTES_DIR}/").splitlines() if p}
    added = {h for h, name in notes.files.items() if name in added_files} - base_headings
    if not added:
        print("upgrading-notes: this change reaches servers through the site play, so it needs a new note,", file=sys.stderr)
        print(f"a new file {NOTES_DIR}/<YYYY-MM-DD>-<slug>.md with an 'Auto-apply:' line (docs/12).", file=sys.stderr)
        print("The host-layer files changed are:", file=sys.stderr)
        for p in host[:20]:
            print(f"  {p}", file=sys.stderr)
        return 1
    print(f"upgrading-notes: new entries: {', '.join(sorted(added))}")
    asks = [e for e in notes.entries if e["heading"] in added and not e["auto_apply"]]
    for e in asks:
        if idle_action(e["action"]):
            print(f"upgrading-notes: the note '{e['heading']}' says 'Auto-apply: no', but its only action is to review "
                  "the change and apply it. A server applies an official release by itself, so say 'Auto-apply: yes', "
                  "or name what only a person can do (docs/12, \"Writing an upgrade note\").", file=sys.stderr)
            rc = 1
    access = added_access(mb, head)
    if access and not asks:
        print("upgrading-notes: this change adds access, which only a person approves, so it needs a note that says "
              "'Auto-apply: no' and says what access to approve:", file=sys.stderr)
        for why in access[:20]:
            print(f"  {why}", file=sys.stderr)
        rc = 1
    return rc


def load_needs_person(path: str) -> list[tuple[str, str]]:
    rows = []
    for n, raw in enumerate(read(path).splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        pat, sep, reason = raw.partition("\t")
        if not sep or not pat.strip() or not reason.strip():
            raise ValueError(f"{path} line {n}: expected 'GLOB<TAB>REASON'")
        rows.append((pat.strip(), reason.strip()))
    return rows


def cmd_plan(argv: list[str]) -> int:
    opts = {}
    it = iter(argv)
    for a in it:
        if a in ("--git-dir", "--applied", "--deployed", "--scaffold", "--server-git-dir",
                 "--applied-server", "--deployed-server", "--handover-state"):
            opts[a[2:]] = next(it, "")
        else:
            print(f"upgrading-notes: plan: unknown argument {a}", file=sys.stderr)
            return 2
    sha = re.compile(r"^[0-9a-f]{40}$")
    if not (sha.match(opts.get("applied", "")) and sha.match(opts.get("deployed", ""))
            and opts.get("git-dir") and opts.get("scaffold")):
        print("upgrading-notes: plan needs --git-dir, --applied, --deployed and --scaffold", file=sys.stderr)
        return 2
    gd, a, d, sc = opts["git-dir"], opts["applied"], opts["deployed"], opts["scaffold"]
    reasons: list[str] = []
    actions: list[str] = []
    handover = None

    # The reasons that come only from ansible/host-apply-needs-person.tsv, and
    # the roles their files belong to ("ALL" for a file outside any role), so
    # vps-host-apply can ask a check run whether they change this server.
    gated: list[str] = []
    gated_roles: list[str] = []

    def done() -> int:
        result = {"reasons": reasons, "actions": actions,
                  "gated": gated, "gated_roles": gated_roles}
        if handover is not None:
            result["handover"] = handover
        print(json.dumps(result))
        return 0

    try:
        git("merge-base", "--is-ancestor", a, d, git_dir=gd)
    except subprocess.CalledProcessError:
        if "handover-state" not in opts:
            reasons.append(f"the deployed scaffold {d[:7]} does not descend from the applied {a[:7]} (a rollback, or a commit root's mirror lacks)")
            return done()
        try:
            spec = importlib.util.spec_from_file_location("machine_handover", os.path.join(os.path.dirname(__file__), "host", "machine-handover.py"))
            bridge = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(bridge)
            handover = bridge.prove(opts, git, load_rev)
        except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
            print("upgrading-notes: the one-time Machine handover proof was refused", file=sys.stderr)
            return 2
    try:
        changed = [p for p in git("diff", "--name-only", a, d, git_dir=gd).splitlines() if p]
        old = load_rev(a, git_dir=gd)
        ok = old.layout != "none"
    except (subprocess.CalledProcessError, ValueError, UnicodeDecodeError):
        ok = False
    if not ok:
        reasons.append(f"the changes since the applied scaffold {a[:7]} could not be read from root's mirror")
        return done()
    try:
        deployed = load_dir(sc)
    except (OSError, UnicodeDecodeError):
        deployed = Notes([], ["the notes could not be read"], {}, "none")
    # These reasons keep the words they had when the notes lived in
    # UPGRADING.md, so a server's alerts read the same across the change.
    if deployed.errors:
        reasons.append("the deployed scaffold's UPGRADING.md does not classify every entry")
        return done()
    known = old.headings()
    new = [e for e in deployed.entries if e["heading"] not in known]
    for e in new:
        if not e["auto_apply"]:
            actions.append(f"{e['heading'][:120]}: {e['action'][:300]}")
    if actions:
        reasons.append("UPGRADING.md asks a person to act before the play")
    host = [p for p in changed if is_host_layer(p)]
    if host and not new:
        reasons.append(f"the host layer changed ({len(host)} file(s), such as {host[0]}) but no new upgrade note says whether it may be applied unattended")
    try:
        rows = load_needs_person(os.path.join(sc, NEEDS_PERSON))
    except (OSError, ValueError) as e:
        reasons.append(f"the list of changes that need a person could not be read ({e})")
        rows = []
    for pat, why in rows:
        hits = [p for p in changed if fnmatch.fnmatchcase(p, pat)]
        if hits:
            reason = f"{hits[0]} changed, and a change there needs a person: {why}"
            reasons.append(reason)
            gated.append(reason)
            for h in hits:
                m = re.match(r"^ansible/roles/([a-z0-9][a-z0-9_-]*)/", h)
                role = m.group(1) if m else "ALL"
                if role not in gated_roles:
                    gated_roles.append(role)
    return done()


def main(argv: list[str]) -> int:
    if argv and argv[0] == "check" and len(argv) <= 2:
        return cmd_check(*argv[1:])
    if argv and argv[0] == "show":
        return cmd_show(argv[1:])
    if len(argv) == 3 and argv[0] == "new":
        return cmd_new(argv[1], argv[2])
    if len(argv) in (2, 3) and argv[0] == "pr-check":
        return cmd_pr_check(*argv[1:])
    if argv and argv[0] == "plan":
        return cmd_plan(argv[1:])
    print("usage: upgrading-notes.py check [ROOT] | show [--since DAY] [ROOT] | new OLD NEW | pr-check BASE [HEAD] | plan ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
