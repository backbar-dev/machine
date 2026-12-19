#!/usr/bin/env python3
"""Tests for release selection (docs/12, "Following releases instead of main").

    python3 scripts/tests/test_release_selection.py

The tests build a bare "origin" with a main branch of dated commits, some
carrying release tags, and run the Release workflow's decision step and the
shared preset reader against it. No test
contacts GitHub.
"""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
PRESETS = os.path.join(HERE, "..", "server", "presets.py")
DAY = 86400
NOW = 1_800_000_000


def sh(cwd, *args, env=None):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env)
    if p.returncode != 0:
        raise AssertionError(f"{args}: {p.stderr}")
    return p.stdout.strip()


class Origin:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.bare = os.path.join(self.dir, "origin.git")
        self.work = os.path.join(self.dir, "work")
        sh(self.dir, "git", "init", "-q", "--bare", "-b", "main", self.bare)
        sh(self.dir, "git", "init", "-q", "-b", "main", self.work)
        for k, v in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
            sh(self.work, "git", "config", k, v)
        sh(self.work, "git", "remote", "add", "origin", self.bare)
        self.n = 0

    def commit(self, days_ago, tag=None, annotated=False):
        """A commit on main dated DAYS_AGO before NOW, optionally tagged."""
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
        return sha

    def publish(self):
        sh(self.work, "git", "push", "-q", "--tags", "origin", "main")
        sh(self.work, "git", "fetch", "-q", "origin")


def preset_config(tag):
    return json.dumps({"extends": ["config:recommended"] + [
        f"github>backbar-dev/machine//renovate/{name}.json5#{tag}" for name in ("server", "image-waits")]})


