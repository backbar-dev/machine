#!/usr/bin/env python3
"""Tests for scripts/drillbox/upgrade-test.sh, the test that a release must
pass: it has to fail when the server or the candidate is at fault. The box is a
stand-in here; the real one is .github/workflows/upgrade-test.yml.
Run: python3 scripts/tests/test_upgrade_test.py"""
import datetime
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.request
from unittest.mock import patch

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
    host-apply) fault not-applied || cp "$BOX/scaffold" "$BOX/applied" ;;
    host-apply-again)
      # A run that asks a person says so and exits 0, as the real one does.
      echo "$3" >"$BOX/again"
      ! fault updater-error || return 1
      fault updater-refuses || cp "$BOX/commit" "$BOX/applied-repo" ;;
  esac
}
box_root() {
  local when=before
  echo "$1" >>"$BOX/commands"; env >>"$BOX/environment"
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
    *create_connection*) cat "$BOX/server-connects" ;;
    *machine-release.py\ verify*)
      # checker-COMMIT, or checker for any other: a status, then a sentence.
      local answer="$BOX/checker-${1##* }" token
      IFS= read -r token; echo "$token" >>"$BOX/tokens"
      [[ -e $answer ]] || answer="$BOX/checker"
      echo "${1##* }" >>"$BOX/checked"; sed 1d "$answer"; return "$(head -1 "$answer")" ;;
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
        self.write(self.repo + "/scripts/drillbox/build.sh", 'env >>"$BOX/environment"; [[ ! -e $BOX/fault-build ]]\n')
        self.write(self.dir + "/bin/sleep", '#!/bin/sh\necho "$1" >>"$BOX/slept"\n')
        self.write(self.dir + "/bin/gh", '''#!/bin/bash
echo "$GH_TOKEN" >>"$BOX/asked-with"; echo "$2" >>"$BOX/asked"
[[ ! -e $BOX/silent || $2 != *"$(cat "$BOX/silent")"* ]] || { echo "HTTP 403" >&2; exit 1; }
case $2 in *releases?per_page*) cat "$BOX/releases" ;; *head_sha*) echo 7 ;; esac
''')
        self.write(self.dir + "/bin/git", f'''#!/bin/bash
[[ $1 == ls-remote ]] || exec {shutil.which("git")} "$@"
[[ ! -e $BOX/silent || $(cat "$BOX/silent") != ls-remote ]]
''')
        # This computer's own connections: to api.github.com, or to the addresses given.
        self.write(self.dir + "/bin/python3", f'''#!/bin/bash
[[ "$*" != *is_loopback* ]] || {{ cat "$BOX/loopback" 2>/dev/null; exit; }}
[[ "$*" == *create_connection* ]] || exec {shutil.which("python3")} "$@"
shift 3
[[ $# == 0 ]] || echo "$*" >>"$BOX/connected"
for a in "${{@:-192.0.2.9}}"; do
  if [[ -e $BOX/runner-refused && $(cat "$BOX/runner-refused") == *"$a"* ]]; then printf '%s [Errno 111] Connection refused; ' "$a"
  else printf '%s answers; ' "$a"; fi
done
''')
        self.write(self.box + "/server-connects", "192.0.2.1 answers; ")
        for name in ("sleep", "gh", "git", "python3"):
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

    def ends(self, status, words, fault="", token="fictional-token"):
        if fault:
            self.write(f"{self.box}/fault-{fault}", "")
        run = subprocess.run(["bash", self.repo + "/scripts/drillbox/upgrade-test.sh", "box.json", "HEAD^", "HEAD", self.dir + "/out"],
                             capture_output=True, text=True,
                             env={**os.environ, "BOX": self.box, "GH_TOKEN": token, "PATH": f"{self.dir}/bin:{os.environ['PATH']}"})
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

    def read(self, name):
        with open(f"{self.box}/{name}", encoding="utf-8") as f:
            return f.read()

    def test_the_token_reaches_the_release_checker_and_nothing_else(self):
        said = self.ends(0, "")
        self.assertEqual(self.read("tokens").split(), ["fictional-token"] * 2)
        self.assertEqual(self.read("asked-with").split(), ["fictional-token"])
        shown = [said, self.read("commands"), self.read("environment")]
        for folder, _, names in os.walk(self.dir + "/out"):
            for name in names:
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    shown.append(f.read())
        self.assertGreater(len(shown), 6)
        self.assertNotIn("fictional-token", "".join(shown))
        # By hand there may be none, and gh then uses its own sign-in.
        self.ends(0, "", token="")

    def test_the_checker_runs_unchanged_with_a_token_for_githubs_api_only(self):
        with open(ROOT + "/scripts/drillbox/upgrade-test.sh", encoding="utf-8") as f:
            wrapper = f.read().partition("\nWITH_TOKEN='")[2].partition("\n'\n")[0]
        checker = self.dir + "/checker.py"
        self.write(checker, "import sys, urllib.request\n"
                            "for url in sys.argv[2:]:\n    urllib.request.urlopen(url, timeout=60)\nsys.exit(5)\n")
        api = "https://api.github.com/x"
        others = ["http://api.github.com/x", "https://api.github.com.example.org/x", "https://github.com/x"]
        for token in ("fictional-token", ""):
            sent = []
            with self.subTest(token=token), patch("urllib.request.urlopen", lambda url, timeout: sent.append((url, timeout))), \
                    patch("sys.stdin", io.StringIO(token + "\n")), patch("sys.argv", ["-c", checker, "verify", api, *others]), \
                    self.assertRaises(SystemExit) as ended:
                exec(wrapper, {})  # pylint: disable=exec-used
            self.assertEqual(ended.exception.code, 5)
            self.assertEqual(sent[1:], [(url, 60) for url in others])
            if not token:
                self.assertEqual(sent[0], (api, 60))
                continue
            request = sent[0][0]
            self.assertEqual((request.full_url, request.get_header("Authorization")), (api, "Bearer fictional-token"))
            for target in ("https://example.org/", api):
                moved = urllib.request.HTTPRedirectHandler().redirect_request(request, None, 302, "", {}, target)
                self.assertFalse(moved.has_header("Authorization"), "the token followed a redirect")

    def test_a_checker_that_cannot_check_has_failed_only_if_github_answers(self):
        self.write(self.box + "/checker", "4\nits request limit is spent")
        self.ends(1, "the candidate's release checker could not check")
        asked = self.read("asked")
        for part in ("releases/tags/v2026.01.02\n", "runs?head_sha=" + self.git("rev-parse", "HEAD^"), "actions/runs/7/jobs"):
            self.assertIn(part, asked)
        self.assertEqual(set(self.read("asked-with").split()), {"fictional-token"})
        for part in ("releases/tags", "head_sha", "/jobs", "ls-remote"):
            with self.subTest(part=part):
                self.write(self.box + "/silent", part)
                self.assertIn("its request limit is spent", self.ends(2, "GitHub did not answer about"))
        # Silence does not excuse a refusal or a fault.
        for code in ("1", "5"):
            self.write(self.box + "/checker", code)
            self.ends(1, "the candidate's release checker does not accept")
        self.write(self.box + "/checker", "0")
        self.write(f"{self.box}/checker-{self.settled}", "4")
        self.ends(2, "GitHub did not answer about " + self.settled[:12])

    def test_an_address_that_nobody_reaches_is_not_the_candidates_fault(self):
        # GitHub answers this computer at another address throughout.
        self.write(self.box + "/checker", "4\nGitHub could not be reached")
        refused = "140.82.112.6 [Errno 111] Connection refused; "
        both = refused + "2606:50c0:8000::153 [Errno 101] Network is unreachable; "
        for server, runner, status, words in (
                (refused, "140.82.112.6", 2, "neither the server nor this computer could connect to api.github.com at 140.82.112.6:"),
                (both, "140.82.112.6 2606:50c0:8000::153", 2, "neither the server nor this computer could connect to api.github.com at 140.82.112.6 2606:50c0:8000::153:"),
                # Only the server is refused, at one address or at any.
                (refused, "", 1, "the candidate's release checker could not check"),
                (both, "2606:50c0:8000::153", 1, "the candidate's release checker could not check"),
                # The server reaches the address, and its checker still fails.
                ("140.82.112.6 answers; ", "140.82.112.6", 1, "the candidate's release checker could not check"),
                (refused + "140.82.112.5 answers; ", "140.82.112.6 140.82.112.5", 1, "the candidate's release checker could not check"),
                # The candidate gave the server a wrong address of its own.
                *((f"{bad} [Errno 111] Connection refused; ", bad, 1, "the candidate's release checker could not check")
                  for bad in ("127.0.0.1", "10.99.0.1", "192.0.2.1", "::1", "fd00::1")),
                (refused + "10.99.0.1 timed out; ", "140.82.112.6 10.99.0.1", 1, "the candidate's release checker could not check"),
                # The server cannot look the name up, so it names no address.
                ("socket.gaierror: [Errno -3] Temporary failure in name resolution", "192.0.2.9", 1,
                 "the candidate's release checker could not check")):
            with self.subTest(server=server, runner=runner):
                self.write(self.box + "/server-connects", server)
                self.write(self.box + "/runner-refused", runner)
                self.write(self.box + "/slept", "")
                self.ends(status, words)
                self.assertEqual(self.read("slept").split(), ["120"] * 4, "it did not try again first")
        self.assertIn("140.82.112.6 2606:50c0:8000::153\n", self.read("connected"))
        # A checker that refuses the release has failed, whatever GitHub does.
        self.write(self.box + "/server-connects", refused)
        self.write(self.box + "/runner-refused", "140.82.112.6")
        self.write(self.box + "/checker", "5")
        self.ends(1, "the candidate's release checker does not accept")

    def test_a_loopback_address_for_github_gives_the_server_public_resolvers(self):
        self.ends(0, "a server on")
        self.assertNotIn("resolved.conf.d", self.read("commands"))
        self.write(self.box + "/loopback", "127.0.0.2\n")
        self.ends(0, "a server on")
        self.assertIn("DNS=1.1.1.1 8.8.8.8", self.read("commands"))
        for connects in ("192.0.2.1 [Errno 111] Connection refused; ", ""):
            self.write(self.box + "/server-connects", connects)
            self.write(self.box + "/commands", "")
            self.ends(2, "the server cannot reach GitHub through public resolvers either")
            self.assertNotIn("bash -s", self.read("commands"), "the server was used all the same")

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
        self.write(self.box + "/checker", "4\nits request limit is spent")
        self.ends(1, "the candidate's release checker could not check")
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
        gone = "4\nGitHub keeps this record for 90 days, and this release is about that old or older"
        self.write(self.box + "/checker", gone)
        self.releases(("v2026.01.02", 89.5))
        self.ends(0, "")
        with open(self.box + "/checked", encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 1, "it was asked again")
        # Not for another failure, nor for a release that is not that old.
        self.releases(("v2026.01.02", 80))
        self.ends(1, "the candidate's release checker could not check")
        self.write(self.box + "/checker", "4\nanother failure")
        self.releases(("v2026.01.02", 91))
        self.ends(1, "the candidate's release checker could not check")
        # Nor for the last release when an older one is what has waited.
        self.write(self.box + "/checker", gone)
        self.releases(("v2026.01.01", 91), ("v2026.01.02", 1))
        self.ends(1, "the candidate's release checker could not check")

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
