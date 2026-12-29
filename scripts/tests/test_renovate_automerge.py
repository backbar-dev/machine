#!/usr/bin/env python3
"""Run renovate-automerge.yml's merge step against a table of fake payloads.

The step's shell script and environment are read from the canonical workflow
(server-files/.github/workflows/renovate-automerge.yml) and run with a fake
`gh` on PATH that answers from the case's payloads and records any merge.
Each case says whether the pull request must be merged. Needs bash, jq and
PyYAML.

  python3 scripts/tests/test_renovate_automerge.py
"""
import copy
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / "server-files/.github/workflows/renovate-automerge.yml"
SCAFFOLD_WORKFLOW = ROOT / ".github/workflows/renovate-automerge.yml"
SCAFFOLD_CHECKS = ["Lint (shellcheck, python, playbook syntax)", "Deploy Wrapper", "Deploy Engine", "Molecule Default",
                   "Molecule Backup", "Molecule SSH Socket", "Molecule Deploy Engine", "Molecule First Dry Run", "Backup Integration"]
REPO = "example/server"
MACHINE = "backbar-dev/machine"
BRANCH = "renovate/docker-image-digests"
HEAD = "a" * 40
OLD = "b" * 40
BOT = "uppertoe-fleet-bot[bot]"
ACTIONS = {"slug": "github-actions", "id": 15368}

# The fake gh: each "gh api <path>" answer is looked up in payloads.json by
# the path with its query string removed; --jq is applied with the real jq.
# A path listed in "sequence" answers from its list in turn (the pull request
# read twice). "gh api --method PUT .../merge" and "gh workflow run" are
# recorded in calls.log.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
here = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
log = open(os.path.join(here, "calls.log"), "a")
if args[:2] == ["workflow", "run"]:
    log.write("workflow " + " ".join(args[2:]) + "\n"); sys.exit(0)
assert args[0] == "api", args
args = args[1:]
method, jq_expr, fields, path, raw = "GET", None, [], None, False
while args:
    a = args.pop(0)
    if a == "--method": method = args.pop(0)
    elif a == "--jq": jq_expr = args.pop(0)
    elif a == "-H": raw = args.pop(0) == "Accept: application/vnd.github.raw+json"
    elif a == "-f": fields.append(args.pop(0))
    elif a == "--paginate": pass
    else: path = a
if method == "PUT":
    log.write("merge " + path + " " + " ".join(fields) + "\n"); sys.exit(0)
with open(os.path.join(here, "gh-calls"), "a") as f: f.write(path + "\n")
if len(open(os.path.join(here, "gh-calls")).readlines()) == int(os.environ.get("FAIL_GH", 0)):
    sys.stderr.write("fake gh: this answer fails\n"); sys.exit(1)
key = path.split("?")[0]
payloads = json.load(open(os.path.join(here, "payloads.json")))
if raw:  # a file's text, found by its path and commit
    if path not in payloads["raw"]:
        print('{"message": "Not Found"}'); sys.stderr.write("fake gh: no file " + path + "\n"); sys.exit(1)
    sys.stdout.write(payloads["raw"][path]); sys.exit(0)
seq = payloads.get("sequence", {}).get(key)
if seq is not None:
    count_file = os.path.join(here, "count-" + key.replace("/", "_"))
    n = int(open(count_file).read()) if os.path.exists(count_file) else 0
    open(count_file, "w").write(str(n + 1))
    body = seq[min(n, len(seq) - 1)]
else:
    if key not in payloads["paths"]:
        sys.stderr.write("fake gh: no payload for " + key + "\n"); sys.exit(1)
    body = payloads["paths"][key]
text = json.dumps(body)
if jq_expr:
    out = subprocess.run(["jq", "-r", jq_expr], input=text, capture_output=True, text=True)
    sys.stdout.write(out.stdout); sys.stderr.write(out.stderr); sys.exit(out.returncode)
