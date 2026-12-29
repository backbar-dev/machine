#!/usr/bin/env python3
"""machine-release.py: whether a commit is an official Machine release.

An official release is a stable, immutable GitHub release of
backbar-dev/machine for exactly that commit, published by the Release workflow
as main holds it, which runs the upgrade test first. The author of a release
does not say which workflow published it, so GitHub's record of the workflow's
own run is read (released_from_main). This is the one place that says so.
check-server-files.sh asks it before a server's scaffold pin moves, and
vps-host-apply asks it again, on the server, before a change to the files that
enforce the deploy boundary applies with nobody present (docs/12, "Changes to
the deploy boundary").

    machine-release.py verify --git-dir DIR [--wait-days DAYS] COMMIT
        DIR is a git directory that already holds COMMIT (root's scaffold
        mirror); nothing is written to it. Machine's main and its release tags
        are fetched from the fixed address below, whatever .gitmodules names.
        COMMIT must be on that main, a release tag must name it, GitHub's
        record of the release must pass "refusal" below and be at least 3
        days old, and the Release workflow must have released COMMIT from
        main. No mark on a release shortens this wait. DAYS, from 0 to 30,
        replaces the 3 days on a server whose last site play set another wait
        (host_apply_release_wait_days), and changes no other rule. Prints
        one sentence, and exits
        0 when all of that holds, 3 when the release is too recent, 4 when the
        answer could not be had, such as when GitHub cannot be reached, no
        longer keeps the record of the run or has not finished the run's release step, and 5 when the commit is not an official release. Python
        itself exits 1 on a fault, which therefore decides nothing. When
        several release tags name the commit, one that passes is enough.

Only the standard library is used, and no token is sent.
"""
import datetime
import email.utils
import http.client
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
ACTIONS_API = "https://api.github.com/repos/backbar-dev/machine/actions/"
# The names in Machine's .github/workflows/release.yml. Installed servers hold them, so they never change.
RELEASE_WORKFLOW, RELEASE_JOB, RELEASE_STEP = ".github/workflows/release.yml", "Tag a release", "Create the release"
GIT_PROTOCOLS = "https"
WAIT_DAYS = 3
RECORD_DAYS = 89  # GitHub deletes the record of a run after 90, counted from its start, before the publication
PAGES = 5  # of 100 entries, read from any one list
OFFICIAL, RECENT, UNKNOWN, REFUSED = 0, 3, 4, 5


class Stop(Exception):
    """The release may not be used. "status" keeps a release that was read and
    failed a rule (REFUSED, RECENT) apart from one that could not be read
    (UNKNOWN), which says nothing about the release."""

    def __init__(self, status, sentence):
        super().__init__(sentence)
        self.status = status


def unchecked(tag, why):
    return Stop(UNKNOWN, f"the release {tag} could not be checked with GitHub: {why}")


def ask(url, tag, missing):
    """GitHub's answer, and the time GitHub says it is. MISSING says what a 404 means."""
    try:
        with urllib.request.urlopen(url, timeout=60) as reply:
            return json.load(reply), reply.headers.get("Date")
    except urllib.error.HTTPError as err:
        if err.code == 404:
            raise Stop(REFUSED, f"the release {tag} is not eligible: {missing}") from None
        limited = ""
        if err.code in (403, 429):
            spent = err.headers.get("x-ratelimit-remaining") == "0"
            limited = f" (its request limit {'is' if spent else 'may be'} spent)"
        raise unchecked(tag, f"it answered with status {err.code}{limited}") from None
    except urllib.error.URLError as err:
        raise unchecked(tag, str(err.reason)) from None
    except (OSError, http.client.HTTPException) as err:
        raise unchecked(tag, str(err) or type(err).__name__) from None
    except (ValueError, RecursionError):
        raise unchecked(tag, "its reply was not JSON") from None


def fetch(tag, api=RELEASE_API):
    """GitHub's record of the release, and the time GitHub says it is."""
    release, github_time = ask(api + tag, tag, "GitHub has no published release for the tag")
    if not isinstance(release, dict) or not isinstance(release.get("tag_name"), str) \
            or not isinstance(release.get("author"), (dict, type(None))):
        raise unchecked(tag, "its reply was not a release record")
    return release, github_time


def listed(url, key, tag, missing):
    """The entries of a list that GitHub gives in pages. Stops if there are more than PAGES hold."""
    read = 0
    for page in range(1, PAGES + 1):
        reply = ask(f"{url}&per_page=100&page={page}", tag, missing)[0]
        yield from reply[key]
        read += len(reply[key])
        if read >= reply["total_count"]:
            return
    raise unchecked(tag, "its record of workflow runs is longer than this check reads")


