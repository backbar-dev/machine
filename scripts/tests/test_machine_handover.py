#!/usr/bin/env python3
"""Disconnected Git/data fixtures for the temporary Machine history bridge."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


notes = module("notes", ROOT / "scripts/upgrading-notes.py")
bridge = module("bridge", ROOT / "scripts/host/machine-handover.py")
NAME = "2026-12-04-one.md"
NOTE = "## 2026-12-04 — One\n\nAuto-apply: no — preserve this action verbatim\n\nEarlier descriptive prose.\n"
INDEX = "# Upgrading\n\nRead upgrading.d/.\n"


class Handover(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="machine-handover-")
        self.root = Path(self.tmp.name)
        self.machine = self.root / "machine"
        self.server = self.root / "server"
        self.state_dir = self.root / "state"
        self.state_dir.mkdir(mode=0o700)
        self.state = self.state_dir / "handover.json"
        for repo in (self.machine, self.server):
            repo.mkdir()
            self.git(repo, "init", "-q", "-b", "main")
            self.git(repo, "config", "user.name", "Fixture")
            self.git(repo, "config", "user.email", "fixture@invalid")
            self.git(repo, "config", "commit.gpgsign", "false")
        self.write(self.machine, "UPGRADING.md", INDEX)
        self.write(self.machine, "upgrading.d/" + NAME, NOTE)
        self.write(self.machine, "ansible/host-apply-needs-person.tsv", "")
        self.old = self.commit(self.machine, "old")
        self.old_server = self.server_commit(bridge.OLD, self.old)
        self.git(self.machine, "checkout", "--orphan", "new")
        self.write(self.machine, "upgrading.d/" + NAME, NOTE.replace("Earlier descriptive prose.", "Public descriptive prose."))
        self.write(self.machine, "machine-handover.json", json.dumps({"schema": 1,
            "from_repository": bridge.OLD, "from_commit": self.old, "to_repository": bridge.NEW}))
        self.seed = self.commit(self.machine, "seed")
        self.deployed = self.seed
        self.new_server = self.server_commit(bridge.NEW, self.deployed)
        self.refresh()

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, repo, *args):
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo,
            check=True, capture_output=True, text=True,
            env=dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")).stdout.strip()

    def write(self, repo, name, text):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, repo, message):
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", message)
        return self.git(repo, "rev-parse", "HEAD")

    def server_commit(self, repository, target):
        self.write(self.server, ".gitmodules", f'[submodule "scaffold"]\n path = scaffold\n url = https://github.com/{repository}.git\n')
        self.git(self.server, "add", ".gitmodules")
        self.git(self.server, "update-index", "--add", "--cacheinfo", f"160000,{target},scaffold")
        self.git(self.server, "commit", "-qm", "pin scaffold")
        return self.git(self.server, "rev-parse", "HEAD")

    def refresh(self):
        self.git(self.machine, "update-ref", "refs/remotes/machine/main", self.deployed)
        self.opts = {"git-dir": str(self.machine / ".git"), "applied": self.old,
            "deployed": self.deployed, "server-git-dir": str(self.server / ".git"),
            "applied-server": self.old_server, "deployed-server": self.new_server,
            "handover-state": str(self.state)}

    def prove(self):
        return bridge.prove(self.opts, notes.git, notes.load_rev)

    def advance(self):
        self.deployed = self.commit(self.machine, "new main")
        self.new_server = self.server_commit(bridge.NEW, self.deployed)
        self.refresh()

    def test_exact_pair_accepts_separately_reviewed_prose_change(self):
        bound = self.prove()
        self.assertEqual(bound, dict(applied=self.old, deployed=self.seed,
            applied_server=self.old_server, deployed_server=self.new_server, seed=self.seed))

    def test_canonical_path_heading_action_and_classification_stay_exact(self):
        for change in (NOTE.replace("One", "Renamed"), NOTE.replace("verbatim", "differently"),
                       NOTE.replace("no — preserve this action verbatim", "yes")):
            with self.subTest(change=change):
                self.write(self.machine, "upgrading.d/" + NAME, change)
                self.advance()
                with self.assertRaises(ValueError):
                    self.prove()
        self.write(self.machine, "upgrading.d/" + NAME, NOTE)
        (self.machine / "upgrading.d" / NAME).rename(self.machine / "upgrading.d/2026-12-04-renamed.md")
        self.advance()
        with self.assertRaises(ValueError):
            self.prove()

    def test_root_metadata_not_a_later_replacement_binds_predecessor(self):
        self.opts["applied"] = self.seed
        with self.assertRaises(ValueError):
            self.prove()
        self.opts["applied"] = self.old
        self.write(self.machine, "machine-handover.json", "{}")
        self.advance()
        # Later metadata edits cannot change the root commitment.
        self.assertEqual(self.prove()["seed"], self.seed)

    def test_wrong_root_predecessor_cannot_be_fixed_in_a_descendant(self):
        self.write(self.machine, "machine-handover.json", json.dumps({"schema": 1,
            "from_repository": bridge.OLD, "from_commit": "a" * 40, "to_repository": bridge.NEW}))
        self.git(self.machine, "add", "machine-handover.json")
        self.git(self.machine, "commit", "--amend", "--no-edit", "-q")
        self.seed = self.git(self.machine, "rev-parse", "HEAD")
        self.write(self.machine, "machine-handover.json", json.dumps({"schema": 1,
            "from_repository": bridge.OLD, "from_commit": self.old, "to_repository": bridge.NEW}))
        self.advance()
        with self.assertRaises(ValueError):
            self.prove()

    def test_malformed_or_nonprivate_state_refuses(self):
        self.state.write_text("{}")
        self.state.chmod(0o600)
        with self.assertRaises(ValueError):
            self.prove()
        self.state.unlink()
        bridge.transition(self.state, "pending", self.prove())
        self.state.chmod(0o644)
        with self.assertRaises(ValueError):
            self.prove()

    def test_wrong_gitlink_or_repository_and_unpublished_target_refuse(self):
        self.opts["deployed"] = self.old
        with self.assertRaises(ValueError):
            self.prove()
        self.opts["deployed"] = self.seed
        self.new_server = self.server_commit(bridge.OLD, self.seed)
        self.refresh()
        with self.assertRaises(ValueError):
            self.prove()
        self.new_server = self.server_commit(bridge.NEW, self.seed)
        self.refresh()
        self.git(self.machine, "update-ref", "refs/remotes/machine/main", self.old)
        with self.assertRaises(subprocess.CalledProcessError):
            self.prove()

    def test_new_history_requires_one_root(self):
        tree = self.git(self.machine, "rev-parse", "HEAD^{tree}")
        other_root = self.git(self.machine, "commit-tree", tree, "-m", "other root")
        self.deployed = self.git(self.machine, "commit-tree", tree, "-p", self.seed, "-p", other_root, "-m", "two roots")
        self.new_server = self.server_commit(bridge.NEW, self.deployed)
        self.refresh()
        with self.assertRaises(ValueError):
            self.prove()

    def test_pending_pair_retries_but_other_pair_and_consumed_refuse(self):
        bound = self.prove()
        bridge.transition(self.state, "pending", bound)
        self.assertEqual(self.prove(), bound)
        bridge.transition(self.state, "pending", bound)
        other = dict(bound, deployed="a" * 40)
        with self.assertRaises(ValueError):
            bridge.transition(self.state, "pending", other)
        with self.assertRaises(ValueError):
            bridge.transition(self.state, "complete", bound, self.old, self.old_server)
        self.assertEqual(bridge.state_read(self.state)["phase"], "pending")
        bridge.transition(self.state, "complete", bound, self.seed, self.new_server)
        with self.assertRaises(ValueError):
            self.prove()
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)

    def test_pending_recovery_holds_advanced_or_partial_stamps(self):
        bridge.transition(self.state, "pending", self.prove())
        bridge.transition(self.state, "recover", applied=self.old, applied_server=self.old_server)
        self.assertEqual(bridge.state_read(self.state)["phase"], "pending")
        for a, s in ((self.seed, self.old_server), (self.old, self.new_server), (self.seed, self.new_server)):
            with self.assertRaises(ValueError):
                bridge.transition(self.state, "recover", applied=a, applied_server=s)
            self.assertEqual(bridge.state_read(self.state)["phase"], "pending")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/host/machine-handover.py"),
            "recover", "--state", str(self.state), "--applied", self.seed,
            "--applied-server", self.new_server], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("incomplete outcome requires explicit recovery", result.stderr)
        self.assertEqual(bridge.state_read(self.state)["phase"], "pending")

    def test_planner_retains_new_note_and_host_change_gates(self):
        self.write(self.machine, "ansible/roles/example/tasks/main.yml", "---\n")
        self.advance()
        def plan():
            args = ["plan", "--scaffold", str(self.machine)]
            for k, v in self.opts.items():
                args.extend(["--" + k, v])
            result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/upgrading-notes.py"), *args],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertTrue(any("no new upgrade note" in s for s in plan()["reasons"]))
        self.write(self.machine, "upgrading.d/2026-12-05-two.md", "## 2026-12-05 — Two\n\nAuto-apply: no — review crossing\n")
        self.advance()
        result = plan()
        self.assertTrue(any("asks a person" in s for s in result["reasons"]))
        self.assertEqual(result["actions"], ["2026-12-05 — Two: review crossing"])


class WrapperOrder(unittest.TestCase):
    def test_handover_preflight_requires_each_native_check_in_order(self):
        source = (ROOT / "ansible/roles/host-apply/files/vps-host-apply").read_text()
        start = source.index("upgrade_plan() {")
        function = source[start:source.index("\n}", start) + 2]
        function = function.replace("/etc/vps-scaffold/release.env", '"$POLICY"')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            trusted = root / "trusted/scripts/host"
            trusted.mkdir(parents=True)
            (trusted / "machine-handover.py").touch()
            helper = root / "helper"
            helper.touch()
            helper.chmod(0o700)
            release = root / "release"
            release.mkdir()
            (release / ".manifest").write_text("fixture")
            policy = root / "policy"
            policy.write_text("VERIFY_SIGNATURE=1\n")
            trace = root / "trace"
            env = dict(os.environ, TRUSTED=str(root / "trusted"), RULES="fixture",
                HANDOVER_HELPER=str(helper), HANDOVER_STATE=str(root / "state"),
                applied="a" * 40, deployed="b" * 40, applied_repo="c" * 40,
                deployed_repo="d" * 40, release=str(release), SCAFFOLD_GIT="fixture",
                REPO_GIT="fixture", POLICY=str(policy), TRACE=str(trace))
            shim = '''
set -eu
rgit() { return 1; }
hex40() { [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }
readlink() { printf '%s\\n' "$release"; }
handover_release() {
  printf '%s\\n' "$1" >> "$TRACE"
  [[ "$1" != "$FAIL_AT" ]] || return 1
  if [[ "$1" == check-applied ]]; then printf '%s\\n' "$applied_repo"; fi
}
python3() { printf 'plan\\n' >> "$TRACE"; }
'''
            expected = ["check-applied", "recheck", "verify", "scaffold-behind", "plan"]
            for fail in ("", *expected[:-1]):
                trace.unlink(missing_ok=True)
                result = subprocess.run(["bash", "-c", shim + function + "\nupgrade_plan"],
                    env=dict(env, FAIL_AT=fail), capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, not fail, result.stderr)
                self.assertEqual(trace.read_text().splitlines(), expected if not fail else expected[:expected.index(fail) + 1])
            trace.unlink()
            policy.write_text("VERIFY_SIGNATURE=0\n")
            result = subprocess.run(["bash", "-c", shim + function + "\nupgrade_plan"],
                env=dict(env, FAIL_AT=""), capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(trace.exists())

    def test_independent_gates_and_consumption_order_remain(self):
        source = (ROOT / "ansible/roles/host-apply/files/vps-host-apply").read_text()
        self.assertLess(source.index('if [[ "$ENABLED" != true ]]'), source.index('elif ! upgrade_plan'))
        self.assertLess(source.index('elif [[ -e "$HOLD" ]]'), source.index('elif ! upgrade_plan'))
        self.assertLess(source.index('elif ! upgrade_plan'), source.index('trust_hits="$(trust_files_changed)"'))
        self.assertIn('if [[ "$inv_changed" == *ansible/inventory.yml* ]]', source)
        self.assertIn('SERVER_ROOT="$release" bash "$TRUSTED/scripts/server/check-inventory.sh"', source)
        self.assertLess(source.index('token="${out#acquired }"'), source.index('"$HANDOVER_HELPER" pending'))
        self.assertLess(source.index('"$HANDOVER_HELPER" pending'), source.index('\nrun_play run\n'))
        # A run that a hold stops after its check must leave no pending record.
        self.assertLess(source.index('came before the real run'), source.index('"$HANDOVER_HELPER" pending'))
        self.assertLess(source.index('\nrun_play run\n'), source.index('"$HANDOVER_HELPER" complete'))
        self.assertLess(source.index('"$HANDOVER_HELPER" recover'), source.index('echo current'))

    def test_applied_signature_check_preserves_prepare_rewind_gate(self):
        source = (ROOT / "ansible/roles/deploy-user/files/vps-release").read_text()
        first = source.index('do_check_applied() {')
        body = source[first:source.index('\n}', first) + 2]
        with tempfile.TemporaryDirectory() as temp:
            stamp = Path(temp) / "applied"
            stamp.write_text("a" * 40 + "\n")
            script = '''
set -eu
SHA_RE='^[0-9a-f]{40}$'
VERIFY_SIGNATURE=1
stat() { printf '0\\n'; }
verify() { printf '%s\\n' "$1" >> "$TRACE"; return "$VERDICT"; }
'''
            env = dict(os.environ, APPLIED_REPO_FILE=str(stamp), TRACE=str(Path(temp) / "trace"), VERDICT="0")
            result = subprocess.run(["bash", "-c", script + body + '\ndo_check_applied'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "a" * 40)
            self.assertEqual(Path(env["TRACE"]).read_text().strip(), "a" * 40)
            result = subprocess.run(["bash", "-c", script + body + '\ndo_check_applied'],
                env=dict(env, VERDICT="1"), capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
        start = source.index('do_check_commit() {')
        self.assertIn('refuse_rewind "$commit"', source[start:source.index('\n}', start)])


if __name__ == "__main__":
    unittest.main()
