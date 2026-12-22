#!/usr/bin/env python3
"""Tests for scripts/drillbox/upgrade-test.sh, the test that a release must
pass: it has to fail when the server or the candidate is at fault. The box is a
stand-in here; the real one is .github/workflows/upgrade-test.yml.
Run: python3 scripts/tests/test_upgrade_test.py"""
import datetime
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../..")
# The stand-in for lib.sh. $BOX holds the server's state as files, and a file
# named after a fault puts that fault in.
LIB = r'''
fault() { [[ -e $BOX/fault-$1 ]]; }
box_load() { rm -f "$BOX/rebooted" "$BOX/applied-repo"; }
box_wait_ssh() { ! fault no-login; }
box_reboot() { touch "$BOX/rebooted"; ! fault reboot; }
box_job() {
  case $1 in
    host-apply)
      echo run >>"$BOX/upgrades"
      # A file named stops-N holds what the Nth run says before it stops.
      if [[ -e $BOX/stops-$(wc -l <"$BOX/upgrades" | tr -d ' ') ]]; then
        cat "$BOX/stops-$(wc -l <"$BOX/upgrades" | tr -d ' ')" >>"$2"
        return 1
      fi
      fault not-applied || cp "$BOX/scaffold" "$BOX/applied" ;;
    host-apply-again)
      # A run that asks a person says so and exits 0, as the real one does.
      echo "$3" >"$BOX/again"
      ! fault updater-error || return 1
      fault updater-refuses || cp "$BOX/commit" "$BOX/applied-repo" ;;
  esac
}
box_root() {
  local when=before
  [[ $(cat "$BOX/scaffold" 2>/dev/null) == "$PREV" ]] || when=after
  case $1 in
    "bash -s -- "*)
      cat >/dev/null
      set -- $1
      ! fault "release-$4" || return 1
      echo "server-$4" >"$BOX/pushed"
      # vps-release exits 0 and leaves the release before it live.
      ! fault "stale-$4" || return 0
      echo "$5" >"$BOX/scaffold"; echo "server-$4" >"$BOX/commit"
      [[ $4 != first ]] || cp "$BOX/scaffold" "$BOX/applied" ;;
    *'rev-parse HEAD') cat "$BOX/pushed" ;;
    *vps-host-apply\ --plan) echo current ;;
    *access-guard\ check*) cat "$BOX/access-$when" ;;
    *vps-conformance*) [[ ! -e $BOX/rebooted ]] || ! fault conformance-after-restart || when=lost
      cat "$BOX/conformance-$when" ;;
    *machine-release.py\ verify*)
      # checker-COMMIT, or checker for any other: a status, then a sentence.
      local answer="$BOX/checker-${1##* }"
      [[ -e $answer ]] || answer="$BOX/checker"
      echo "${1##* }" >>"$BOX/checked"; sed 1d "$answer"; return "$(head -1 "$answer")" ;;
    *vps-host-apply/logs*) cat "$BOX/plays" 2>/dev/null ;;
    *last.json*) cat "$BOX/last" ;;
    *site-applied-repo*) cat "$BOX/applied-repo" 2>/dev/null ;;
    *site-applied*) cat "$BOX/applied" ;;
    *'commit='*) cat "$BOX/commit" ;;
  esac
}
'''


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.repo, self.box = self.dir + "/repo", self.dir + "/box"
        os.makedirs(self.repo + "/scripts/drillbox")
        os.makedirs(self.dir + "/bin")
        os.mkdir(self.box)
        shutil.copy(ROOT + "/scripts/drillbox/upgrade-test.sh", self.repo + "/scripts/drillbox/")
        self.write(self.repo + "/scripts/drillbox/lib.sh", LIB)
        self.write(self.repo + "/scripts/drillbox/build.sh", '[[ ! -e $BOX/fault-build ]]\n')
        self.write(self.dir + "/bin/sleep", '#!/bin/sh\necho "$1" >>"$BOX/slept"\n')
        self.write(self.dir + "/bin/gh", '#!/bin/sh\ncat "$BOX/releases"\n')
        for name in ("sleep", "gh"):
            os.chmod(f"{self.dir}/bin/{name}", 0o755)
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "settled")
        self.git("tag", "v2026.01.01")
        self.git("commit", "-q", "--allow-empty", "-m", "previous")
        self.git("tag", "v2026.01.02")
        self.git("commit", "-q", "--allow-empty", "-m", "candidate")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        good = {"ssh-admin": {"ok": True}, "known-bad": {"ok": False}}
        rows = {"results": [{"timer": "a.timer", "status": "ok"}, {"timer": "b.timer", "status": "fail"}]}
        for when in ("before", "after"):
            self.state("access-" + when, good)
            self.state("conformance-" + when, rows)
        self.state("last", {"outcome": "ok", "alerts": []})
        self.settled = self.git("rev-parse", "HEAD~2")
        self.releases(("v2026.01.01", 4), ("v2026.01.02", 1), ("vps-deployd-v0.1", 5))
        self.write(self.box + "/checker", "3")
        self.write(f"{self.box}/checker-{self.settled}", "0")

    def write(self, path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def state(self, name, value):
        self.write(f"{self.box}/{name}", json.dumps(value))

    def releases(self, *ages):
        now = datetime.datetime.now(datetime.timezone.utc)
        self.state("releases", [{"tag_name": tag, "draft": False, "prerelease": False,
                                 "published_at": (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")}
                                for tag, days in ages])

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()

    def ends(self, status, words, fault=""):
        if fault:
            self.write(f"{self.box}/fault-{fault}", "")
        run = subprocess.run(["bash", self.repo + "/scripts/drillbox/upgrade-test.sh", "box.json", "HEAD^", "HEAD", self.dir + "/out"],
                             capture_output=True, text=True,
                             env={**os.environ, "BOX": self.box, "PATH": f"{self.dir}/bin:{os.environ['PATH']}"})
        self.assertEqual(run.returncode, status, run.stderr)
        with open(self.dir + "/out/upgrade-test.log", encoding="utf-8") as f:
            last = f.read().splitlines()[-1]
        # The Release workflow's alert reads the last line.
        self.assertIn({0: "PASS: ", 1: "FAIL: ", 2: "NOT TESTED: "}[status] + words, last)
        return run.stderr

    def test_a_good_candidate_passes(self):
        self.ends(0, "a server on")
        with open(self.box + "/again", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "/usr/local/sbin/vps-host-apply", "the candidate's updater was given an override")
        with open(self.box + "/checked", encoding="utf-8") as f:
            self.assertEqual(f.read().split(), [self.git("rev-parse", "HEAD^"), self.settled])

    def test_a_box_that_could_not_be_prepared_is_not_the_candidates_fault(self):
        for fault in ("build", "no-login", "release-first"):
            with self.subTest(fault=fault):
                self.ends(2, "", fault)
                os.remove(f"{self.box}/fault-{fault}")
        self.write(self.box + "/access-before", "")
        self.ends(2, "the access or conformance checks did not run")

    def test_a_candidate_that_does_not_apply_fails(self):
        for fault, words in (("release-next", "the previous release's vps-release"),
                             ("stale-next", "the previous release's vps-release"), ("not-applied", "after: the server recorded"),
                             ("reboot", "admin could not sign in")):
            with self.subTest(fault=fault):
                self.ends(1, words, fault)
                os.remove(f"{self.box}/fault-{fault}")

    def test_only_the_old_updaters_recap_fault_is_run_again(self):
        # As a server printed them, in the run that found the fault.
        said = ("PLAY RECAP ****\nsed: couldn't flush stdout: Broken pipe\n"
                "vps-host-apply.service: Main process exited, code=exited, status=4/NOPERMISSION\n")
        good = "ok=660  changed=23   unreachable=0    failed=0    skipped=248"
        play = "== /new-check.log\nTASK [x]\n\nPLAY RECAP ****\ncis-scan : %s\n\nTASKS RECAP ****\n"
        older = "== /old.log\nPLAY RECAP ****\ncis-scan : %s\n\n"

        def runs(count, status, first, plays, second=None):
            for name in ("upgrades", "stops-2"):
                if os.path.exists(f"{self.box}/{name}"):
                    os.remove(f"{self.box}/{name}")
            self.write(self.box + "/stops-1", first)
            if second:
                self.write(self.box + "/stops-2", second)
            self.write(self.box + "/plays", plays)
            shutil.rmtree(self.dir + "/out", ignore_errors=True)
            log = self.ends(status, "" if status == 0 else "after: the server recorded")
            with open(self.box + "/upgrades", encoding="utf-8") as f:
                self.assertEqual(len(f.readlines()), count)
            self.assertEqual("runs once more" in log, count == 2)

        runs(2, 0, said, play % good + older % good.replace("failed=0", "failed=1"))
        # The same fault twice is a failure: there is no third run.
        runs(2, 1, said, play % good, said)
        for why, first, plays in (
                ("another message", said.replace("sed: couldn't flush", "tee: couldn't flush"), play % good),
                ("another status", said.replace("status=4", "status=1"), play % good),
                ("a failed task", said, play % good.replace("failed=0", "failed=1") + older % good),
                ("an unreachable host", said, play % good.replace("unreachable=0", "unreachable=1")),
                ("a play that did not finish", said, "== /new-check.log\nTASK [x]\n" + older % good),
                ("no play", said, "")):
            with self.subTest(why=why):
                runs(1, 1, first, plays)

    def test_a_candidate_whose_own_updater_is_broken_fails(self):
        for fault, words in (("release-again", "the candidate's vps-release or stack gate"),
                             ("stale-again", "the candidate's vps-release or stack gate"),
                             ("updater-refuses", "the candidate's vps-host-apply did not apply an inventory change by itself"),
                             ("updater-error", "the candidate's vps-host-apply ended with an error")):
            with self.subTest(fault=fault):
                self.ends(1, words, fault)
                os.remove(f"{self.box}/fault-{fault}")

    def test_the_candidates_release_checker_must_read_the_last_release(self):
        for code, status in (("0", 0), ("3", 0), ("1", 1), ("2", 1), ("5", 1)):
            with self.subTest(code=code):
                self.write(self.box + "/checker", code)
                self.ends(status, "" if status == 0 else "the candidate's release checker does not accept")
        # GitHub's own failure is asked again, and is never a pass.
        os.remove(self.box + "/checked")
        self.write(self.box + "/checker", "4")
        self.ends(1, "the candidate's release checker does not accept")
        with open(self.box + "/checked", encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 5)

    def test_the_candidates_release_checker_must_accept_a_release_that_has_waited(self):
        for code in ("1", "2", "3", "5"):
            with self.subTest(code=code):
                self.write(f"{self.box}/checker-{self.settled}", code)
                self.ends(1, "the candidate's release checker does not accept " + self.settled[:12])
        self.write(f"{self.box}/checker-{self.settled}", "0")
        # In a quiet period the last release is the one that has waited.
        self.releases(("v2026.01.01", 9), ("v2026.01.02", 4))
        self.ends(1, "the candidate's release checker does not accept " + self.git("rev-parse", "HEAD^")[:12])
        self.write(self.box + "/checker", "0")
        self.ends(0, "")
        for ages in ((), (("v2026.01.02", 1),), (("v2026.01.02", 3),)):
            self.releases(*ages)
            self.ends(2, "no release is more than 3 days old")

    def test_a_release_whose_record_github_has_deleted_does_not_block_the_next(self):
        gone = "4\nGitHub keeps this record for 90 days, and this release is older"
        self.write(self.box + "/checker", gone)
        self.releases(("v2026.01.02", 91))
        self.ends(0, "")
        with open(self.box + "/checked", encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 1, "it was asked again")
        # Not for another failure, nor for a release that is not that old.
        self.releases(("v2026.01.02", 80))
        self.ends(1, "the candidate's release checker does not accept")
        self.write(self.box + "/checker", "4\nanother failure")
        self.releases(("v2026.01.02", 91))
        self.ends(1, "the candidate's release checker does not accept")
        # Nor for the last release when an older one is what has waited.
        self.write(self.box + "/checker", gone)
        self.releases(("v2026.01.01", 91), ("v2026.01.02", 1))
        self.ends(1, "the candidate's release checker does not accept the last release")

    def test_a_check_that_no_longer_passes_fails(self):
        lost = {"results": [{"timer": "b.timer", "status": "fail"}]}
        failing = {"results": [{"timer": "a.timer", "status": "fail"}, {"timer": "b.timer", "status": "fail"}]}
        for name, value, words in (("access-after", {"ssh-admin": {"ok": False}}, "access ssh-admin (fails)"),
                                   ("access-after", {"known-bad": {"ok": True}}, "access ssh-admin (is missing)"),
                                   ("access-after", {}, "after: the checks did not run"),
                                   ("conformance-after", failing, "conformance a.timer (fails)"),
                                   ("conformance-after", lost, "conformance a.timer (is missing)"),
                                   ("conformance-after", {"results": []}, "after: the checks did not run")):
            with self.subTest(name=name, words=words):
                with open(f"{self.box}/{name}", encoding="utf-8") as f:
                    good = f.read()
                self.state(name, value)
                self.assertIn(words, self.ends(1, "after: a check that passed before"))
                self.write(f"{self.box}/{name}", good)
        # A check that the candidate retires on purpose is named in the test.
        script = self.repo + "/scripts/drillbox/upgrade-test.sh"
        with open(script, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count("\nRETIRED=()\n"), 1)
        self.state("conformance-after", lost)
        self.write(script, text.replace("RETIRED=()", 'RETIRED=("conformance a.timer")'))
        self.ends(0, "")
        self.write(script, text)
        self.state("conformance-after", {"results": [{"timer": "a.timer", "status": "ok"}]})
        self.state("conformance-lost", lost)
        self.ends(1, "after-restart: a check that passed before", "conformance-after-restart")

    def test_the_guard_must_have_proved_access(self):
        for last in ({"outcome": "reverted", "alerts": []}, {"outcome": "ok", "alerts": ["x"]}):
            with self.subTest(last=last):
                self.state("last", last)
                self.ends(1, "the access guard did not prove access")


if __name__ == "__main__":
    unittest.main()