def released_from_main(release, commit, now, api=ACTIONS_API):
    """Stop unless the Release workflow, as Machine's main holds it, released COMMIT.

    RELEASE has passed "require". For these two events GitHub takes the
    workflow's file from the run's own commit, which here is COMMIT, and the
    caller has checked that COMMIT is on main. A pull_request run is left out
    because its file comes from the merge of two branches, although it names
    COMMIT as well. The release step runs only after the upgrade test, so its
    success is the proof. GitHub deletes the record of a run in time (RECORD_DAYS),
    so the lack of one says nothing about an older release."""
    tag = release["tag_name"]
    missing = "GitHub has no record that the Release workflow on Machine's main released this commit"
    running = False
    try:
        for run in listed(f"{api}workflows/release.yml/runs?head_sha={commit}", "workflow_runs", tag, missing):
            if not (run["path"] == RELEASE_WORKFLOW and run["head_sha"] == commit and run["head_branch"] == "main"
                    and run["event"] in ("workflow_run", "workflow_dispatch")
                    and run["conclusion"] != "skipped" and type(run["id"]) is int):
                continue
            # Every attempt counts: a later one finds the commit released and skips the step.
            for job in listed(f"{api}runs/{run['id']}/jobs?filter=all", "jobs", tag, missing):
                if job["name"] != RELEASE_JOB:
                    continue
                ends = [step["conclusion"] for step in job["steps"] if step["name"] == RELEASE_STEP]
                if "success" in ends:
                    return
                running = running or None in ends
    except (KeyError, TypeError):
        raise unchecked(tag, "its reply was not a record of workflow runs") from None
    except Stop as stop:
        if stop.status != REFUSED:
            raise
    if running:
        raise unchecked(tag, "the Release workflow has not finished creating it")
    if usable_from(release, RECORD_DAYS) < now:
        raise unchecked(tag, "GitHub keeps this record for 90 days, and this release is about that old or older")
    raise Stop(REFUSED, f"the release {tag} is not eligible: {missing}")


def usable_from(release, days):
    try:
        when = datetime.datetime.strptime(release["published_at"], "%Y-%m-%dT%H:%M:%SZ")
        return when.replace(tzinfo=datetime.timezone.utc) + datetime.timedelta(days=days)
    except (ValueError, OverflowError):
        raise unchecked(release["tag_name"], "its publication time could not be read") from None


def require(release, tag, commit, days, now):
    """Stop unless the record passes every rule and has waited DAYS at NOW."""
    why = refusal(release, tag, commit)
    if why:
        raise Stop(REFUSED, f"the release {tag} is not eligible: it {why}")
    ready = usable_from(release, days)
    if now < ready:
        raise Stop(RECENT, f"the release {tag} is not eligible yet: it is less than {days} days old, "
                           f"and may be used from {ready:%Y-%m-%d %H:%M} UTC")


def refusal(release, tag, commit):
    """Why the record is not a stable, immutable release of COMMIT that a
    workflow published, or an empty string. A release made or promoted by hand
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
        return "was not published by a workflow in Machine's repository"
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


def release_tags(git_dir, commit):
    """The release tags that name COMMIT on Machine's main, newest first, or a reason."""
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
            return [], f"{commit[:7]} is not on Machine's main"
        tags = [t for t in git(official, "tag", "--points-at", commit).split() if tag_key(t)]
        if not tags:
            return [], f"no Machine release tag names {commit[:7]}"
        return sorted(tags, key=tag_key, reverse=True), ""


def judge(tag, commit, days=WAIT_DAYS):
    try:
        release, github_time = fetch(tag)
        try:
            github_now = email.utils.parsedate_to_datetime(github_time)
            # Both clocks must agree that the wait is over, so a server whose
            # clock is wrong waits rather than applying early.
            now = min(github_now, datetime.datetime.now(datetime.timezone.utc))
        except (ValueError, TypeError, AttributeError):
            raise unchecked(tag, "its reply did not say what time it is") from None
        require(release, tag, commit, days, now)
        released_from_main(release, commit, now)
    except Stop as stop:
        return stop.status, str(stop)
    return OFFICIAL, f"{tag} is an official Machine release, published {release['published_at']}"


def verify(git_dir, commit, days=WAIT_DAYS):
    try:
        tags, why = release_tags(git_dir, commit)
    except (OSError, ValueError, subprocess.SubprocessError):
        return UNKNOWN, "the release could not be checked: Machine's tags could not be fetched from GitHub"
    if why:
        return REFUSED, why
    # The statuses run from the best answer to the worst. A stray tag on the
    # commit does not hide the release that another tag names.
    return min((judge(tag, commit, days) for tag in tags), key=lambda answer: answer[0])


def main(argv):
    days = WAIT_DAYS
    if len(argv) == 6 and argv[3] == "--wait-days" and re.fullmatch(r"[0-9]|[12][0-9]|30", argv[4]):
        days = int(argv[4])
        argv = argv[:3] + argv[5:]
    if len(argv) == 4 and argv[:2] == ["verify", "--git-dir"] and re.fullmatch(r"[0-9a-f]{40}", argv[3]):
        status, sentence = verify(argv[2], argv[3], days)
        print(sentence)
        return status
    print("usage: machine-release.py verify --git-dir DIR [--wait-days DAYS] COMMIT", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
