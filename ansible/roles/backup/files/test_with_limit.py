#!/usr/bin/env python3
"""Tests for with-limit. Run: python3 ansible/roles/backup/files/test_with_limit.py"""
import os
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "with-limit")
ECHO = [sys.executable, "-I", "-c", "import os, sys\nfor a in sys.argv[1:]: os.write(1, os.fsencode(a) + b'\\0')"]


class WithLimit(unittest.TestCase):
    def run_it(self, grace, seconds, *command, **more):
        return subprocess.run([SCRIPT, str(grace), str(seconds), *command], capture_output=True, **more)

    def test_every_argument_arrives_as_it_was_given(self):
        words = [bytes([b]) for b in range(1, 256)] + [b"", b"x\xff*", b"x\xc3", b"a\nb", b" a  b ", b"-k", b"$(id)", b""]
        for locale in ("C", "C.UTF-8"):
            for given in (words, [b"--exclude", b"/srv/\xff" + b"n" * 200] * 2000):
                r = self.run_it(5, 60, *ECHO, *given, env={**os.environ, "LC_ALL": locale})
                self.assertEqual((r.returncode, r.stderr), (0, b""))
                self.assertEqual(r.stdout.split(b"\0")[:-1], given)

    def test_the_input_and_the_exit_status_are_the_commands_own(self):
        r = self.run_it(5, 60, "sh", "-c", "cat; exit 7", input=b"in")
        self.assertEqual((r.returncode, r.stdout), (7, b"in"))
        self.assertEqual(self.run_it(5, 60, "/nowhere/command").returncode, 127)

    def test_the_command_replaces_the_shell_under_timeout(self):
        # Its parent is timeout, which leads its process group, and it has no
        # descriptor but the first three.
        r = self.run_it(5, 60, sys.executable, "-I", "-c",
                        "import os\nprint(os.getppid(), os.getpgrp(), [f for f in range(3, 256) if os.path.exists(f'/dev/fd/{f}')])\n"
                        "print(open(f'/proc/{os.getppid()}/cmdline').read().split('\\0')[0] if os.path.exists('/proc') else 'timeout')")
        parent, group, rest = r.stdout.decode().split(None, 2)
        self.assertEqual(parent, group)
        # Listing /dev/fd opens none here, so none is expected.
        self.assertEqual(rest.split("\n")[0], "[]")
        self.assertIn("timeout", rest.split("\n")[1])

    def test_a_command_is_ended_when_its_time_is_up(self):
        began = time.monotonic()
        self.assertEqual(self.run_it(20, 1, "sleep", "30").returncode, 124)
        self.assertLess(time.monotonic() - began, 10)

    def test_a_command_that_ignores_term_is_killed_after_the_grace_period(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = os.path.join(tmp, "pid")
            body = (f"import os, signal, time\nsignal.signal(signal.SIGTERM, lambda *_: os.write(1, b'term'))\n"
                    f"open({file!r}, 'w').write(str(os.getpid()))\n"
                    "end = time.monotonic() + 30\nwhile time.monotonic() < end: time.sleep(0.1)")
            began = time.monotonic()
            r = self.run_it(2, 2, sys.executable, "-I", "-c", body)
            took = time.monotonic() - began
            self.assertEqual(r.returncode, 137 if r.returncode > 0 else -9)
            # timeout sends TERM to the command and then to its group, which it is in.
            self.assertIn(r.stdout, (b"term", b"termterm"))
            self.assertTrue(4 <= took < 12, took)
            with open(file) as f:
                pid = int(f.read())
            # The killed process is there until its new parent has reaped it.
            end = time.monotonic() + 5
            with self.assertRaises(ProcessLookupError):
                while time.monotonic() < end:
                    os.kill(pid, 0)
                    time.sleep(0.05)

    def test_nothing_runs_unless_every_argument_arrives(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.path.join(tmp, "env")
            for sent in ("touch", ""):
                # with-limit's own printf sends less than it was given.
                with open(env, "w") as f:
                    f.write(f"printf() {{ builtin printf '%s' '{sent}'; [ -z '{sent}' ] || builtin printf '\\0'; }}\n")
                r = self.run_it(5, 60, "touch", tmp + "/ran", env={**os.environ, "BASH_ENV": env})
                self.assertEqual(r.returncode, 125)
                self.assertIn(b"of 2 arguments arrived, so the command was not run", r.stderr)
                self.assertEqual(os.listdir(tmp), ["env"])


if __name__ == "__main__":
    unittest.main()
