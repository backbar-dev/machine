#!/usr/bin/env python3
"""Tests for scripts/advance-rings.py, the ring branches (docs/12, "Rings").

    python3 scripts/tests/test_advance_rings.py

Each test builds a bare "origin" with a main branch of dated commits, some
carrying release tags, clones it, and runs the script against the clone
with a fixed --now. A local stand-in for gh applies the two supported Git
refs requests to that bare repository. No test contacts GitHub.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "advance-rings.py")
DAY = 86400
NOW = 1_800_000_000


def sh(cwd, *args, env=None):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env)
    if p.returncode != 0:
        raise AssertionError(f"{args}: {p.stderr}")
    return p.stdout.strip()


FAKE_GH = r"""#!/usr/bin/env python3
import json
import os
import subprocess
import sys

args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as log:
    print(json.dumps(args), file=log)
if os.environ["REPLY"] == "refuse":
    sys.exit("HTTP 403")

def git(*args):
    return subprocess.check_output(["git", "--git-dir", os.environ["BARE"], *args], text=True).strip()

api, method, verb, url, flag, value, flag2, value2 = args
assert [api, method, flag] == ["api", "-X", "-f"]
base = "repos/example/machine/git/refs"
if verb == "POST":
    assert url == base and flag2 == "-f"
    ref = value.removeprefix("ref=")
    sha = value2.removeprefix("sha=")
    old = "0" * 40
else:
    assert verb == "PATCH" and url.startswith(base + "/heads/")
    assert [flag2, value2] == ["-F", "force=false"]
    ref = "refs" + url[len(base):]
    sha = value.removeprefix("sha=")
    old = git("rev-parse", "--verify", ref)
    git("merge-base", "--is-ancestor", old, sha)
assert ref in ("refs/heads/ring-3", "refs/heads/ring-7")
git("update-ref", ref, sha, old)
print(json.dumps({"ref": ref, "object": {"type": "commit", "sha": sha}})
      if not os.environ["REPLY"] else os.environ["REPLY"])