print(text)
'''


# A jq that counts its calls and fails the one named in FAIL_JQ.
FAKE_JQ = f"""#!/usr/bin/env bash
echo call >>"$FAKE_GH_DIR/jq-calls"
[ "$(grep -c . "$FAKE_GH_DIR/jq-calls")" != "${{FAIL_JQ:-0}}" ] || exit 5
exec {shutil.which("jq")} "$@"
"""


def iso_days_ago(days):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))


def check(cid, name, suite, conclusion="success", status="completed", sha=HEAD, app=ACTIONS):
    return {"id": cid, "name": name, "status": status,
            "conclusion": conclusion if status == "completed" else None,
            "head_sha": sha, "app": dict(app), "check_suite": {"id": suite}}


def base_state():
    pr = {"number": 7, "user": {"login": BOT}, "draft": False,
          "head": {"sha": HEAD, "ref": BRANCH, "repo": {"full_name": REPO}}, "base": {"sha": OLD, "ref": "main"},
          "created_at": iso_days_ago(1), "labels": [],
          "body": "Release notes\n\n### Configuration\n\n🚦 **Automerge**: Enabled.\n"}
    return {
        "pr": pr,
        "files": [{"filename": "docker-compose.yml", "patch": "-a\n+b"}],
        "runs": [
            {"check_suite_id": 100, "path": ".github/workflows/ci.yml", "event": "pull_request", "head_sha": HEAD},
        ],
        "checks": [
            check(1, "ci / Static Checks", 100),
            check(2, "ci / Compose Smoke", 100),
            check(3, "ci / Gateway Chain", 100, conclusion="skipped"),
        ],
        "status": {"total_count": 0, "state": "pending"},
        "compare": {"files": []},
        "head_after": HEAD,
    }


def with_checks(state, fn):
    s = copy.deepcopy(state)
    fn(s)
    return s


def set_check(name, **kw):
    def fn(s):
        for c in s["checks"]:
            if c["name"] == name:
                if kw.get("status") and kw["status"] != "completed":
                    kw.setdefault("conclusion", None)
                c.update(kw)
    return fn


def drop_check(name):
    def fn(s):
        s["checks"] = [c for c in s["checks"] if c["name"] != name]
    return fn


def compose_change(s):
    s["files"] = [{"filename": "apps/roster/docker-compose.yml", "patch": "-a\n+b"}]


def cases():
    b = base_state()
    yield "all required checks passed", b, True
    yield "a required check is missing", with_checks(b, drop_check("ci / Compose Smoke")), False
    for concl in ("skipped", "neutral", "cancelled", "failure", "timed_out", "action_required", "stale"):
        yield f"a required check finished as {concl}", with_checks(b, set_check("ci / Static Checks", conclusion=concl)), False
    yield "a required check is still running", with_checks(b, set_check("ci / Static Checks", status="in_progress")), False
    yield "a required check ran on an older commit", with_checks(b, set_check("ci / Static Checks", head_sha=OLD)), False

    def impostor(s):
        drop_check("ci / Static Checks")(s)
        s["checks"].append(check(9, "ci / Static Checks", 100, app={"slug": "some-app", "id": 4242}))
    yield "the required check comes from another app", with_checks(b, impostor), False

    def other_workflow(s):
        drop_check("ci / Static Checks")(s)
        s["runs"].append({"check_suite_id": 300, "path": ".github/workflows/other.yml", "event": "pull_request", "head_sha": HEAD})
        s["checks"].append(check(9, "ci / Static Checks", 300))
    yield "the required check comes from another workflow file", with_checks(b, other_workflow), False

    def push_run(s):
        s["runs"][0]["event"] = "push"
    yield "the required check comes from a push run", with_checks(b, push_run), False

    def rerun_passed(s):
        set_check("ci / Static Checks", conclusion="failure")(s)
        s["checks"].append(check(10, "ci / Static Checks", 100))
    yield "a re-run passed after a failure (the latest run counts)", with_checks(b, rerun_passed), True

    yield "an optional check failed", with_checks(b, set_check("ci / Gateway Chain", conclusion="failure")), False
    yield "an optional check is still running", with_checks(b, set_check("ci / Gateway Chain", status="queued")), False

    yield ("an app compose change needs no image scan check (the on-box vulnerability scan covers it)",
           with_checks(b, compose_change), True)

    def no_checks(s):
        s["checks"] = []
    yield "no check runs at all", with_checks(b, no_checks), False

    def status_pending(s):
        s["status"] = {"total_count": 1, "state": "pending"}
    yield "a pending commit status (stability window)", with_checks(b, status_pending), False

    def moved_before(s):
        s["pr"]["head"]["sha"] = OLD
    yield "the head moved before the checks were read", with_checks(b, moved_before), False

    def moved_between(s):
        s["head_after"] = OLD
    yield "the head moved between the check and the merge", with_checks(b, moved_between), False

    def other_base(s):
        s["pr"]["base"]["ref"] = "some-branch"
    yield "it goes into a branch other than main", with_checks(b, other_base), False

    def base_moved_to_main(s):
        other_base(s)
        s["base_after"] = {"sha": OLD, "ref": "main"}
    yield "it went into another branch until just before the merge", with_checks(b, base_moved_to_main), False

    def two_bases(s):
        s["listed_first"] = [dict(s["pr"], number=8, base={"sha": OLD, "ref": "some-branch"})]
    yield "the same branch also has a pull request into another branch", with_checks(b, two_bases), True

    def base_moved_between(s):
        s["base_after"] = {"sha": OLD, "ref": "some-branch"}
    yield "its base moved between the check and the merge", with_checks(b, base_moved_between), False

    def many_files(s):
        s["files"] = [{"filename": f"docs/{n}.md", "patch": "-a\n+b"} for n in range(3000)]
    yield "it changes as many files as GitHub lists", with_checks(b, many_files), False

    def not_marked(s):
        s["pr"]["body"] = "Notes quote 🚦 **Automerge**: Enabled.\n\n### Configuration\n\n🚦 **Automerge**: Disabled.\n"
    yield "Renovate did not mark it for automerge", with_checks(b, not_marked), False

    def malformed(s):
        s["required"] = "ci / Static Checks .github/workflows/ci.yml\n"
    yield "a REQUIRED_CHECKS line that cannot be read", with_checks(b, malformed), False

    def empty_list(s):
        s["required"] = "\n"
    yield "an empty REQUIRED_CHECKS", with_checks(b, empty_list), False

    # The heads of a staged pull request that has been open 20 days, newest
    # first: the days since each was pushed, and the digest it proposes.
    def staged(*heads, **run):
        def fn(s):
            s["pr"].update(labels=[{"name": "staged-by-pr-age"}], created_at=iso_days_ago(20))
            s["heads"] = {}
            for n, (days, digest) in enumerate(heads):
                sha = HEAD if n == 0 else f"{n:040x}"
                s["heads"][sha] = {"files": [{"filename": ".github/workflows/ci.yml", "patch":
                                              f"@@ -{n},1 @@\n-x:1@sha256:{'0' * 64}\n+x:1@sha256:{digest * 64}"}]}
                # A later run of the same head does not move the clock either way.
                s["runs"] += [dict({"check_suite_id": 500 + 10 * n + k, "path": ".github/workflows/x.yml",
                                    "event": "pull_request", "head_sha": sha, "created_at": iso_days_ago(at),
                                    "head_repository": {"full_name": REPO}}, **run) for k, at in enumerate((days / 2, days))]
        return with_checks(b, fn)

    yield "a staged digest proposed 3 days of 14", staged((3, "1")), False
    yield "a staged digest proposed 15 days, every check passed", staged((15, "1")), True
    yield "a staged digest replaced on day 13", staged((1, "2"), (14, "1")), False
    yield "a staged digest replaced a few hours ago in an old pull request", staged((0.1, "2"), (5, "1"), (20, "1")), False
    yield "a staged digest rebased every day keeps its clock", staged(*((d, "1") for d in range(16))), True
    yield "a staged digest replaced on day 1 and rebased since", staged((0, "2"), (9, "2"), (18, "2"), (19, "1")), True
    yield "a staged digest that went and came back", staged((1, "1"), (3, "2"), (19, "1")), False
    yield "a staged digest known only from another repository's branch", staged(
        (15, "1"), head_repository={"full_name": "someone/server"}), False

    old = staged((1, "1"), (15, "1"))
    yield "a staged digest whose earlier head cannot be read", with_checks(old, lambda s: s["heads"].pop(f"{1:040x}")), False
    yield "a staged digest whose own head cannot be read", with_checks(old, lambda s: s["heads"].pop(HEAD)), False
    yield "a staged digest whose diff GitHub leaves out", with_checks(old, lambda s: s["heads"][HEAD]["files"][0].pop("patch")), False
    yield "a staged digest whose diff is cut short", with_checks(old, lambda s: s["heads"][HEAD].update(files=s["heads"][HEAD]["files"] * 300)), False
    yield "a staged digest with no dated run", with_checks(old, lambda s: s.update(runs=s["runs"][:1])), False
    yield "a staged digest with a run that has no date", staged((15, "1"), created_at=None), False
    yield "a staged pull request that adds no digest", with_checks(old, lambda s: [
        h["files"][0].update(patch="-x:1\n+x:2") for h in s["heads"].values()]), False
    yield "a staged digest proposed 15 days with a failed check", with_checks(staged((15, "1")), set_check("ci / Static Checks", conclusion="failure")), False

    def gateway(s):
        s["files"] = [{"filename": "apps/auth/docker-compose.yml", "patch": ""}]
    yield "it changes the sign-in gateway", with_checks(b, gateway), False

    def gateway_renamed(s):
        s["files"] = [{"filename": "docs/old.md", "previous_filename": "apps/auth/README.md", "status": "renamed"}]
        set_check("ci / Gateway Chain", conclusion="success")(s)
    yield "it moves a file out of the sign-in gateway", with_checks(b, gateway_renamed), False
    for image in ("ghcr.io/uppertoe/vps-scaffold-auth", "ghcr.io/backbar-dev/interlock"):
        def gateway_reference(s, image=image):
            s["files"] = [{"filename": "apps/other/docker-compose.yml", "patch": f"+ image: {image}:latest"}]
        yield f"it changes a gateway reference outside auth paths: {image}", with_checks(b, gateway_reference), False


def version_cases():
    """An image's new version merges only for an app with an update test."""
    b = base_state()
    old, new, moved = "a/tool:v1.2.3@sha256:" + "1" * 64, "a/tool:v1.3.0@sha256:" + "2" * 64, "a/tool:v1.2.3@sha256:" + "3" * 64

    def change(patch, contents=(), name="apps/alerts/docker-compose.yml", more=()):
        def fn(s):
            s["files"] = [{"filename": name, "patch": patch}, *more]
            s["contents"] = contents
        return with_checks(b, fn)
    version = f"@@ -1,3 +1,3 @@\n   alerts:\n-    image: {old}\n+    image: {new}\n     init: true"
    test = ["apps/alerts/test-update.sh"]
    yield "a new image version in an app with an update test", change(version, test), True
    yield "a new image version in an app without one", change(version), False
    yield "a new image version when only another app has a test", change(version, ["apps/other/test-update.sh"]), False
    yield "a new image version in quotes, without a test", change(version.replace(old, f'"{old}"').replace(new, f'"{new}"')), False
    yield "a new image version in the server's own Compose file", change(version, name="docker-compose.yml"), False
    yield "a new digest needs no update test", change(version.replace(new, moved)), True
    yield "a Compose change whose diff is missing, without a test", change(None), False
    yield "a Compose change whose diff is missing, with a test", change(None, test), True
    for label, extra in (("changes", {"filename": "apps/alerts/test-update.sh", "patch": "-a\n+b"}),
                         ("renames", {"filename": "apps/alerts/old.sh", "previous_filename": "apps/alerts/test-update.sh"})):
        yield f"a new image version in a pull request that also {label} the test", change(version, test, more=[extra]), False
    yield ("a new digest in a pull request that also changes the test",
           change(version.replace(new, moved), test, more=[{"filename": "apps/alerts/test-update.sh", "patch": "-a\n+b"}]), True)
    other = {"filename": "apps/other/docker-compose.yml", "patch": version}
    yield "two apps move and only the first has a test", change(version, test, more=[other]), False
    yield "a Compose file GitHub calls compose.yaml, without a test", change(version, name="apps/alerts/compose.yaml"), False

    def by_person(s):
        s["pr"]["user"] = {"login": "someone"}
        s["pr"]["body"] = ""
    yield "a person's own pull request may take a version without a test", with_checks(change(version), by_person), True


OLD_SHA, NEW_SHA = "1" * 40, "2" * 40


def pin(action="actions/checkout", sha=OLD_SHA, version="v7.0.1", lead="      - "):
    return f"{lead}uses: {action}@{sha} # {version}"


def workflow(patch, name=".github/workflows/ci.yml", **more):
    lines = (patch or "").split("\n")
    return {"filename": name, "patch": patch, "status": "modified", "additions": sum(x[:1] == "+" for x in lines),
            "deletions": sum(x[:1] == "-" for x in lines), **more}


IMAGE = "aquasec/trivy"


def image(old=IMAGE, new=None, tag="1", digest="2" * 64, end=" \\"):
    return f"-            {old}:1@sha256:{'1' * 64} \\\n+            {new or old}:{tag}@sha256:{digest}{end}"


def blob(text):
    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def bump_cases():
    """A scaffold bump brings the scaffold's own copies of the workflows."""
    folder = ".github/workflows/"
    ci, gate, scan, own = (folder + n for n in ("ci.yml", "renovate-automerge.yml", "codeql.yml", "own.yml"))
    source = {ci: "jobs:\n  ci:\n    uses: SCAFFOLD_REPO/.github/workflows/server-ci.yml@SCAFFOLD_COMMIT\n",
              gate: "the gate\n", scan: "scan\n", own: "own\n", folder + "seed.yml": "seed\n", folder + "old.yml": "old\n"}
    manifest = (f"# exact {own}\nref      {ci}\nexact    {gate}\noptional {scan}\nexact    scripts/setup.sh\n"
                f"seed     {folder}seed.yml\nretired  {folder}old.yml\n")

    def filled(commit=NEW_SHA, repo=MACHINE):
        return source[ci].replace("SCAFFOLD_REPO", repo).replace("SCAFFOLD_COMMIT", commit)

    def move(old=OLD_SHA, new=NEW_SHA, **more):
        return {"filename": "scaffold", "status": "modified", "additions": 1, "deletions": 1, "sha": new,
                "patch": f"@@ -1 +1 @@\n-Subproject commit {old}\n+Subproject commit {new}", **more}

    def copy_of(name, text=None, **more):
        return workflow(more.pop("patch", "-a\n+b"), name, sha=blob(source[name] if text is None else text), **more)
    call = copy_of(ci, filled())
    on_main, forward = f"{NEW_SHA}...main", f"{OLD_SHA}...{NEW_SHA}"
    machine = {on_main: {"behind_by": 0, "status": "ahead"}, forward: {"behind_by": 0, "status": "ahead"}}
    raw = {f"repos/{MACHINE}/contents/server-files/{n}?ref={NEW_SHA}": text for n, text in {**source, "MANIFEST": manifest}.items()}
    # GitHub reads an empty ref as the default branch.
    raw.update({k.replace(NEW_SHA, ""): text for k, text in raw.items()})

    def without(name):
        return {k: v for k, v in raw.items() if f"/server-files/{name}?" not in k}
    table = [
        ("its caller", [move(), call], {}, True),
        ("its caller and a new gate", [move(), call, copy_of(gate)], {}, True),
        ("an optional copy", [move(), call, copy_of(scan)], {}, True),
        ("a copy too large for GitHub to show", [move(), call, copy_of(gate, patch=None)], {}, True),
        ("no workflow", [move()], {}, True),
        ("no workflow, to a commit off main", [move()], {"machine": {**machine, on_main: {"behind_by": 1, "status": "diverged"}}}, False),
        ("a copy with one more line", [move(), call, copy_of(gate, "the gate\nx\n")], {}, False),
        ("a caller that names another commit", [move(), copy_of(ci, filled(OLD_SHA))], {}, False),
        ("a caller that names another repository", [move(), copy_of(ci, filled(repo="evil/machine"))], {}, False),
        ("a caller that is not filled in", [move(), copy_of(ci)], {}, False),
        ("a workflow of the server's own", [move(), call, copy_of(own)], {}, False),
        ("a seeded file, which a server may edit", [move(), call, copy_of(folder + "seed.yml")], {}, False),
        ("a retired file", [move(), call, copy_of(folder + "old.yml")], {}, False),
        ("a bad file after a good one", [move(), call, copy_of(own), copy_of(gate)], {}, False),
        ("a copy that is new", [move(), call, copy_of(gate, status="added")], {}, False),
        ("a copy that is removed", [move(), call, copy_of(gate, status="removed")], {}, False),
        ("a copy that is renamed", [move(), call, copy_of(gate, previous_filename=folder + "x.yml")], {}, False),
        ("a commit off main", [move(), call], {"machine": {**machine, on_main: {"behind_by": 1, "status": "diverged"}}}, False),
        ("a commit GitHub does not find", [move(), call], {"machine": {forward: machine[forward]}}, False),
        ("an earlier commit", [move(), call], {"machine": {**machine, forward: {"behind_by": 3, "status": "behind"}}}, False),
        ("an old commit GitHub does not find", [move(), call], {"machine": {on_main: machine[on_main]}}, False),
        ("a list of copies that cannot be read", [move(), call], {"raw": without("MANIFEST")}, False),
        ("a copy that cannot be read", [move(), call, copy_of(gate)], {"raw": without(gate)}, False),
        ("a copy that cannot be read, which holds GitHub's answer",
         [move(), call, copy_of(gate, '{"message": "Not Found"}\n')], {"raw": without(gate)}, False),
        ("a submodule whose commit is not the one shown", [move(sha="3" * 40), call], {}, False),
        ("a scaffold that becomes a folder", [move(status="removed", patch=f"@@ -1 +0,0 @@\n-Subproject commit {OLD_SHA}"),
                                              {"filename": "scaffold/x", "patch": "+x", "status": "added"}, call], {}, False),
        ("another submodule renamed to scaffold", [move(status="renamed", previous_filename="other"), call], {}, False),
        ("a file inside scaffold", [{"filename": "scaffold/x", "patch": "+x", "status": "added"}], {}, False),
        ("a scaffold that moves elsewhere", [move(filename="other", previous_filename="scaffold"), call], {}, False),
        ("the caller alone", [call], {}, False),
        ("a gate alone, as the scaffold supplies it", [copy_of(gate)], {}, False),
    ]
    for label, files, more, want in table:
        yield f"server: a scaffold bump with {label}", {**base_state(), "files": files, "machine": machine, "raw": raw, **more}, want
    # What check-server-files.sh --fix renders again for the new release.
    routes = [workflow("-a\n+b", f".generated/caddy/{n}") for n in ("apps.caddy", "networks.yml")]
    pinned = f"    image: example.org/audits:2@sha256:{'1' * 64}"
    def rendered(patch, name="apps/audits/docker-compose.yml"):
        return workflow(patch, name)
    status = {"status": {"total_count": 1, "state": "failure"}}
    for label, files, more, want in [
        ("rendered routes", routes, {}, True),
        ("rendered routes and a rendered copy", [*routes, rendered("-a\n+b", "apps/audits/audits.caddy"), rendered(f" {pinned}\n-a\n+b")], {}, True),
        ("a rendered copy whose image line moves", [rendered(f"-{pinned}\n+{pinned}\n+b")], {}, True),
        ("a rendered copy whose image line gains quotes", [rendered(f"-{pinned}\n+" + pinned.replace("example", '"example') + '"')], {}, True),
        ("a rendered copy with another image version", [rendered(f"-{pinned}\n+" + pinned.replace(":2@", ":3@"))], {}, False),
        ("a rendered copy whose diff GitHub leaves out", [rendered(None)], {}, False),
        ("a rendered copy whose diff GitHub leaves out, with an update test", [rendered(None)], {"contents": ["apps/audits/test-update.sh"]}, True),
        ("large rendered routes whose diff GitHub leaves out", [workflow(None, ".generated/caddy/apps.caddy")], {}, True),
        ("rendered files and a failed status", routes, status, False),
        ("a change to the access summary, on a new head with no failed status",
         [*routes, workflow("-a\n+b", ".generated/caddy/route-access.tsv")], {}, False),
        ("a rendered copy of the sign-in gateway", [rendered("-a\n+b", "apps/auth/docker-compose.yml")], {}, False),
    ]:
        yield f"server: a scaffold bump with {label}", {**base_state(), "files": [move(), call, *files], "machine": machine, "raw": raw, **more}, want
    s = {**base_state(), "files": [move(), copy_of(own)]}
    s["pr"]["user"] = {"login": "someone"}
    s["pr"]["body"] = ""
    yield "server: a person's scaffold bump with a workflow of the server's own", s, True


def access_cases():
    """The bot's change to the access summary waits for a person, on any head commit."""
    kept = ".generated/caddy/apps.caddy"
    for make in (base_state, scaffold_state):
        where = "server" if make is base_state else "scaffold"
        for name in ("caddy/route-access.tsv", "caddy/app-roles.tsv", "caddy/auth-two/app-roles.tsv", "app-roles.tsv"):
            path = f".generated/{name}"
            for label, change in (("changes", workflow("-a\n+b", path)), ("changes, with no diff shown,", workflow(None, path)),
                                  ("adds", workflow("+b", path, status="added")), ("removes", workflow("-a", path, status="removed")),
                                  ("renames", workflow(None, ".generated/caddy/x.tsv", previous_filename=path, status="renamed")),
                                  ("renames a file to", workflow(None, path, previous_filename=kept, status="renamed"))):
                yield f"{where}: the bot {label} {path}, and no status failed", dict(make(), files=[change]), False
        for path in (kept, ".generated/caddy/app-uids.tsv", "docs/route-access.tsv", ".generated/caddy/app-roles.tsv.md",
                     ".generated/caddy/old-app-roles.tsv"):
            yield f"{where}: the bot changes {path}", dict(make(), files=[workflow("-a\n+b", path)]), True
        s = dict(make(), files=[workflow("-a\n+b", ".generated/caddy/app-roles.tsv")])
        s["pr"]["user"] = {"login": "someone"}
        s["pr"]["body"] = ""
        yield f"{where}: a person changes the access summary", s, True


def author_cases():
    """Every bot's pull requests follow the bot rules, and a person's do not."""
    held = {"the sign-in gateway": {"filename": "apps/auth/x.yml", "patch": "-a\n+b"},
            "the access summary": workflow("-a\n+b", ".generated/caddy/app-roles.tsv"),
            "a workflow": workflow("-a\n+b")}
    users = [({"login": BOT, "type": "Bot"}, True), ({"login": "renovate[bot]", "type": "Bot"}, True),
             ({"login": "another-app[bot]", "type": "Bot"}, True), ({"login": BOT, "type": "User"}, True),
             ({"login": "someone", "type": "User"}, False)]
    for user, bot in users:
        def by(body=None, user=user, **more):
            s = dict(base_state(), **more)
            s["pr"]["user"] = user
            set_check("ci / Gateway Chain", conclusion="success")(s)
            if body is not None:
                s["pr"]["body"] = body
            return s
        who = f"{user['login']} ({user['type']})"
        yield f"{who}: an ordinary change marked for automerge", by(), True
        yield f"{who}: an ordinary change that is not marked", by(""), not bot
        for label, change in held.items():
            yield f"{who} changes {label}", by(files=[change]), not bot


def long_diff_cases():
    """The gate reads the whole diff before it searches it."""
    long = "\n".join(f"+line {n:06d} of a long file" for n in range(12000))
    assert len(long) > 200_000
    other = {"filename": "docs/b.md", "patch": long}
    for image in ("ghcr.io/uppertoe/vps-scaffold-auth", "ghcr.io/backbar-dev/interlock"):  # retired-term-ok: the gate still looks for the old name
        named = {"filename": "docs/a.md", "patch": f"+ {image}"}
        for label, files in (("first", [named, other]), ("last", [other, named]),
                             ("at the start of the long diff", [dict(other, patch=f"+ {image}\n{long}")]),
                             ("at the end of the long diff", [dict(other, patch=f"{long}\n+ {image}")])):
            yield f"a long diff that names {image} {label}", dict(base_state(), files=files), False
    yield "a long diff that does not name the gateway's image", dict(base_state(), files=[other]), True


def failing_answers(step):
    """No answer from jq or GitHub may fail and leave the pull request merged."""
    pins = base_state()
    pins["files"] = [{"filename": "pins/host-tools.yml", "patch": "-a\n+b"}]
    bump = next(s for label, s, _ in bump_cases() if label.endswith("leaves out, with an update test"))
    failures = 0
    for label, state in (("a scaffold bump", bump), ("the host tool pins", pins)):
        with tempfile.TemporaryDirectory() as tmp:
            _, calls = run_case(state, step, tmp)
            asked = (pathlib.Path(tmp) / "gh-calls").read_text().splitlines()
            before = [p for p in asked if not p.endswith("/deploy-ping.yml")]  # asked after the merge
            jq_calls = len((pathlib.Path(tmp) / "jq-calls").read_text().splitlines()) - (len(asked) - len(before))
        assert "merge " in calls and len(before) > 5 and jq_calls > 10, (label, calls, asked, jq_calls)
        merged = []
        for name, count in (("FAIL_GH", len(before)), ("FAIL_JQ", jq_calls)):
            for n in range(1, count + 1):
                with tempfile.TemporaryDirectory() as tmp:
                    _, calls = run_case(dict(state, env={name: str(n)}), step, tmp)
                if "merge " in calls:
                    merged.append(f"{name}={n}")
        print(f"{'FAIL' if merged else 'ok  '} {label}: it is not merged when any one of its {len(before)} GitHub answers "
              f"or {jq_calls} jq calls fails {' '.join(merged)}".rstrip())
        failures += bool(merged)
    return failures


def workflow_cases():
    """Under .github/ the bot moves action pins and nothing else."""
    def moved(action="actions/checkout", **new):
        return f"-{pin(action)}\n+{pin(**{'action': action, 'sha': NEW_SHA, **new})}"
    good = "@@ -1,3 +1,3 @@\n steps:\n" + moved(version="v8.0.0") + "\n         with:"
    caller = "    uses: backbar-dev/machine/.github/workflows/server-ci.yml@"
    table = [
        ("one action pin", [workflow(good)], True),
        ("an action in a subfolder", [workflow(moved("github/codeql-action/init", version="v4"))], True),
        ("a pin on a line of its own", [workflow(f"-{pin(lead='        ')}\n+{pin(lead='        ', sha=NEW_SHA)}")], True),
        ("two pins side by side", [workflow(f"-{pin()}\n-{pin('a/b')}\n+{pin(sha=NEW_SHA)}\n+{pin('a/b', sha=NEW_SHA)}")], True),
        ("pins in two files", [workflow(good), workflow(good, ".github/workflows/x.yml")], True),
        ("a pin and a file elsewhere", [workflow(good), {"filename": "docs/x.md", "patch": "-a\n+b"}], True),
        ("two pins that swap places", [workflow(f"-{pin()}\n-{pin('a/b')}\n+{pin('a/b')}\n+{pin()}")], False),
        ("another owner", [workflow(f"-{pin()}\n+{pin('evil/checkout', sha=NEW_SHA)}")], False),
        ("another owner, with an unchanged line after it",
         [workflow(f"-{pin()}\n+{pin('evil/checkout', sha=NEW_SHA)}\n         with:")], False),
        ("another action name", [workflow(f"-{pin()}\n+{pin('actions/cache', sha=NEW_SHA)}")], False),
        ("another subfolder", [workflow(f"-{pin('a/b/c')}\n+{pin('a/b/d', sha=NEW_SHA)}")], False),
        ("another indentation", [workflow(f"-{pin()}\n+{pin(sha=NEW_SHA, lead='        - ')}")], False),
        ("a tag in place of a commit", [workflow(moved(sha="v8"))], False),
        ("a short commit", [workflow(moved(sha=NEW_SHA[:39]))], False),
        ("no version", [workflow(moved().rsplit(" # ", 1)[0])], False),
        ("text after the version", [workflow(moved(version="v8 more"))], False),
        ("a line break that only YAML sees", [workflow(moved(version="v8\u2028run: x"))], False),
        ("a pin added", [workflow("+" + pin())], False),
        ("a pin removed", [workflow("-" + pin())], False),
        ("a pin moved to another step", [workflow(f"-{pin()}\n   with:\n+{pin()}")], False),
        ("a run line as well", [workflow(good + "\n-        run: a\n+        run: b")], False),
        ("a check removed as well", [workflow(good + "\n-      - run: bash scripts/check-host-tool-pins.sh")], False),
        ("a comment added", [workflow(good + "\n+# note")], False),
        ("a workflow image's digest", [workflow(image())], True),
        ("a workflow image's version and digest", [workflow(image(tag="v2.0-alpine"))], True),
        ("an image on a registry with a port", [workflow(image(old="r.example:5000/a/b", new="r.example:5000/a/b"))], True),
        ("an action pin and an image", [workflow(good + "\n" + image())], True),
        ("another image name", [workflow(image(new="aquasec/other"))], False),
        ("another image owner", [workflow(image(new="evil/trivy"))], False),
        ("another image registry", [workflow(image(new="evil.example/aquasec/trivy"))], False),
        ("another registry port", [workflow(image(old="r.example:5000/a/b", new="r.example:5001/a/b"))], False),
        ("an image that loses its digest", [workflow(f"-  {IMAGE}:1@sha256:{'1' * 64} \\\n+  {IMAGE}:2 \\")], False),
        ("an image that gains a digest", [workflow(f"-  {IMAGE}:1 \\\n+  {IMAGE}:1@sha256:{'2' * 64} \\")], False),
        ("an image whose digest is short", [workflow(image(digest="2" * 63))], False),
        ("an image whose digest is long", [workflow(image(digest="2" * 65))], False),
        ("an image and an option after it", [workflow(image(end=" --privileged \\"))], False),
        ("a command in place of the version", [workflow(image(tag="$(id)"))], False),
        ("an image moved to another step", [workflow(image().replace("\n+", "\n   x\n+"))], False),
        ("an image, where a runner version changes as well",
         [workflow(image() + "\n-    runs-on: ubuntu-24.04\n+    runs-on: ubuntu-26.04")], False),
        ("a runner version", [workflow("-    runs-on: ubuntu-24.04\n+    runs-on: ubuntu-26.04")], False),
        ("the scaffold's caller without a scaffold bump", [workflow(f"-{caller}{OLD_SHA}\n+{caller}{NEW_SHA}")], False),
        ("a diff that GitHub leaves out", [workflow(None, additions=1, deletions=1)], False),
        ("a change of mode alone", [workflow(None)], False),
        ("a diff that GitHub cuts short of an added line", [workflow(good, additions=2)], False),
        ("a diff that GitHub cuts short of a removed line", [workflow(good, deletions=2)], False),
        ("a new workflow", [workflow(good, status="added")], False),
        ("a workflow renamed", [workflow(good, previous_filename=".github/workflows/a.yml")], False),
        ("a workflow moved out of .github/", [workflow(good, "docs/a.yml", previous_filename=".github/workflows/a.yml")], False),
        (".github replaced", [workflow("+x", ".github", status="added")], False),
        ("a bad second file", [workflow(good), workflow("-a\n+b", ".github/workflows/x.yml")], False),
        ("a file under .github/ that is no workflow", [workflow("-a\n+b", ".github/codeql/x.yml")], False),
        ("a folder whose name only starts the same", [workflow("-a\n+b", ".github-notes/x.md")], True),
    ]
    for make in (base_state, scaffold_state):
        where = "server" if make is base_state else "scaffold"
        for label, files, want in table:
            yield f"{where}: the bot changes under .github/: {label}", dict(make(), files=files), want
        s = dict(make(), files=[workflow("-a\n+b")])
        s["pr"]["user"] = {"login": "someone"}
        s["pr"]["body"] = ""
        yield f"{where}: a person changes a workflow", s, True


def pin_cases():
    """Machine's host tool pins move alone, whoever opens the pull request."""
    pins, note = "pins/host-tools.yml", "upgrading.d/2027-01-01-pins.md"
    # Each entry is a path, or (new name, old name) for a renamed file.
    together = (
        ((), True), ((note,), True),
        (("docs/12-applying-scaffold-updates.md",), False), ((note, "docs/12-applying-scaffold-updates.md"), False),
        (("docs/upgrading.d/x",), False), (("pins/other.yml",), False), (("pins/keys/restic.asc",), False),
        (("scripts/host-tools.py",), False), ((".github/workflows/ci.yml",), False),
        # A test that CI runs before the pin check, which could plant a python3.
        (("ansible/roles/vuln-scan/files/test_vuln_scan.sh",), False),
        # scripts/ renamed, with a symlink in its place.
        (("scripts", ("tools/check-host-tool-pins.sh", "scripts/check-host-tool-pins.sh")), False),
        (("scripts", ("tools/other.sh", "scripts/other.sh")), False),
        # Only the old name is outside upgrading.d/.
        (((note, "scripts/other.sh"),), False),
    )
    # Without the pins, the checker and its keys wait for a person.
    alone = (
        (("scripts/host-tools.py",), False), (("scripts/check-host-tool-pins.sh",), False),
        (("pins/keys/restic.asc",), False), (("pins/keys/new.pub",), False), (("pins/keys",), False),
        ((("tools/host-tools.py", "scripts/host-tools.py"),), False), ((("old/age.pub", "pins/keys/age.pub"),), False),
        (("scripts/other.sh",), True), (("pins/interlock.json",), True),
    )

    def state(author, paths, **more):
        s = scaffold_state()
        s["pr"]["user"] = {"login": author}
        s["files"] = [{"filename": p, "patch": "-a\n+b"} if isinstance(p, str)
                      else {"filename": p[0], "previous_filename": p[1], "status": "renamed"} for p in paths]
        return dict(s, **more)

    for author in (BOT, "someone"):
        for paths, want in together:
            yield f"scaffold: {author} moves the host tool pins with {paths or 'nothing else'}", state(author, (pins, *paths)), want
        for paths, want in alone:
            yield f"scaffold: {author} changes {paths} without the pins", state(author, paths), want
        yield f"scaffold: {author} renames the pins file", state(author, (("pins/old.yml", pins),)), False
        for event in ("base_ref_changed", "automatic_base_change_succeeded"):
            yield f"scaffold: {author} moves the pins after {event}", state(author, (pins,), events=[event]), False
    yield "scaffold: another change after base_ref_changed", state("someone", ("docs/x.md",), events=["base_ref_changed"]), True


def loop_cases():
    """Pull requests that are not Renovate's: the engineering loop."""
    b = base_state()

    def by_agent(s):
        s["pr"]["user"] = {"login": "an-agent"}
        s["pr"]["body"] = "No Renovate configuration section."
    yield "a ready pull request from this repository, every check passed", with_checks(b, by_agent), True

    def draft(s):
        by_agent(s)
        s["pr"]["draft"] = True
    yield "a draft is never merged", with_checks(b, draft), False
    yield "a Renovate draft is never merged", with_checks(b, lambda s: s["pr"].update(draft=True)), False

    def fork(s):
        by_agent(s)
        s["pr"]["head"]["repo"] = {"full_name": "someone/fork"}
    yield "a pull request from another repository", with_checks(b, fork), False

    def gone(s):
        by_agent(s)
        s["pr"]["head"]["repo"] = None
    yield "a pull request whose source repository is gone", with_checks(b, gone), False

    def gateway_unchecked(s):
        by_agent(s)
        s["files"] = [{"filename": "apps/auth/docker-compose.yml", "patch": "-a\n+b"}]
    yield "a gateway change whose Gateway Chain was skipped", with_checks(b, gateway_unchecked), False

    def gateway_checked(s):
        gateway_unchecked(s)
        set_check("ci / Gateway Chain", conclusion="success")(s)
    yield "a gateway change that passed Gateway Chain", with_checks(b, gateway_checked), True


def run_case(state, step, tmp):
    d = pathlib.Path(tmp)
    (d / "bin").mkdir()
    gh = d / "bin" / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    jq = d / "bin" / "jq"
    jq.write_text(FAKE_JQ)
    jq.chmod(0o755)
    pr_path = f"repos/{REPO}/pulls/{state['pr']['number']}"
    pr_after = dict(state["pr"], head={"sha": state["head_after"]}, base=state.get("base_after", state["pr"]["base"]))
    payloads = {
        "paths": {
            f"repos/{REPO}/pulls": [*state.get("listed_first", []), state["pr"]],
            f"{pr_path}/files": state["files"],
            f"repos/{REPO}/issues/{state['pr']['number']}/timeline": [{"event": e} for e in state.get("events", ["labeled"])],
            f"repos/{REPO}/actions/runs": {"workflow_runs": state["runs"]},
            f"repos/{REPO}/commits/{state['pr']['head']['sha']}/check-runs": {"check_runs": state["checks"]},
            f"repos/{REPO}/commits/{state['pr']['head']['sha']}/status": state["status"],
            f"repos/{REPO}/compare/{OLD}...main": state["compare"],
            **({f"repos/{REPO}/contents/.github/workflows/deploy-ping.yml": {"name": "deploy-ping.yml"}}
               if state.get("deploy_ping", True) else {}),
            **{f"repos/{REPO}/contents/{path}": {"name": "test-update.sh"} for path in state.get("contents", ())},
            **{f"repos/{MACHINE}/compare/{k}": v for k, v in state.get("machine", {}).items()},
            **{f"repos/{REPO}/compare/main...{sha}": v for sha, v in state.get("heads", {}).items()},
        },
        "sequence": {pr_path: [pr_after]},
        "raw": state.get("raw", {}),
    }
    (d / "payloads.json").write_text(json.dumps(payloads))
    env = dict(os.environ)
    env.update({k: str(v) for k, v in step.get("env", {}).items() if "${{" not in str(v)})
    if "required" in state:
        env["REQUIRED_CHECKS"] = state["required"]
    env.update({"REPO": REPO, "BRANCH": BRANCH, "SHA": HEAD, "BOT": BOT, "GH_TOKEN": "x",
                "FAKE_GH_DIR": str(d), **state.get("env", {}), "PATH": f"{d / 'bin'}:{os.environ['PATH']}"})
    proc = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
    calls = (d / "calls.log").read_text() if (d / "calls.log").exists() else ""
    return proc, calls


def scaffold_state(drop=None, conclusion=None):
    s = base_state()
    s["deploy_ping"] = False
    s["files"] = [workflow(f"-{pin()}\n+{pin(sha=NEW_SHA)}")]
    s["checks"] = [check(n + 1, name, 100) for n, name in enumerate(SCAFFOLD_CHECKS) if name != drop]
    if conclusion:
        s["checks"][0]["conclusion"] = conclusion
    return s


def scaffold_cases():
    yield "scaffold: every CI job passed", scaffold_state(), True
    for name in SCAFFOLD_CHECKS:
        yield f"scaffold: {name} has not run", scaffold_state(drop=name), False
    yield "scaffold: Lint was skipped", scaffold_state(conclusion="skipped"), False
    yield "scaffold: Lint failed", scaffold_state(conclusion="failure"), False


def step_of(path):
    wf = yaml.safe_load(path.read_text())
    return wf, next(s for s in wf["jobs"]["merge"]["steps"] if s.get("name") == "Merge if every condition holds")


def run_table(step, table, workflow):
    failures = 0
    for label, state, want_merge in table:
        with tempfile.TemporaryDirectory() as tmp:
            proc, calls = run_case(state, step, tmp)
        merged = f"merge repos/{REPO}/pulls/7/merge merge_method=squash sha={HEAD}" in calls
        merged_any = "merge " in calls
        ok = proc.returncode == 0 and merged == want_merge and merged_any == want_merge
        dispatches = [line for line in calls.splitlines() if line.startswith("workflow ")]
        expected = [f"workflow {workflow} -R {REPO} --ref main"] if want_merge else []
        ok = ok and dispatches == expected
        print(f"{'ok  ' if ok else 'FAIL'} {label}: {'merged' if merged_any else 'not merged'}"
              + (f", {workflow} started" if dispatches else ""))
        if not ok:
            failures += 1
            print("  stdout:", proc.stdout.strip().replace("\n", "\n          "))
            print("  stderr:", proc.stderr.strip().replace("\n", "\n          "))
            print("  calls:", calls.strip())
        elif not want_merge:
            print("        " + (proc.stdout.strip().splitlines() or ["(no output)"])[-1])
    return failures


def staged_listing(workflow):
    """Run the staged job's listing against a table of open pull requests."""
    wf = yaml.safe_load(workflow.read_text())
    step = wf["jobs"]["staged"]["steps"][0]
    other = dict(base_state()["pr"], number=8, head={"sha": "d" * 40, "ref": "renovate/x"})
    prs = [
        dict(base_state()["pr"], number=1, head={"sha": "1" * 40, "ref": "renovate/old"},
             labels=[{"name": "staged-by-pr-age"}], created_at=iso_days_ago(20)),
        dict(base_state()["pr"], number=2, head={"sha": "2" * 40, "ref": "renovate/young"},
             labels=[{"name": "staged-by-pr-age"}], created_at=iso_days_ago(5)),
        dict(other, labels=[], created_at=iso_days_ago(30)),
        dict(base_state()["pr"], number=9, user={"login": "someone"}, head={"sha": "9" * 40, "ref": "renovate/fake"},
             labels=[{"name": "staged-by-pr-age"}], created_at=iso_days_ago(30)),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        d = pathlib.Path(tmp)
        (d / "bin").mkdir()
        gh = d / "bin" / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        (d / "payloads.json").write_text(json.dumps({"paths": {f"repos/{REPO}/pulls": prs}}))
        out = d / "out"
        env = dict(os.environ, REPO=REPO, BOT=BOT, GH_TOKEN="x", STAGE_DAYS=step["env"]["STAGE_DAYS"],
                   FAKE_GH_DIR=str(d), GITHUB_OUTPUT=str(out), PATH=f"{d / 'bin'}:{os.environ['PATH']}")
        proc = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
        line = out.read_text().strip() if out.exists() else ""
    got = json.loads(line.split("=", 1)[1]) if line.startswith("prs=") else None
    ok = proc.returncode == 0 and got == [{"branch": "renovate/old", "sha": "1" * 40}]
    print(f"{'ok  ' if ok else 'FAIL'} {workflow.relative_to(ROOT)}: the daily listing names only Renovate's "
          f"staged pull request open 14 days or more: {got}")
    if not ok:
        print("  stderr:", proc.stderr.strip())
    return 0 if ok else 1


def must_be_required(ci, required):
    """The names of the CI jobs that have to be required checks.

    A job that runs only on the schedule never reports on a pull request, so it
    cannot be one (the scheduled-failure alert). Another job is left out only
    when a required job always runs after it and does one thing: it fails unless
    that job's result is success. The whole of that required job is compared, so
    any addition to it puts the job it covers back on the list.
    """
    covered = set()
    for job in ci["jobs"].values():
        needed = job.get("needs")
        if job.get("name") in required and isinstance(needed, str) and job == {
                "name": job["name"], "needs": needed, "if": "always()", "runs-on": "ubuntu-24.04",
                "steps": [{"name": "Every backup test passed",
                           "env": {"RESULT": "${{ needs.%s.result }}" % needed},
                           "run": 'echo "The backup tests ended with: $RESULT"\n[ "$RESULT" = success ]\n'}]} \
                and "continue-on-error" not in ci["jobs"][needed]:
            covered.add(needed)
    return [job.get("name", key) for key, job in ci["jobs"].items()
            if "github.event_name == 'schedule'" not in str(job.get("if", "")) and key not in covered]


def parts_with_tests(job):
    """Whether each part of a job's matrix has a step of its own that runs
    something, and each step's condition names a part of the matrix."""
    parts = job["strategy"]["matrix"]["part"]
    named = [name for step in job["steps"] if step.get("run")
             for name in re.findall(r"matrix\.part == '([^']*)'", str(step.get("if", "")))]
    asked = sum(str(step.get("if", "")).count("matrix.part") for step in job["steps"])
    return len(set(parts)) == len(parts) and set(named) == set(parts) and len(named) == asked


def main():
    server_wf, step = step_of(WORKFLOW)
    scaffold_wf, scaffold_step = step_of(SCAFFOLD_WORKFLOW)
    server_workflows, scaffold_workflows = ([c for c in [*workflow_cases(), *bump_cases(), *access_cases()] if c[0].startswith(where)] for where in ("server", "scaffold"))
    failures = run_table(step, list(cases()) + list(author_cases()) + list(long_diff_cases()) + list(version_cases()) + list(loop_cases()) + server_workflows, workflow="deploy-ping.yml")
    failures += run_table(scaffold_step, list(scaffold_cases()) + list(pin_cases()) + scaffold_workflows, workflow="release.yml")

    failures += failing_answers(step)

    # Only Machine produces staged-by-pr-age. On servers the successful
    # CI run is the only source of a branch and commit to consider.
    ci = {"workflows": ["CI"], "types": ["completed"]}
    gate = ("github.event_name == 'workflow_run' && "
            "github.event.workflow_run.event == 'pull_request' && "
            "github.event.workflow_run.conclusion == 'success' && "
            "github.event.workflow_run.head_repository.full_name == github.repository")
    server = server_wf["jobs"]["merge"]
    machine = scaffold_wf["jobs"]["merge"]
    server_only_ci = (server_wf[True] == {"workflow_run": ci}  # PyYAML reads on as True
                      and set(server_wf["jobs"]) == {"merge"}
                      and "needs" not in server and "strategy" not in server
                      and " ".join(server["if"].split()) == gate
                      and step["env"]["BRANCH"] == "${{ github.event.workflow_run.head_branch }}"
                      and step["env"]["SHA"] == "${{ github.event.workflow_run.head_sha }}")
    print(f"{'ok  ' if server_only_ci else 'FAIL'} servers consider only the head of a successful CI run from this repository")
    failures += 0 if server_only_ci else 1

    staged = (scaffold_wf[True]["workflow_run"] == ci and scaffold_wf[True].get("schedule")
              and machine["needs"] == "staged" and f"({gate})" in " ".join(machine["if"].split())
              and scaffold_step["env"]["BRANCH"] == "${{ github.event.workflow_run.head_branch || matrix.pr.branch }}"
              and scaffold_step["env"]["SHA"] == "${{ github.event.workflow_run.head_sha || matrix.pr.sha }}")
    print(f"{'ok  ' if staged else 'FAIL'} Machine also checks staged pull requests on its schedule")
    failures += 0 if staged else 1
    failures += staged_listing(SCAFFOLD_WORKFLOW)

    def shared_env(step):
        return {k: v for k, v in step["env"].items() if k not in {"REQUIRED_CHECKS", "BRANCH", "SHA"}}

    # Compare the shared logic through the merge. The table checks what each
    # repository dispatches after that point.
    merged = 'echo "Merged #$number."'
    same = (merged in step["run"] and step["run"].partition(merged)[:2] == scaffold_step["run"].partition(merged)[:2]
            and shared_env(step) == shared_env(scaffold_step)
            and machine["permissions"] == server["permissions"])
    print(f"{'ok  ' if same else 'FAIL'} Machine and servers use the same merge script and permissions")
    failures += 0 if same else 1
    listed = [l.split("|")[0].strip() for l in scaffold_step["env"]["REQUIRED_CHECKS"].splitlines() if l.strip()]
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    names = must_be_required(ci, listed)
    full = sorted(listed) == sorted(names)
    print(f"{'ok  ' if full else 'FAIL'} the scaffold requires every job of its CI ({', '.join(names)})")
    failures += 0 if full else 1
    # Each change below lets a failed backup test through, so each must be found.
    tests, last = "backup-tests", "backup-integration"
    for what, change in {
        "names no other job in needs": lambda jobs, checks: jobs[last].pop("needs"),
        "needs another job instead": lambda jobs, checks: jobs[last].update(needs="lint"),
        "does not always run": lambda jobs, checks: jobs[last].pop("if"),
        "fails only for a failure": lambda jobs, checks: jobs[last]["steps"][0].update(
            run=jobs[last]["steps"][0]["run"].replace("= success", "!= failure")),
        "goes on after the comparison": lambda jobs, checks: jobs[last]["steps"][0].update(
            run=jobs[last]["steps"][0]["run"] + "true\n"),
        "reads another job's result": lambda jobs, checks: jobs[last]["steps"][0].update(
            env={"RESULT": "${{ needs.lint.result }}"}),
        "may skip the comparison": lambda jobs, checks: jobs[last]["steps"][0].update({"if": "success()"}),
        "ignores a failed step": lambda jobs, checks: jobs[last]["steps"][0].update({"continue-on-error": True}),
        "ignores its own failure": lambda jobs, checks: jobs[last].update({"continue-on-error": True}),
        "is not required": lambda jobs, checks: checks.remove("Backup Integration"),
        "covers tests that ignore a failure": lambda jobs, checks: jobs[tests].update({"continue-on-error": True}),
    }.items():
        changed, checks = copy.deepcopy(ci), list(listed)
        change(changed["jobs"], checks)
        found = changed["jobs"][tests]["name"] in must_be_required(changed, checks)
        print(f"{'ok  ' if found else 'FAIL'} the backup tests must be required when the job after them {what}")
        failures += 0 if found else 1
    # A part that no step names would pass without a test.
    job = ci["jobs"][tests]
    whole = parts_with_tests(job)
    print(f"{'ok  ' if whole else 'FAIL'} each part of the backup tests has a step, and each step's part exists")
    failures += 0 if whole else 1
    for what, change in {
        "a part that no step names": lambda job: job["strategy"]["matrix"]["part"].append("restore"),
        "a part that is gone": lambda job: job["strategy"]["matrix"]["part"].remove("gateway"),
        "a step whose part is misspelt": lambda job: [s.update({"if": s["if"].replace("'gateway'", "'gatway'")})
                                                      for s in job["steps"] if "if" in s],
        "a step that runs nothing": lambda job: [s.pop("run") for s in job["steps"] if "'gateway'" in str(s.get("if"))],
    }.items():
        changed = copy.deepcopy(job)
        change(changed)
        found = not parts_with_tests(changed)
        print(f"{'ok  ' if found else 'FAIL'} the backup tests are refused with {what}")
        failures += 0 if found else 1

    text = WORKFLOW.read_text()
    gone = "Container Security" not in text and 'workflows: ["CI"]' in text
    print(f"{'ok  ' if gone else 'FAIL'} the workflow no longer waits on or mentions Container Security")
    failures += 0 if gone else 1

    if failures:
        print(f"{failures} case(s) failed")
        return 1
    print("all cases passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

