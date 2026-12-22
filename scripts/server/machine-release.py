#!/usr/bin/env python3
"""machine-release.py: whether a commit is an official Machine release.

An official release is a stable, immutable GitHub release of
backbar-dev/machine that the Release workflow published for exactly that
commit. This is the one place that says so. check-server-files.sh asks it
before a server's scaffold pin moves, and vps-host-apply asks it again, on the
server, before a change to the files that enforce the deploy boundary applies
with nobody present (docs/12, "Changes to the deploy boundary").

    machine-release.py verify --git-dir DIR COMMIT
        DIR is a git directory that already holds COMMIT (root's scaffold
        mirror); nothing is written to it. Machine's main and its release tags
        are fetched from the fixed address below, whatever .gitmodules names.
        COMMIT must be on that main, a release tag must name it, and GitHub's
        record of the release must pass "refusal" below and be at least 3
        days old. No exception shortens this wait. Prints one sentence, and
        exits 0 when all of that holds, 1 when the commit is not an official
        release, 3 when the release is too recent, and 4 when the answer
        could not be had, such as when GitHub cannot be reached.

Only the standard library is used, and no token is sent.
"""
import datetime
import email.utils
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

MACHINE_URL = "https://github.com/backbar-dev/machine.git"
RELEASE_API = "https://api.github.com/repos/backbar-dev/machine/releases/tags/"
GIT_PROTOCOLS = "https"
WAIT_DAYS = 3
OFFICIAL, REFUSED, RECENT, UNKNOWN = 0, 1, 3, 4


def fetch(tag, api=RELEASE_API):
    """GitHub's record of the release, and the time GitHub says it is."""
    with urllib.request.urlopen(api + tag, timeout=60) as reply:
        return json.load(reply), reply.headers.get("Date")


def published(release):
    return datetime.datetime.strptime(release["published_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def refusal(release, tag, commit):
    """Why the record is not the Release workflow's own stable, immutable
    release of COMMIT, or an empty string. A release made or promoted by hand
    can carry an older publication time than its wait deserves."""
    author = release.get("author") or {}
    if release.get("tag_name") != tag or release.get("target_commitish") != commit:
        return "was not published for this commit"
    if release.get("draft") is not False or release.get("prerelease") is not False:
        return "is a draft or a prerelease"
    if release.get("immutable") is not True:
        return "is not immutable"
    if not (type(author.get("id")) is int and author["id"] == 41898282
            and author.get("login") == "github-actions[bot]" and author.get("type") == "Bot"):
        return "was not published by the Release workflow"
    if not isinstance(release.get("published_at"), str):
        return "has no publication time"
    return ""


def git(git_dir, *args):
    env = {"PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/nonexistent",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": GIT_PROTOCOLS}
    return subprocess.run(["git", "--git-dir", git_dir, "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0", *args],
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True,
                          timeout=600).stdout


def release_tag(git_dir, commit):
    """The newest release tag that names COMMIT on Machine's main, or a reason."""
    tag_key = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "presets.py"))["release_tag_key"]
    with tempfile.TemporaryDirectory() as work:
        official = os.path.join(work, "machine.git")
        git(official, "init", "--quiet", "--bare", official)
        # The objects DIR holds are borrowed, so only what is new is fetched.
        with open(os.path.join(official, "objects/info/alternates"), "w", encoding="utf-8") as f:
            f.write(os.path.join(os.path.realpath(git_dir), "objects") + "\n")
        git(official, "fetch", "--quiet", "--no-tags", MACHINE_URL,
            "+refs/heads/main:refs/heads/main", "+refs/tags/v*:refs/tags/v*")
        if not git(official, "for-each-ref", "--contains", commit, "refs/heads/main"):
            return "", f"{commit[:7]} is not on Machine's main"
        tags = [t for t in git(official, "tag", "--points-at", commit).split() if tag_key(t)]
        if not tags:
            return "", f"no Machine release tag names {commit[:7]}"
        return max(tags, key=tag_key), ""


def verify(git_dir, commit):
    try:
        tag, why = release_tag(git_dir, commit)
        if why:
            return REFUSED, why
        try:
            release, github_time = fetch(tag)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return REFUSED, f"GitHub has no published release for the tag {tag}"
            raise
        why = refusal(release, tag, commit)
        if why:
            return REFUSED, f"the release {tag} {why}"
        # Both clocks must agree that the wait is over, so a server whose
        # clock is wrong waits rather than applying early.
        now = min(email.utils.parsedate_to_datetime(github_time), datetime.datetime.now(datetime.timezone.utc))
        ready = published(release) + datetime.timedelta(days=WAIT_DAYS)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as err:
        return UNKNOWN, f"the release could not be checked with GitHub ({type(err).__name__})"
    if now < ready:
        return RECENT, f"the release {tag} is less than {WAIT_DAYS} days old, and may apply from {ready:%Y-%m-%d %H:%M} UTC"
    return OFFICIAL, f"{tag} is an official Machine release, published {release['published_at']}"


def main(argv):
    if len(argv) == 4 and argv[:2] == ["verify", "--git-dir"] and re.fullmatch(r"[0-9a-f]{40}", argv[3]):
        status, sentence = verify(argv[2], argv[3])
        print(sentence)
        return status
    print("usage: machine-release.py verify --git-dir DIR COMMIT", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
