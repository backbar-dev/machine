#!/usr/bin/env python3
"""advance-rings.py: move the ring branches forward (docs/12, "Rings").

    advance-rings.py --releases FILE [--repo DIR] [--remote origin]
                     [--now EPOCH] [--push] [RING=DAYS ...]
                                              default: ring-3=3 ring-7=7

A server joins a ring by naming the ring branch in its .gitmodules, and
Renovate then bumps its scaffold pointer to that branch's head. For each
ring, this script picks the newest commit on main's first-parent line whose
GitHub release (vYYYY.MM.DD or vYYYY.MM.DD.N, which the Release workflow
publishes only after CI has passed on that commit) was published at least
DAYS days ago. The age is GitHub's publication time from FILE, never a
commit date, which whoever made the commit can set to anything. It then
moves the ring branch to that commit, but only forwards:

  - a ring branch that does not exist yet is created at the commit;
  - a ring already at the commit is left alone;
  - a ring whose head is an ancestor of the commit is fast-forwarded;
  - a ring whose head is newer than the commit (a later commit from an
    earlier run, or one pushed by hand) is left alone, never moved back;
  - a ring whose head is not on main at all is refused, and the script
    exits 1, so a person looks at it.

GitHub lets the job's own token point a ref only at a commit whose
.github/workflows/ matches main's. So each ring takes the newest released
commit old enough whose workflows match main's. After main changes a
workflow, the rings wait until a release carrying that change is old
enough, then move on in one step.

Without --push it prints what it would do. With --push the job writes
only ring-3 and ring-7 in GITHUB_REPOSITORY through the Git refs API.
GitHub also checks fast-forwards. A refusal stops the job immediately.
"""
import argparse
import datetime
import json
import os
import re
import runpy
import subprocess
import sys
import time
from pathlib import Path

SHA = re.compile(r"^[0-9a-f]{40}$")
presets = runpy.run_path(str(Path(__file__).resolve().parent / "server/presets.py"))
DEFAULT_RINGS = ["ring-3=3", "ring-7=7"]
RING = re.compile(r"^(ring-[a-z0-9-]+)=(\d{1,3})$")


def git(repo, *args, check=True):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"advance-rings: git {' '.join(args)} failed: {p.stderr.strip()}")
    return p


def is_ancestor(repo, a, b):
    return git(repo, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def load_releases(path):
    """The release list, as JSON lines or one JSON array of GitHub release
    objects (tag_name, published_at, target_commitish, draft, prerelease)."""
    text = open(path).read().strip()
    if not text:
        return []
    if text.startswith("["):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def released(repo, remote_main, releases):
    """Main's first-parent commits with a published release: [(sha, time)],
    newest first. The time is when GitHub published the release, which the
    Release workflow does only after CI has passed; a commit's own dates are
    whatever its author or committer wrote, so they are not used. A release
    whose tag no longer names the commit it was published for is ignored."""
    published = {}
    for r in releases:
        tag, target = r.get("tag_name") or "", r.get("target_commitish") or ""
        if r.get("draft") or r.get("prerelease") or not presets["release_tag_key"](tag) or not SHA.match(target):
            continue
        p = git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}", check=False)
        if p.stdout.strip() != target:
            continue
        try:
            when = int(datetime.datetime.strptime(r.get("published_at") or "", "%Y-%m-%dT%H:%M:%SZ")
                       .replace(tzinfo=datetime.timezone.utc).timestamp())
        except ValueError:
            continue
        published[target] = min(when, published.get(target, when))
    return [(sha, published[sha]) for sha in
            git(repo, "rev-list", "--first-parent", remote_main).stdout.split() if sha in published]


def same_workflows(repo, sha, main):
    """True when SHA's .github/workflows/ is main's, the only commits the
    job's own token may point a ring at."""
    return git(repo, "diff", "--quiet", sha, main, "--", ".github/workflows", check=False).returncode == 0


