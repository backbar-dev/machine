#!/usr/bin/env python3
"""Tests for scripts/renovate-watch.py, with a fake GitHub API.

    python3 scripts/tests/test_renovate_watch.py
"""
import datetime as dt
import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("rw", ROOT / "scripts/renovate-watch.py")
rw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rw)

NOW = rw.parse("2026-12-08T07:00:00Z")


def ago(**kw):
    return (NOW - dt.timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")


CFG = {"runner": "o/runner", "heartbeat_repo": "o/hb", "heartbeat_branch": "beat", "runner_max_hours": 36,
       "repo_max_days": 21, "authors": ["fleet[bot]"], "repos": ["o/a", "o/b"], "exempt": {}}


def fake(run_at=None, prs=None, dash=None, born=None):
    """prs and dash map a repository to a creation or update time."""
    prs, dash, born = prs or {}, dash or {}, born or {}

    def api(path, token, **params):
        if path == "repos/o/hb/branches/beat":
            if not run_at:
                raise RuntimeError("gh: Not Found (HTTP 404)")
            return {"commit": {"commit": {"committer": {"date": run_at}}}}
        repo = "/".join(path.split("/")[1:3])
        if path.endswith("/pulls"):
            out = [{"user": {"login": "someone"}, "created_at": ago(hours=1)}]
            if repo in prs:
                out.append({"user": {"login": "fleet[bot]"}, "created_at": prs[repo]})
            return out
        if path.endswith("/issues"):
            return [{"title": "Dependency Dashboard", "updated_at": dash[repo]}] if repo in dash else []
        return {"created_at": born.get(repo, ago(days=400))}
    return api


class Watch(unittest.TestCase):
    def run_check(self, cfg=CFG, **kw):
        return rw.check(cfg, NOW, fake(**kw))

    def test_all_fresh(self):
        self.assertEqual(self.run_check(run_at=ago(hours=20), prs={"o/a": ago(days=3)}, dash={"o/b": ago(days=10)}), [])

    def test_runner_stale_names_when(self):
        p = self.run_check(run_at=ago(hours=40), prs={"o/a": ago(days=3), "o/b": ago(days=3)})
        self.assertEqual(len(p), 1)
        self.assertIn("o/runner", p[0])
        self.assertIn("no heartbeat since 2026-12-06 15:00 UTC", p[0])

    def test_missing_heartbeat_branch_is_stale(self):
        p = self.run_check(prs={"o/a": ago(days=3), "o/b": ago(days=3)})
        self.assertIn("does not exist", p[0])

    def test_repo_stale(self):
        p = self.run_check(run_at=ago(hours=1), prs={"o/a": ago(days=30), "o/b": ago(days=2)})
        self.assertEqual(len(p), 1)
        self.assertIn("o/a", p[0])
        self.assertIn("2026-11-08", p[0])

    def test_dashboard_counts(self):
        self.assertEqual(self.run_check(run_at=ago(hours=1), prs={"o/a": ago(days=30), "o/b": ago(days=2)},
                                        dash={"o/a": ago(days=2)}), [])

    def test_exempt_repo_is_skipped(self):
        cfg = dict(CFG, exempt={"o/a": "holds no dependencies"})
        self.assertEqual(self.run_check(cfg, run_at=ago(hours=1), prs={"o/b": ago(days=1)}), [])

    def test_never_active_repo(self):
        old = self.run_check(run_at=ago(hours=1), prs={"o/b": ago(days=1)})
        self.assertIn("since it was created", old[0])
        young = self.run_check(run_at=ago(hours=1), prs={"o/b": ago(days=1)}, born={"o/a": ago(days=5)})
        self.assertEqual(young, [])

    def test_pull_request_inside_the_window_is_enough(self):
        self.assertEqual(self.run_check(run_at=ago(hours=1), prs={"o/a": ago(days=20), "o/b": ago(days=20)}), [])


if __name__ == "__main__":
    unittest.main()
