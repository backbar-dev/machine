#!/usr/bin/env python3
"""scripts/recent-pins.py names every version a server could be running.

    python3 scripts/tests/test_recent_pins.py
"""
import importlib.util
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("recent_pins", ROOT / "scripts/recent-pins.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
DAY = 86400


def pin(version, digest="a"):
    return f"caddy:{version}-alpine@sha256:{digest * 64}"


class RecentPins(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / "repo"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def commit(self, days_ago, version, digest="a"):
        (self.root / "c.yml").write_text(f"  a:\n    image: {pin(version, digest)}\n  b:\n    image: {pin(version, digest)}\n")
        when = f"{int(time.time() - days_ago * DAY)} +0000"
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-c", "commit.gpgsign=false", "commit", "-qm", "x"], check=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})

    def recent(self, root=None, now=None):
        # Well after the public history began, unless a test says otherwise.
        return rp.recent(root or self.root, "c.yml", "caddy", now)

    @classmethod
    def setUpClass(cls):
        rp.BEGAN = 0

    def test_every_version_in_the_window_and_the_one_before_it(self):
        self.commit(400, "2.8.0")
        self.commit(200, "2.9.0")
        self.commit(80, "2.10.0")
        self.commit(40, "2.10.0", "b")
        self.commit(20, "2.11.0")
        self.commit(1, "2.11.1")
        self.assertEqual(self.recent(),
                         [pin("2.11.0"), pin("2.10.0", "b"), pin("2.9.0")])

    def test_a_moved_digest_is_not_another_version(self):
        self.commit(5, "2.11.1")
        self.commit(1, "2.11.1", "b")
        self.assertEqual(self.recent(), [rp.BEFORE["caddy"][0]])

    def test_a_young_history_adds_the_versions_before_it(self):
        self.commit(5, "2.11.8")
        self.commit(1, "2.11.9")
        saved, rp.BEGAN = rp.BEGAN, time.time()
        try:
            self.assertEqual(self.recent(), [pin("2.11.8"), *rp.BEFORE["caddy"][1:]])
        finally:
            rp.BEGAN = saved

    def test_a_shallow_clone_is_refused(self):
        self.commit(5, "2.11.0")
        self.commit(1, "2.11.1")
        clone = self.root.parent / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{self.root}", str(clone)], check=True)
        with self.assertRaisesRegex(SystemExit, "fetch-depth: 0"):
            self.recent(clone)

    def test_the_real_files_are_read(self):
        for file, image in (("docker/caddy.base.yml", "caddy"), ("docker/egress-proxy.yml", "nginx")):
            self.assertEqual(len(rp.pins((ROOT / file).read_text(), image)), 1)


if __name__ == "__main__":
    unittest.main()
