#!/usr/bin/env python3
"""site-play.sh writes a valid empty mapping when the host has no variables.
Ansible refuses a zero-byte -e file. Run: python3 scripts/tests/test_site_play_empty_vars.py"""

import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPT = os.path.join(ROOT, "scripts", "server", "site-play.sh")


def writer():
    with open(SCRIPT, encoding="utf-8") as f:
        m = re.search(r"python3 - \S+ \S+ <<'PY'\n(.*?)\nPY\n", f.read(), re.S)
    assert m, "the YAML writer heredoc is not in site-play.sh"
    return m.group(1)


class EmptyVars(unittest.TestCase):
    def run_writer(self, env_text):
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "vars.env"), os.path.join(d, "vars.yml")
            if env_text is not None:
                with open(src, "w") as f:
                    f.write(env_text)
            subprocess.run([sys.executable, "-I", "-c", writer(), src, dst], check=True)
            with open(dst) as f:
                text = f.read()
            self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o600)
            return text

    def test_no_file_gives_an_empty_mapping(self):
        self.assertEqual(self.run_writer(None), "{}\n")

    def test_only_comments_give_an_empty_mapping(self):
        self.assertEqual(self.run_writer("# nothing\n\n"), "{}\n")

    def test_variables_are_unchanged(self):
        self.assertEqual(self.run_writer("b=2\na=x y\n"), 'a: !unsafe "x y"\nb: !unsafe "2"\n')


if __name__ == "__main__":
    unittest.main()
