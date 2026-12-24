#!/usr/bin/env python3
"""Tests for release selection (docs/12, "How a server follows Machine").

    python3 scripts/tests/test_release_selection.py

The tests build a bare "origin" with a main branch of dated commits, some
carrying release tags, and run the Release workflow's decision step and the
shared preset reader against it. No test
contacts GitHub.
"""
import hashlib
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
        f"github>backbar-dev/machine//renovate/{name}.json5#{tag}" for name in ("server", "server-demo")]})


class ReleaseTags(unittest.TestCase):
    def workflow(self):
        """Origin, a work tree holding the release scripts, and the job's steps by name."""
        import yaml

        root = Path(HERE).parents[1]
        doc = yaml.safe_load((root / ".github/workflows/release.yml").read_text())
        self.assertNotIn("concurrency", doc)
        job = doc["jobs"]["release"]
        self.assertEqual(job["permissions"], {"contents": "write"})
        steps = {step["name"]: step for step in job["steps"]}
        self.assertEqual(job["steps"][0]["name"], "Check the commit is main's head")
        origin = Origin()
        self.addCleanup(shutil.rmtree, origin.dir)
        work = Path(origin.work)
        for path in ("scripts/release-tag.sh", "scripts/upgrading-notes.py", "scripts/server/presets.py"):
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(root / path, work / path)
        sh(work, "git", "add", "scripts")
        # GitHub's address for the repository goes to the local origin.
        config = Path(origin.dir) / "gitconfig"
        sh(work, "git", "config", "--file", str(config), f"url.{origin.bare}.insteadOf",
           "https://github.com/example/machine")
        fake = Path(origin.dir) / "bin"
        fake.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=str(config), GITHUB_REPOSITORY="example/machine",
                        RUNNER_TEMP=str(work), GITHUB_OUTPUT=str(work / "output"),
                        PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", GH_CALLS=str(work / "gh-calls"))
        (fake / "gh").write_text('#!/bin/sh\necho "$@" >> "$GH_CALLS"\nexit "${GH_EXIT:-0}"\n')
        (fake / "gh").chmod(0o755)
        return origin, work, steps

    def step(self, work, steps, name, sha, **extra):
        (work / "output").write_text("")
        (work / "notes.md").unlink(missing_ok=True)
        env = {**self.env, "SHA": sha, "TESTED": sha, **extra}
        result = subprocess.run(["bash", "-c", steps[name]["run"]], cwd=work, capture_output=True, text=True, env=env)
        return result, (work / "output").read_text().strip()

    def test_dispatched_release_waits_for_the_same_ci(self):
        import yaml

        workflows = Path(HERE).parents[1] / ".github/workflows"
        release = yaml.safe_load((workflows / "release.yml").read_text())
        ci = yaml.safe_load((workflows / "ci.yml").read_text())
        self.assertIn("workflow_dispatch", release[True])  # YAML 1.1 reads on as True.
        self.assertIn("workflow_call", ci[True])
        jobs = release["jobs"]
        self.assertEqual(jobs["ci"]["uses"], "./.github/workflows/ci.yml")
        self.assertEqual(jobs["release"]["needs"], ["ci", "upgrade"])
        self.assertIn("needs.ci.result == 'success'", jobs["release"]["if"])
        post = jobs["mutations"]
        self.assertEqual(post["needs"], "release")
        self.assertEqual(post["uses"], "./.github/workflows/security-mutations.yml")
        self.assertIs(post["with"]["check_release_tag"], True)

    def test_nothing_is_released_without_the_upgrade_test(self):
        import yaml

        workflows = Path(HERE).parents[1] / ".github/workflows"
        jobs = yaml.safe_load((workflows / "release.yml").read_text())["jobs"]
        test = yaml.safe_load((workflows / "upgrade-test.yml").read_text())
        upgrade, release = jobs["upgrade"], jobs["release"]
        self.assertEqual(upgrade["uses"], "./.github/workflows/upgrade-test.yml")
        self.assertEqual(upgrade["needs"], ["ci", "engine"])
        self.assertTrue(upgrade["if"].startswith("!cancelled() && needs.engine.result == 'success' && ("))
        self.assertIn("needs.ci.result == 'success'", upgrade["if"])
        # The engine that this commit names is published first, by the same rule.
        engine = jobs["engine"]
        self.assertEqual((engine["uses"], engine["needs"]), ("./.github/workflows/deployd-release.yml", "ci"))
        self.assertEqual(engine["if"].replace("!cancelled() && (", "!cancelled() && needs.engine.result == 'success' && (", 1), upgrade["if"])
        self.assertEqual(engine["with"]["sha"], release["env"]["SHA"])
        # The commit tested is the commit released, and the test cannot write.
        self.assertEqual(upgrade["with"]["sha"], release["env"]["SHA"])
        self.assertEqual(upgrade["permissions"], {"contents": "read"})
        self.assertEqual(test["permissions"], {"contents": "read"})
        self.assertTrue(release["if"].startswith("!cancelled() && needs.upgrade.result == 'success' && ("))
        # Only the step that ran the whole test names a tested commit.
        job = test["jobs"]["upgrade"]
        self.assertEqual(test[True]["workflow_call"]["outputs"]["tested"]["value"], "${{ jobs.upgrade.outputs.tested }}")
        self.assertEqual(job["outputs"]["tested"], "${{ steps.test.outputs.tested }}")
        naming = [s for s in job["steps"] if "tested=" in s.get("run", "")]
        self.assertEqual([s["id"] for s in naming], ["test"])
        run = naming[0]["run"].strip().splitlines()
        self.assertEqual(run[0], "set -euo pipefail")
        # The whole line: anything added to it could hide a failure.
        self.assertEqual(run[1], 'bash scripts/drillbox/upgrade-test.sh "$RUNNER_TEMP/box/box.json" "$LAST" "$SHA" "$RUNNER_TEMP/upgrade"')
        self.assertEqual(run[2:], ['echo "tested=$SHA" >> "$GITHUB_OUTPUT"'])
        for step in job["steps"]:
            self.assertNotIn("continue-on-error", step)
        # The step that creates the release refuses any other commit.
        origin, work, steps = self.workflow()
        origin.commit(3, "v2026.12.01")
        head = origin.commit(1)
        origin.publish()
        create = steps["Create the release"]
        self.assertEqual(create["env"]["TESTED"], "${{ needs.upgrade.outputs.tested }}")
        for tested in ("", "0" * 40):
            result, _ = self.step(work, steps, "Create the release", head, TAG="v2026.12.02", TESTED=tested)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((work / "gh-calls").exists())
        result, _ = self.step(work, steps, "Create the release", head, TAG="v2026.12.02", TESTED=head)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("release create v2026.12.02", (work / "gh-calls").read_text())

    def test_a_failed_upgrade_test_is_alerted_and_says_whose_fault_it_is(self):
        import yaml

        workflows = Path(HERE).parents[1] / ".github/workflows"
        alert = yaml.safe_load((workflows / "release.yml").read_text())["jobs"]["upgrade-alert"]
        self.assertEqual(alert["needs"], ["engine", "upgrade"])
        self.assertEqual(alert["if"], "always() && (needs.engine.result == 'failure' || needs.engine.result == 'cancelled' || needs.upgrade.result == 'failure' || needs.upgrade.result == 'cancelled')")
        (send,) = alert["steps"]
        self.assertEqual(send["env"]["VERDICT"], "${{ (needs.engine.result == 'failure' || needs.engine.result == 'cancelled') && 'engine' || needs.upgrade.outputs.verdict }}")
        test = yaml.safe_load((workflows / "upgrade-test.yml").read_text())
        self.assertEqual(test[True]["workflow_call"]["outputs"]["verdict"]["value"], "${{ jobs.upgrade.outputs.verdict }}")
        job = test["jobs"]["upgrade"]
        self.assertEqual(job["outputs"]["verdict"], "${{ steps.verdict.outputs.verdict }}")
        (say,) = [s for s in job["steps"] if s.get("id") == "verdict"]
        self.assertTrue(say["if"].startswith("failure() && "))
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            (work / "upgrade").mkdir()
            (work / "curl").write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$RUNNER_TEMP/sent"\n')
            (work / "curl").chmod(0o755)
            env = dict(os.environ, RUNNER_TEMP=d, GITHUB_OUTPUT=d + "/output", PATH=f"{d}{os.pathsep}{os.environ['PATH']}",
                       REPO="example/machine", RUN_URL="https://example.org/run", NTFY_TOKEN="", NTFY_URL="https://example.org/t")
            for line, verdict, words in (("10:00:00 upgrade test: FAIL: x", "candidate", "fault is probably in the new commit or in the last release's updater"),
                                         ("10:00:00 upgrade test: NOT TESTED: x", "server", "or GitHub did not answer"),
                                         (None, "server", "could not be built on the last release"),
                                         ("10:00:00 upgrade test: restarting", "", "ended before it could say")):
                with self.subTest(line=line):
                    log = work / "upgrade/upgrade-test.log"
                    log.write_text("earlier\n" + line + "\n") if line else log.unlink()
                    (work / "output").write_text("")
                    subprocess.run(["bash", "-c", say["run"]], check=True, capture_output=True, env=env)
                    self.assertEqual((work / "output").read_text(), f"verdict={verdict}\n")
                    subprocess.run(["bash", "-c", send["run"]], check=True, capture_output=True, env={**env, "VERDICT": verdict})
                    self.assertIn(words, (work / "sent").read_text())
            subprocess.run(["bash", "-c", send["run"]], check=True, capture_output=True, env={**env, "VERDICT": "engine"})
            said = (work / "sent").read_text()
            self.assertIn("because the deploy engine was not published", said)
            self.assertNotIn("the upgrade test did not pass", said)
            (work / "sent").unlink()
            quiet = subprocess.run(["bash", "-c", send["run"]], check=True, capture_output=True, text=True,
                                   env={**env, "VERDICT": "server", "NTFY_URL": ""})
            self.assertIn("no ntfy alert was sent", quiet.stdout)
            self.assertFalse((work / "sent").exists())

    def test_only_a_dated_release_becomes_githubs_latest(self):
        workflows = Path(HERE).parents[1] / ".github/workflows"
        found = {}
        for path in sorted(workflows.glob("*.yml")):
            for line in path.read_text().splitlines():
                if "gh release create" in line:
                    found.setdefault(path.name, []).append([w for w in line.split() if w.startswith("--latest")])
        self.assertEqual(found, {"deployd-release.yml": [["--latest=false"]], "release.yml": [["--latest"]]})

    GH = r"""#!/bin/bash
# The releases are folders in $GH_RELEASES.
echo "$*" >> "$GH_CALLS"
r="$GH_RELEASES/$3"
case "$1 $2" in
  "release view") [[ -d "$r" ]] || exit 1; if [[ -e "$r.draft" ]]; then echo true; else echo false; fi
    if [[ -e "$r.looks" ]]; then rm "$r.looks" "$r.draft"; fi ;;
  "release download") mkdir -p "$5" && cp "$r"/* "$5"/ ;;
  "release create")
    if [[ -n "${GH_RACE:-}" ]]; then mkdir "$r"; cp deployd/dist/* "$r"/; exit 1; fi
    [[ -z "${GH_DOWN:-}" ]] || exit 1
    mkdir "$r" && cp deployd/dist/* "$r"/ ;;
esac
"""

    def test_an_engine_version_is_published_once(self):
        import yaml

        doc = yaml.safe_load((Path(HERE).parents[1] / ".github/workflows/deployd-release.yml").read_text())
        self.assertEqual(list(doc[True]), ["workflow_call"])
        publish = doc["jobs"]["publish"]["steps"][-1]

        def build(content):
            sums = ""
            for arch in ("amd64", "arm64"):
                (work / f"deployd/dist/vps-deployd-linux-{arch}").write_text(content + arch)
                sums += f"{hashlib.sha256((content + arch).encode()).hexdigest()}  vps-deployd-linux-{arch}\n"
            (work / "deployd/SHA256SUMS").write_text(sums)

        def run(**extra):
            (work / "calls").write_text("")
            r = subprocess.run(["bash", "-c", publish["run"]], cwd=work, capture_output=True, text=True, env={**env, **extra})
            return r.returncode, "release create" in (work / "calls").read_text(), r.stdout

        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            for folder in ("bin", "releases", "deployd/dist"):
                (work / folder).mkdir(parents=True)
            (work / "bin/gh").write_text(self.GH)
            (work / "bin/gh").chmod(0o755)
            (work / "bin/sleep").write_text('#!/bin/sh\necho "$1" >> "$RUNNER_TEMP/slept"\n')
            (work / "bin/sleep").chmod(0o755)
            env = dict(os.environ, PATH=f"{d}/bin{os.pathsep}{os.environ['PATH']}", RUNNER_TEMP=d, SHA="0" * 40,
                       GH_CALLS=d + "/calls", GH_RELEASES=d + "/releases")
            (work / "deployd/VERSION").write_text("1.0\n")
            build("one")
            self.assertEqual(run()[:2], (0, True))
            release = work / "releases/deployd-v1.0"
            before = {p.name: p.read_bytes() for p in release.iterdir()}
            self.assertEqual(sorted(before), ["SHA256SUMS", "vps-deployd-linux-amd64", "vps-deployd-linux-arm64"])
            self.assertEqual(run()[:2], (0, False))
            # A draft cannot be downloaded by a server.
            (work / "releases/deployd-v1.0.draft").touch()
            code, created, said = run()
            self.assertEqual((code, created), (1, False))
            self.assertIn("has stayed a draft", said)
            self.assertEqual((work / "slept").read_text(), "10\n" * 6)
            # Another run is uploading its files, and then publishes the draft.
            (work / "releases/deployd-v1.0.looks").touch()
            self.assertEqual(run()[:2], (0, False))
            # Other bytes under the same version are refused, and replace nothing.
            build("two")
            code, created, said = run()
            self.assertEqual((code, created), (1, False))
            self.assertIn("was published with other bytes", said)
            self.assertEqual({p.name: p.read_bytes() for p in release.iterdir()}, before)
            build("one")
            (release / "vps-deployd-linux-arm64").write_text("broken")
            self.assertEqual(run()[:2], (1, False))
            # Another run publishes the version between the look and the create.
            (work / "deployd/VERSION").write_text("1.1\n")
            self.assertEqual(run(GH_RACE="1")[:2], (0, True))
            (work / "deployd/VERSION").write_text("1.2\n")
            self.assertEqual(run(GH_DOWN="1")[:2], (1, True))

    def test_only_mains_head_reaches_the_release_path(self):
        origin, work, steps = self.workflow()
        older = origin.commit(3, "v2026.12.01")
        head = origin.commit(1)
        origin.publish()
        name = "Check the commit is main's head"
        for sha in (older, "0" * 40):
            result, out = self.step(work, steps, name, sha)
            self.assertEqual((result.returncode, out), (0, ""), result.stderr)
            self.assertIn("Not main's head", result.stdout)
        result, out = self.step(work, steps, name, head)
        self.assertEqual((result.returncode, out), (0, "head=true"), result.stderr)
        for step in steps.values():
            if step["name"] not in (name, "Create the release"):
                self.assertEqual(step.get("if"), "steps.head.outputs.head == 'true'", step["name"])
        # A failed read of main fails closed.
        result, out = self.step(work, steps, name, head, GITHUB_REPOSITORY="example/missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(out, "")

    def test_the_tag_follows_the_highest_release_on_the_first_parent_line(self):
        origin, work, steps = self.workflow()
        decide = "Decide the tag and write the notes"
        origin.commit(6, "v2026.12.18")
        parent = origin.commit(5, "v2026.12.18.12")
        tagged = origin.commit(4, "v2026.12.18.11", annotated=True)   # a lower name, created later
        head = origin.commit(1)
        origin.publish()
        result, out = self.step(work, steps, decide, head)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(out, r"^tag=v2027\.01\.14$")
        self.assertIn("after v2026.12.18.12.", (work / "notes.md").read_text())
        # A late annotation on an older commit does not become the last release.
        when = f"{NOW} +0000"
        sh(work, "git", "tag", "-a", "-m", "late", "v2026.12.17", parent,
           env=dict(os.environ, GIT_COMMITTER_DATE=when))
        self.assertRegex(self.step(work, steps, decide, head)[1], r"^tag=v2027\.01\.14$")
        sh(work, "git", "tag", "-d", "v2026.12.17")
        # A covered head is not released again, and nothing is published.
        sh(work, "git", "tag", "v2027.01.14", head)
        result, out = self.step(work, steps, decide, head)
        self.assertEqual((result.returncode, out), (0, ""))
        self.assertIn("Already shipped in v2027.01.14", result.stdout)
        sh(work, "git", "tag", "-d", "v2027.01.14")
        self.assertIsNotNone(tagged)

    def test_refusals_print_no_tag(self):
        origin, work, steps = self.workflow()
        decide = "Decide the tag and write the notes"
        base = origin.commit(5, "v2026.12.18")
        origin.commit(4)
        # A release tag on a merged side branch is off the first-parent line.
        sh(work, "git", "switch", "-q", "-c", "side", base)
        (work / "g").write_text("side")
        sh(work, "git", "add", "g")
        when = f"{NOW - 3 * DAY} +0000"
        dated = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        sh(work, "git", "commit", "-qm", "side", env=dated)
        sh(work, "git", "tag", "v2026.12.30")
        sh(work, "git", "switch", "-q", "main")
        sh(work, "git", "merge", "-q", "--no-ff", "-m", "merge", "side", env=dated)
        merged = sh(work, "git", "rev-parse", "HEAD")
        result, out = self.step(work, steps, decide, merged)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(out, "")
        self.assertFalse((work / "notes.md").exists())
        sh(work, "git", "tag", "-d", "v2026.12.30")
        self.assertRegex(self.step(work, steps, decide, merged)[1], r"^tag=v2027\.01\.12$")
        # A backdated commit whose name would not advance is refused.
        sh(work, "git", "tag", "v2027.01.13", merged)
        backdated = origin.commit(10)
        result, out = self.step(work, steps, decide, backdated)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(out, "")
        self.assertIn("would not sort after v2027.01.13", result.stderr)

    def test_publish_rechecks_main_and_survives_a_lost_race(self):
        origin, work, steps = self.workflow()
        create = "Create the release"
        head = origin.commit(1)
        origin.publish()
        (work / "notes.md").write_text("notes")
        calls = work / "gh-calls"
        result, _ = self.step(work, steps, create, head, TAG="v2027.01.14")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"release create v2027.01.14 --latest --repo example/machine --target {head}", calls.read_text())
        calls.unlink()
        # The publisher refuses and nothing covers the head: the job fails.
        result, _ = self.step(work, steps, create, head, TAG="v2027.01.14", GH_EXIT="1")
        self.assertNotEqual(result.returncode, 0)
        # Another run released the head first: the loser stops quietly.
        sh(work, "git", "tag", "v2027.01.14", head)
        sh(work, "git", "push", "-q", "origin", "v2027.01.14")
        sh(work, "git", "tag", "-d", "v2027.01.14")
        result, _ = self.step(work, steps, create, head, TAG="v2027.01.14", GH_EXIT="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already released", result.stdout)
        calls.unlink()
        # Main moved while the job ran: nothing is published.
        newer = origin.commit(0)
        origin.publish()
        result, _ = self.step(work, steps, create, head, TAG="v2027.01.14")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Main moved to {newer}", result.stdout)
        self.assertFalse(calls.exists())
        # A failed read of main fails closed.
        result, _ = self.step(work, steps, create, head, TAG="v2027.01.14", GITHUB_REPOSITORY="example/missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(calls.exists())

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