"""


class Origin:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.bare = os.path.join(self.dir, "origin.git")
        self.work = os.path.join(self.dir, "work")
        self.clone = os.path.join(self.dir, "clone")
        sh(self.dir, "git", "init", "-q", "--bare", "-b", "main", self.bare)
        sh(self.dir, "git", "init", "-q", "-b", "main", self.work)
        for k, v in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
            sh(self.work, "git", "config", k, v)
        sh(self.work, "git", "remote", "add", "origin", self.bare)
        self.n = 0
        self.releases = []
        self.log = os.path.join(self.dir, "calls.jsonl")
        gh = os.path.join(self.dir, "gh")
        with open(gh, "w") as f:
            f.write(FAKE_GH)
        os.chmod(gh, 0o700)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def commit(self, days_ago, tag=None, annotated=False, published_days_ago=None):
        """A commit on main dated DAYS_AGO before NOW, optionally tagged and
        released; the release is published PUBLISHED_DAYS_AGO before NOW
        (the commit's own age unless given)."""
        self.n += 1
        when = f"{NOW - int(days_ago * DAY)} +0000"
        env = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        with open(os.path.join(self.work, "f"), "w") as f:
            f.write(str(self.n))
        sh(self.work, "git", "add", "f", env=env)
        sh(self.work, "git", "commit", "-q", "-m", f"c{self.n}", env=env)
        sha = sh(self.work, "git", "rev-parse", "HEAD")
        if tag:
            if annotated:
                sh(self.work, "git", "tag", "-a", "-m", tag, tag, env=env)
            else:
                sh(self.work, "git", "tag", tag)
            pub = published_days_ago if published_days_ago is not None else days_ago
            self.release(tag, sha, pub)
        return sha

    def release(self, tag, sha, published_days_ago, **extra):
        when = datetime.datetime.fromtimestamp(NOW - int(published_days_ago * DAY), datetime.timezone.utc)
        self.releases.append(dict({"tag_name": tag, "target_commitish": sha, "draft": False, "prerelease": False,
                                   "published_at": when.strftime("%Y-%m-%dT%H:%M:%SZ")}, **extra))

    def publish(self):
        sh(self.work, "git", "push", "-q", "--tags", "origin", "main")

    def set_ring(self, ring, sha, force=False):
        sh(self.work, "git", "push", "-q", *(["--force"] if force else []), "origin", f"{sha}:refs/heads/{ring}")

    def ring(self, ring):
        p = subprocess.run(["git", "--git-dir", self.bare, "rev-parse", "-q", "--verify", f"refs/heads/{ring}"],
                           capture_output=True, text=True)
        return p.stdout.strip() or None

    def run(self, *args, now=NOW, reply="", repository="example/machine"):
        if not os.path.isdir(self.clone):
            sh(self.dir, "git", "clone", "-q", self.bare, self.clone)
            sh(self.clone, "git", "config", "user.name", "t")
            sh(self.clone, "git", "config", "user.email", "t@example.org")
        rel = os.path.join(self.dir, "releases.jsonl")
        with open(rel, "w") as f:
            f.write("".join(json.dumps(r) + "\n" for r in self.releases))
        env = dict(os.environ, PATH=self.dir + os.pathsep + os.environ["PATH"],
                   GITHUB_REPOSITORY=repository, BARE=self.bare, CALLS=self.log, REPLY=reply)
        return subprocess.run([sys.executable, "-I", SCRIPT, "--repo", self.clone, "--releases", rel,
                               "--now", str(now), *args],
                              capture_output=True, text=True, env=env)


class AdvanceRings(unittest.TestCase):
    def setUp(self):
        self.o = Origin()
        self.addCleanup(shutil.rmtree, self.o.dir)

    def test_each_ring_takes_the_newest_released_commit_old_enough(self):
        o = self.o
        o.commit(10, "v2026.01.01")
        c8 = o.commit(8, "v2026.01.03", annotated=True)
        o.commit(7.5)                       # old enough, but untagged
        c4 = o.commit(4, "v2026.01.07")
        o.commit(2, "v2026.01.09")          # too new for either ring
        o.commit(0.1, "v2026.01.11")
        o.publish()
        p = o.run("--push")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(o.ring("ring-7"), c8)
        self.assertEqual(o.ring("ring-3"), c4)
        self.assertIn("ring-3: create at", p.stdout)

    def test_the_age_is_inclusive_of_the_cutoff(self):
        o = self.o
        exact = o.commit(3, "v2026.01.01")
        o.publish()
        o.run("--push", "ring-3=3")
        self.assertEqual(o.ring("ring-3"), exact)

    def test_without_push_nothing_moves(self):
        o = self.o
        o.commit(9, "v2026.01.01")
        o.publish()
        p = o.run()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ring-7: create at", p.stdout)
        self.assertIsNone(o.ring("ring-7"))
        self.assertEqual(o.calls(), [])

    def test_nothing_old_enough_leaves_the_ring_absent(self):
        o = self.o
        o.commit(1, "v2026.01.01")
        o.publish()
        p = o.run("--push")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("nothing to do", p.stdout)
        self.assertIsNone(o.ring("ring-3"))

    def test_a_ring_fast_forwards_on_a_later_day(self):
        o = self.o
        c10 = o.commit(10, "v2026.01.01")
        c5 = o.commit(5, "v2026.01.05")
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), c10)
        p = o.run("--push", "ring-7=7", now=NOW + 3 * DAY)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("fast-forward", p.stdout)
        self.assertEqual(o.ring("ring-7"), c5)
        p = o.run("--push", "ring-7=7", now=NOW + 3 * DAY)
        self.assertIn("already at", p.stdout)
        self.assertEqual(o.calls(), [
            ["api", "-X", "POST", "repos/example/machine/git/refs",
             "-f", "ref=refs/heads/ring-7", "-f", f"sha={c10}"],
            ["api", "-X", "PATCH", "repos/example/machine/git/refs/heads/ring-7",
             "-f", f"sha={c5}", "-F", "force=false"],
        ])

    def test_a_ring_never_moves_backwards(self):
        o = self.o
        c10 = o.commit(10, "v2026.01.01")
        c2 = o.commit(2, "v2026.01.09")
        o.publish()
        o.set_ring("ring-7", c2)            # newer than the rule would pick
        p = o.run("--push", "ring-7=7")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("never moves back", p.stdout)
        self.assertEqual(o.ring("ring-7"), c2)
        self.assertNotEqual(o.ring("ring-7"), c10)

    def test_a_ring_off_main_is_refused(self):
        o = self.o
        o.commit(10, "v2026.01.01")
        o.publish()
        sh(o.work, "git", "checkout", "-q", "-b", "side")
        side = o.commit(9, "v2026.01.02")
        o.set_ring("ring-7", side)
        p = o.run("--push")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(o.calls(), [])
        self.assertIn("not on main", p.stdout)
        self.assertEqual(o.ring("ring-7"), side)

    def test_only_mains_first_parent_line_counts(self):
        o = self.o
        base = o.commit(20, "v2026.01.01")
        o.publish()
        sh(o.work, "git", "checkout", "-q", "-b", "feature")
        feat = o.commit(15, "v2026.01.02")   # tagged, old, but reached main only by a merge
        sh(o.work, "git", "checkout", "-q", "main")
        when = f"{NOW - 1 * DAY} +0000"
        env = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        sh(o.work, "git", "merge", "-q", "--no-ff", "-m", "merge", "feature", env=env)
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), base)
        self.assertNotEqual(o.ring("ring-7"), feat)

    def test_a_forged_old_commit_date_does_not_count(self):
        o = self.o
        honest = o.commit(10, "v2026.01.01")
        o.commit(30, "v2026.01.10", published_days_ago=1)  # committer date set back; released yesterday
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), honest)

    def test_a_recent_commit_date_released_long_ago_counts(self):
        o = self.o
        c = o.commit(0, "v2026.01.01", published_days_ago=8)
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), c)

    def test_drafts_prereleases_and_moved_tags_are_ignored(self):
        o = self.o
        good = o.commit(20, "v2026.01.01")
        a = o.commit(15)
        o.release("v2026.01.02", a, 15, draft=True)
        b = o.commit(14)
        o.release("v2026.01.03", b, 14, prerelease=True)
        c = o.commit(13, "v2026.01.04")
        o.releases[-1]["target_commitish"] = b      # the tag no longer names the released commit
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), good)
        self.assertNotIn(o.ring("ring-7"), (a, b, c))

    def test_a_refusal_stops_before_the_other_ring(self):
        o = self.o
        base = o.commit(12, "v2026.01.01")
        o.commit(9, "v2026.01.04")
        o.publish()
        p = o.run("--push", reply="refuse")
        self.assertEqual(p.returncode, 1)
        self.assertIn("HTTP 403", p.stderr)
        self.assertIsNone(o.ring("ring-3"))
        self.assertEqual([call[2] for call in o.calls()], ["POST"])
        o.set_ring("ring-3", base)
        p = o.run("--push", reply="refuse")
        self.assertEqual(p.returncode, 1)
        self.assertEqual([call[2] for call in o.calls()], ["POST", "PATCH"])
        self.assertEqual(o.ring("ring-3"), base)
        self.assertIsNone(o.ring("ring-7"))

    def test_an_unconfirmed_write_stops_even_after_a_success_status(self):
        o = self.o
        sha = o.commit(10, "v2026.01.01")
        o.publish()
        reply = json.dumps({"ref": "refs/heads/ring-3", "object": {"type": "commit", "sha": sha}})
        for bad in ("not JSON", "null", "{}", reply.replace("ring-3", "main"),
                    reply.replace("commit", "tag"), reply.replace(sha, "a" * 40)):
            with self.subTest(reply=bad):
                count = len(o.calls())
                p = o.run("--push", reply=bad)
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertIn("unexpected reference", p.stderr)
                self.assertEqual(len(o.calls()), count + 1)
                self.assertIsNone(o.ring("ring-7"))
                sh(o.bare, "git", "update-ref", "-d", "refs/heads/ring-3")

    def test_only_the_two_standard_rings_can_be_written(self):
        o = self.o
        o.commit(10, "v2026.01.01")
        o.publish()
        for args in (("ring-3=0",), ("ring-4=4",), ("ring-7=7", "ring-7=7"), ("--no-fetch",)):
            with self.subTest(args=args):
                self.assertEqual(o.run("--push", *args).returncode, 2)
        self.assertEqual(o.run("--push", repository="").returncode, 2)
        self.assertEqual(o.calls(), [])

    def test_a_bad_ring_spec_is_refused(self):
        p = self.o.run("ring7")
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