class ReleaseTags(unittest.TestCase):
    def test_release_workflow_tags_only_mains_head(self):
        import yaml

        root = Path(HERE).parents[1]
        steps = yaml.safe_load((root / ".github/workflows/release.yml").read_text())["jobs"]["release"]["steps"]
        decide = next(step["run"] for step in steps if step.get("id") == "tag")
        origin = Origin()
        self.addCleanup(shutil.rmtree, origin.dir)
        work = Path(origin.work)
        output, notes = work / "output", work / "notes.md"

        def decide_for(sha, *, refuse=False):
            sh(work, "git", "switch", "-q", "--detach", sha)
            output.write_text("")
            notes.unlink(missing_ok=True)
            env = dict(os.environ, GITHUB_OUTPUT=str(output), RUNNER_TEMP=str(work), SHA=sha)
            result = subprocess.run(["bash", "-c", decide], cwd=work, capture_output=True, text=True, env=env)
            if refuse:
                self.assertNotEqual(result.returncode, 0, result.stdout)
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
            if refuse or not output.read_text():
                self.assertFalse(notes.exists())
            return output.read_text().strip(), result.stdout

        for path in ("scripts/release-tag.sh", "scripts/upgrading-notes.py", "scripts/server/presets.py"):
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(root / path, work / path)
        sh(work, "git", "add", "scripts")
        first = origin.commit(5, "v2026.12.01")
        origin.commit(4)
        released = origin.commit(3, "v2026.12.02.11", annotated=True)
        delayed = origin.commit(2)
        head = origin.commit(1, "v2026.12.02.01")  # Not a calendar release.
        origin.publish()

        # A delayed run for an older commit releases nothing; the head's does.
        for sha in (first, released, delayed):
            with self.subTest(older=sha):
                out, log = decide_for(sha)
                self.assertEqual(out, "")
                self.assertIn("Not main's head", log)
        out, _ = decide_for(head)
        self.assertRegex(out, r"^tag=v[0-9]{4}\.[0-9]{2}\.[0-9]{2}$")
        self.assertIn("after v2026.12.02.11.", notes.read_text())

        # A head already covered by a release tag is not released again.
        sh(work, "git", "tag", out.removeprefix("tag="), head)
        sh(work, "git", "push", "-q", "--tags", "origin")
        out, log = decide_for(head)
        self.assertEqual(out, "")
        self.assertIn("Already shipped in", log)

        # A merged side branch is reachable from main but off its
        # first-parent line: its commit is never the head, and a release
        # tag on it stops the head's run for a person to look at.
        sh(work, "git", "switch", "-q", "-c", "side", delayed)
        (work / "g").write_text("side")
        sh(work, "git", "add", "g")
        when = f"{NOW} +0000"
        sh(work, "git", "commit", "-qm", "side", env=dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when))
        side = sh(work, "git", "rev-parse", "HEAD")
        sh(work, "git", "switch", "-q", "main")
        sh(work, "git", "merge", "-q", "--no-ff", "-m", "merge", "side")
        origin.publish()
        merged = sh(work, "git", "rev-parse", "HEAD")
        out, log = decide_for(side)
        self.assertEqual(out, "")
        self.assertIn("Not main's head", log)
        sh(work, "git", "tag", "v2026.12.04", side)
        decide_for(merged, refuse=True)
        sh(work, "git", "tag", "-d", "v2026.12.04")
        self.assertRegex(decide_for(merged)[0], r"^tag=v")

        # Without the tracking ref for main, nothing is published.
        sh(work, "git", "update-ref", "-d", "refs/remotes/origin/main")
        decide_for(merged, refuse=True)

    def test_tag_selection_and_preset_changes_agree(self):
        presets = runpy.run_path(PRESETS)
        reader = Path(PRESETS)
        first = "v2026.12.15"
        for tag in ("v2026.12.16", first + ".2", first + ".5", first + ".10"):
            with self.subTest(tag=tag):
                new = presets["preset_change"](preset_config(first), preset_config(tag))
                self.assertEqual(new, tag)
                self.assertEqual(presets["release_tag_key"](new)[-1], int(tag[12:] or 0))
        bad = ["v2026.02.30", "vTAG", first + ".0", first + ".1", first + ".02",
               first + ".2.3", first + "-rc", first + ".2-rc", first + ".２"]
        tags = "\n".join(bad + [first + ".5", first])
        self.assertEqual(subprocess.check_output([sys.executable, "-I", str(reader)],
                                                 input=tags, text=True).strip(), first + ".5")
        for tag in bad:
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                presets["preset_change"](preset_config(first), preset_config(tag))

    def test_preset_moves_forward_in_calendar_and_numeric_order(self):
        change = runpy.run_path(PRESETS)["preset_change"]
        day = "v2026.12.15"
        for old, new in [(day, "v2026.12.01"), (day + ".2", day), (day + ".10", day + ".9")]:
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                change(preset_config(old), preset_config(new))
        self.assertEqual(change(preset_config(day + ".9"), preset_config(day + ".10")), day + ".10")

    def test_comments_cannot_move_a_nested_preset_to_the_top_level(self):
        change = runpy.run_path(PRESETS)["preset_change"]
        tag = "v2026.12.15"
        nested = preset_config(tag)
        for end in ("\n", "\r\n", "\r", "\u2028", "\u2029"):
            with self.subTest(line_end=end):
                old = '{\n// rule' + end + '"packageRules":[{\n' + nested[1:-1] + '\n// end' + end + '}]\n}'
                with self.assertRaises(ValueError):
                    change(old, old.replace(tag, tag + ".2"))
                top = "// presets" + end + nested
                self.assertEqual(change(top, top.replace(tag, tag + ".2")), tag + ".2")

    def test_reject_escaped_and_excessively_nested_preset_changes(self):
        change = runpy.run_path(PRESETS)["preset_change"]
        tag = "v2026.12.15"
        base = preset_config(tag)
        escaped = base.replace("github>", r"github\u003e")
        self.assertEqual(json.loads(escaped), json.loads(base))
        # Only the visible, literal preset may change with the scaffold.
        with self.assertRaises(ValueError):
            change(escaped, escaped.replace(tag, tag + ".2"))
        # The outer object counts once. Neither text nor comments count.
        def config(depth):
            return base[:-1] + ', "other": ' + "[" * depth + '"[[["' + "]" * depth + "/* {{{ */}"

        allowed = config(31)
        self.assertEqual(change(allowed, allowed.replace(tag, tag + ".2")), tag + ".2")
        objects = base[:-1] + ', "other": ' + '{"k":' * 32 + "0" + "}" * 33
        for nested in (config(32), config(1001), config(sys.getrecursionlimit() + 1), objects):
            for old, new, count in ((nested, base, 0), (base, nested, 1)):
                # The decoder may see the shallow file only.
                with self.subTest(size=len(nested), count=count), patch(
                        "json.loads", wraps=json.loads) as decode:
                    with self.assertRaisesRegex(ValueError, "preset nesting"):
                        change(old, new.replace(tag, tag + ".2"))
                    self.assertEqual(decode.call_count, count)

    def test_preserve_literals_and_reject_incomplete_comments(self):
        strip = runpy.run_path(PRESETS)["strip_json5"]
        sample = '{"note":",] // /*,}", "a":[1,/* trailing */],}'
        self.assertEqual(json.loads(strip(sample)), {"note": ",] // /*,}", "a": [1]})
        with self.assertRaises(ValueError):
            strip('{} /*')
        with self.assertRaises(ValueError):
            json.loads(strip('[1/* split */2]'))

    def test_the_config_check_sees_the_whole_tag(self):
        check = runpy.run_path(str(Path(HERE).parent / "server/check-renovate-config.py"))
        prefix = "github>backbar-dev/machine//renovate/server.json5#"
        tag = "v2026.12.15.2"
        for suffix in ("\n", "\nother", "\r", "\u2028"):
            with self.subTest(suffix=suffix):
                config = {"extends": [prefix + tag + suffix]}
                self.assertTrue(check["pin_problems"]("server", config, tag))

    def test_only_the_machine_preset_tags_can_travel(self):
        change = runpy.run_path(PRESETS)["preset_change"]
        a, b = "v2026.12.15", "v2026.12.15.5"
        old = "// server presets\n" + preset_config(a)
        self.assertEqual(change(old, old.replace(a, b)), b)
        for other in (old.replace("extends", "description"), old.replace("backbar-dev", "example"),
                      old.replace("}", ', "extends": []}')):
            with self.subTest(config=other), self.assertRaises(ValueError):
                change(other, other.replace(a, b))
        for new in (old.replace(a, b, 1), old.replace(a, b).replace("recommended", "base"),
                    old.replace(a, b).replace("// server", "// different")):
            with self.subTest(config=new), self.assertRaises(ValueError):
                change(old, new)


if __name__ == "__main__":
    unittest.main()