def plan(repo, remote, rings, now, releases):
    main = f"refs/remotes/{remote}/main"
    commits = released(repo, main, releases)
    steps, bad = [], False
    for ring, days in rings:
        cutoff = now - days * 86400
        aged = next((sha for sha, t in commits if t <= cutoff), None)
        target = next((sha for sha, t in commits if t <= cutoff and same_workflows(repo, sha, main)), None)
        if aged and target != aged:
            steps.append((ring, None, f"{ring}: waits: main has changed its workflows since {aged[:12]}; "
                                      f"the ring moves once a release with main's workflows is {days} days old"))
            continue
        cur = git(repo, "rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{ring}^{{commit}}", check=False).stdout.strip()
        if cur and not is_ancestor(repo, cur, main):
            bad = True
            steps.append((ring, None, f"{ring}: refused: its head {cur[:12]} is not on main; a person should look at it"))
        elif target is None:
            steps.append((ring, None, f"{ring}: no released commit on main is {days} days old yet; nothing to do"))
        elif not cur:
            steps.append((ring, target, f"{ring}: create at {target[:12]}"))
        elif cur == target:
            steps.append((ring, None, f"{ring}: already at {target[:12]}"))
        elif is_ancestor(repo, cur, target):
            steps.append((ring, target, f"{ring}: fast-forward {cur[:12]} -> {target[:12]}"))
        else:
            steps.append((ring, None, f"{ring}: left at {cur[:12]}, which is newer than {target[:12]}; a ring never moves back"))
    return steps, bad


def move_ring(repository, ring, sha, exists):
    """Make one create or fast-forward request. Never retry or force it."""
    refs = f"repos/{repository}/git/refs"
    ref = f"refs/heads/{ring}"
    if exists:
        args = ["PATCH", f"{refs}/heads/{ring}", "-f", f"sha={sha}", "-F", "force=false"]
    else:
        args = ["POST", refs, "-f", f"ref={ref}", "-f", f"sha={sha}"]
    result = subprocess.run(["gh", "api", "-X", *args], stdout=subprocess.PIPE, text=True)
    if result.returncode:
        raise SystemExit(f"advance-rings: {ring}: GitHub did not confirm the update")
    try:
        reply = json.loads(result.stdout)
        if (reply["ref"] == ref and reply["object"]["type"] == "commit"
                and reply["object"]["sha"] == sha):
            return
    except (ValueError, KeyError, TypeError):
        pass
    raise SystemExit(f"advance-rings: {ring}: unexpected reference or commit in the reply")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--now", type=int, default=None)
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--releases", required=True,
                    help="the repository's releases as JSON (gh api --paginate repos/OWNER/REPO/releases)")
    ap.add_argument("--no-fetch", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("rings", nargs="*", default=DEFAULT_RINGS)
    a = ap.parse_args()
    rings = []
    for spec in a.rings:
        m = RING.match(spec)
        if not m:
            ap.error(f"'{spec}' is not RING=DAYS, such as ring-7=7")
        rings.append((m.group(1), int(m.group(2))))
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if a.push:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
            ap.error("--push needs GITHUB_REPOSITORY in the form OWNER/REPO")
        if a.no_fetch or len(set(a.rings)) != len(rings) or set(a.rings) - set(DEFAULT_RINGS):
            ap.error("--push requires a fresh fetch and allows only ring-3=3 and ring-7=7, once each")
    if not a.no_fetch:
        git(a.repo, "fetch", "--quiet", "--tags", a.remote, f"+refs/heads/main:refs/remotes/{a.remote}/main")
        for r, _ in rings:
            if git(a.repo, "ls-remote", "--heads", a.remote, f"refs/heads/{r}").stdout.strip():
                git(a.repo, "fetch", "--quiet", a.remote, f"+refs/heads/{r}:refs/remotes/{a.remote}/{r}")
            else:
                git(a.repo, "update-ref", "-d", f"refs/remotes/{a.remote}/{r}", check=False)
    steps, bad = plan(a.repo, a.remote, rings, a.now if a.now is not None else int(time.time()),
                      load_releases(a.releases))
    for ring, target, line in steps:
        print(line, flush=True)
        if target and a.push and not bad:
            exists = git(a.repo, "show-ref", "--verify", "--quiet",
                         f"refs/remotes/{a.remote}/{ring}", check=False).returncode == 0
            move_ring(repository, ring, target, exists)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
