#!/usr/bin/env python3
"""scripts/check-host-tool-pins.sh judges a pull request's pins with its base's
checker and keys.

    python3 scripts/tests/test_check_host_tool_pins.py

The checkers here are stand-ins that record what ran. The real one is tested in
test_host_tools.py.
"""
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = "scripts/check-host-tool-pins.sh"
PINS = "pins/host-tools.yml"
CHECKER = '''import pathlib, sys
root = pathlib.Path(__file__).resolve().parent.parent
print("judged by {who} with", (root / "pins/keys/k").read_text(), "args", sys.argv[1:])
sys.exit({code})
'''


class CheckPins(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.git("init", "-q")
        self.write(".github/workflows/ci.yml", "x")
        (self.root / "scripts").mkdir()
        shutil.copy(ROOT / SCRIPT, self.root / SCRIPT)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.org",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout

    def write(self, name, text):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD").strip()

    def base(self, code=0):
        self.write(PINS, "old")
        self.write("pins/keys/k", "the base key")
        self.write("scripts/host-tools.py", CHECKER.format(who="the base", code=code))
        return self.commit()

    def judge(self, base):
        run = subprocess.run(["bash", SCRIPT, base], cwd=self.root, capture_output=True, text=True)
        return run.returncode, run.stdout + run.stderr

    def test_a_moved_pin_cannot_bring_its_own_checker_or_key(self):
        base = self.base(code=1)
        self.write(PINS, "new")
        self.write("pins/keys/k", "a new key")
        self.write("scripts/host-tools.py", CHECKER.format(who="the pull request", code=0))
        self.commit()
        code, said = self.judge(base)
        self.assertEqual(code, 1)
        self.assertIn(f"judged by the base with the base key args ['check', '--pins', '{PINS}']", said)
        self.assertNotIn("the pull request", said)

    def test_a_good_pin_passes(self):
        base = self.base()
        self.write(PINS, "new")
        self.commit()
        self.assertEqual(self.judge(base)[0], 0)

    def test_a_key_or_the_checker_may_change_alone(self):
        base = self.base(code=1)
        self.write("pins/keys/k", "a new key")
        self.write("scripts/host-tools.py", CHECKER.format(who="the pull request", code=0))
        self.commit()
        self.assertEqual(self.judge(base), (0, "The pins are those of the base.\n"))

    def test_the_pins_cannot_be_removed(self):
        base = self.base()
        (self.root / PINS).unlink()
        self.commit()
        self.assertEqual(self.judge(base)[0], 1)

    def test_pins_without_a_checker_at_the_base_are_refused(self):
        self.write(PINS, "old")
        base = self.commit()
        self.write(PINS, "new")
        self.write("scripts/host-tools.py", CHECKER.format(who="the pull request", code=0))
        self.write("pins/keys/k", "k")
        self.commit()
        self.assertEqual(self.judge(base)[0], 1)

    def test_the_first_pins_are_the_ones_the_roles_had(self):
        sha = "a" * 64
        self.write("ansible/roles/backup/defaults/main.yml", f'v: "1.2.3"\nc:\n  "1.2.3":\n    amd64: "sha256:{sha}"\n')
        self.write("ansible/roles/deploy-user/defaults/main.yml", "x: 1\n")
        base = self.commit()
        self.write("pins/keys/k", "k")
        self.write("scripts/host-tools.py", CHECKER.format(who="the pull request", code=0))
        for version, digest, want in (("1.2.3", sha, 0), ("1.2.4", sha, 1), ("1.2.3", "b" * 64, 1)):
            with self.subTest(version=version, digest=digest[:4]):
                self.write(PINS, f"restic:\n  amd64: {{version: v{version}, sha256: {digest}}}  # restic/restic\n")
                self.commit()
                self.assertEqual(self.judge(base)[0], want)


if __name__ == "__main__":
    unittest.main()
