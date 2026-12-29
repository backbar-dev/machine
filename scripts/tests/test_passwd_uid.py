#!/usr/bin/env python3
"""Tests of backbarlib's look-up of a user name in an image (passwd_uid), with
a stand-in for Docker. docker/tests/test_render_app_uids.py uses a real one."""
import importlib.util
import os
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "server" / "backbarlib.py"
spec = importlib.util.spec_from_file_location("backbarlib_look_up", LIB)
lib = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lib)


class PlainUid(unittest.TestCase):
    def test_a_plain_file(self):
        text = "root:x:0:0::/:/x\nzero:x:0:0::/:/x\napp:x:1500:1500:José:/:/x\nlast:x:2147483647:1"
        for name, uid in (("zero", 0), ("app", 1500), ("last", 2147483647), ("ghost", None)):
            self.assertEqual(lib.plain_uid(text, name), uid, name)
        self.assertEqual(lib.plain_uid("app:x:1500:1500::/:/x\r\n", "app"), 1500)

    def test_the_first_line_decides(self):
        self.assertEqual(lib.plain_uid("app:x:1500:1::/:/x\napp:x:0:0::/:/x\n", "app"), 1500)
        self.assertEqual(lib.plain_uid("app:x:0:0::/:/x\napp:x:1500:1::/:/x\n", "app"), 0)

    def test_what_is_not_plain_has_no_uid(self):
        for text in ("\x1capp:x:1500:1::/:/x\napp:x:0:0::/:/x\n", "\x1fapp:x:1500:1::/:/x\napp:x:0:0::/:/x\n",
                     "app:x:1500\x1c\n", "app:x:1500\x00:1\n", "app:x:1500:1::/:/x\nother\x1c:x:1:1\n", "app:x:1500\x85\n",
                     "app:x:4294967296:1::/:/x\n", "app:x:4294968296:1::/:/x\n", "app:x:2147483648:1\n", "app:x:" + "9" * 5000,
                     "app:x:00:1\n", "app:x:+0:1\n", "app:x:-1:1\n", "app:x::1\n", "app:x:abc:1\n", "app:x: 5:1\n", "app:x:1_5:1\n",
                     "app:x:\u0665:1\n", "app:x\n", "app\n", " app:x:1500:1\napp:x:0:0\n", "\u00a0app:x:1500:1\napp:x:0:0\n"):
            self.assertIsNone(lib.plain_uid(text, "app"), repr(text[:40]))


class LookUp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.path, self.wait = os.environ["PATH"], lib.DOCKER_WAIT
        os.environ["PATH"] = f"{self.d.name}:{self.path}"
        self.addCleanup(self.restore)

    def restore(self):
        os.environ["PATH"] = self.path
        lib.DOCKER_WAIT = self.wait

    def docker(self, create="echo id", cp="tar -C \"$D\" -c passwd", passwd=b"app:x:1500:1500::/:/x\n"):
        Path(self.d.name, "passwd").write_bytes(passwd)
        p = Path(self.d.name, "docker")
        p.write_text(textwrap.dedent(f"""\
            #!/bin/bash
            D='{self.d.name}'
            export COPYFILE_DISABLE=1  # tar on a Mac would add a file of its own
            echo "$*" >>"$D/said"
            case $1 in
              create) {create} ;;
              cp) {cp} ;;
            esac
            """))
        p.chmod(0o755)

    def said(self):
        return Path(self.d.name, "said").read_text().splitlines()

    def test_the_container_is_never_pulled_for_and_goes_by_its_name(self):
        self.docker()
        self.assertEqual(lib.passwd_uid("app:1", "app"), (1500, ""))
        create, cp, rm = self.said()
        name = create.split("--name ")[1].split()[0]
        self.assertIn("--pull never", create)
        self.assertRegex(name, r"^vps-name-look-up-[0-9a-f]{16}$")
        self.assertIn(f"{name}:/etc/passwd", cp)
        self.assertEqual(rm, f"rm -f -v {name}")

    def test_root_is_not_looked_up(self):
        self.docker()
        self.assertEqual(lib.passwd_uid("app:1", "root"), (0, ""))
        self.assertFalse(Path(self.d.name, "said").exists())

    def test_an_absent_image_and_another_failure(self):
        self.docker(create="echo 'Error response from daemon: No such image: app:1' >&2; exit 1")
        self.assertEqual(lib.passwd_uid("app:1", "app"), (None, lib.IMAGE_ABSENT))
        self.docker(create="echo 'no space left on device' >&2; exit 1")
        self.assertEqual(lib.passwd_uid("app:1", "app"), (None, lib.NOT_READ))

    def test_an_endless_file_is_stopped(self):
        self.docker(cp="exec cat /dev/zero")
        start = time.monotonic()
        self.assertEqual(lib.passwd_uid("app:1", "app"), (None, lib.NO_PLAIN_UID))
        self.assertLess(time.monotonic() - start, 20)

    def test_what_is_no_file_has_no_uid(self):
        for cp in ("true", "echo not a tar", "mkdir -p \"$D/x/passwd\"; cp \"$D/passwd\" \"$D/x/passwd/a\"; tar -C \"$D/x\" -c passwd"):
            self.docker(cp=cp)
            self.assertEqual(lib.passwd_uid("app:1", "app"), (None, lib.NO_PLAIN_UID), cp)
        self.docker(passwd=b"app:x:1500:1:\xff:/:/x\n")
        self.assertEqual(lib.passwd_uid("app:1", "app"), (None, lib.NO_PLAIN_UID))

    def test_one_more_try_after_a_time_out(self):
        lib.DOCKER_WAIT = 1
        for step in ("create", "cp"):
            Path(self.d.name, "said").unlink(missing_ok=True)
            self.docker(**{step: "exec sleep 30"})
            self.assertEqual(lib.passwd_uid("app:1", "app"), (None, lib.NO_ANSWER), step)
            names = [x.split("--name ")[1].split()[0] for x in self.said() if x.startswith("create")]
            self.assertEqual(len(set(names)), 2, step)
            self.assertEqual(self.said()[-1], "rm -f -v " + " ".join(names), step)

    def test_a_second_try_that_works(self):
        lib.DOCKER_WAIT = 2
        self.docker(create='[ -e "$D/once" ] || { touch "$D/once"; exec sleep 30; }')
        self.assertEqual(lib.passwd_uid("app:1", "app"), (1500, ""))


if __name__ == "__main__":
    unittest.main()
