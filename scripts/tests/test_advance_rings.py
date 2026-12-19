#!/usr/bin/env python3
"""Tests for release selection and the ring branches (docs/12, "Rings").

    python3 scripts/tests/test_advance_rings.py

Each test builds a bare "origin" with a main branch of dated commits, some
carrying release tags, clones it, and runs the script against the clone
with a fixed --now. A local stand-in for gh applies the two supported Git
refs requests to that bare repository. No test contacts GitHub.
"""
import datetime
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
SCRIPT = os.path.join(HERE, "..", "advance-rings.py")
DAY = 86400
NOW = 1_800_000_000


def sh(cwd, *args, env=None):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env)
    if p.returncode != 0:
        raise AssertionError(f"{args}: {p.stderr}")
    return p.stdout.strip()


FAKE_GH = r"""#!/usr/bin/env python3
import json
import os
import subprocess
import sys

args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as log:
    print(json.dumps(args), file=log)
if os.environ["REPLY"] == "refuse":
    sys.exit("HTTP 403")

def git(*args):
    return subprocess.check_output(["git", "--git-dir", os.environ["BARE"], *args], text=True).strip()

api, method, verb, url, flag, value, flag2, value2 = args
assert [api, method, flag] == ["api", "-X", "-f"]
base = "repos/example/machine/git/refs"
if verb == "POST":
    assert url == base and flag2 == "-f"
    ref = value.removeprefix("ref=")
    sha = value2.removeprefix("sha=")
    old = "0" * 40
else:
    assert verb == "PATCH" and url.startswith(base + "/heads/")
    assert [flag2, value2] == ["-F", "force=false"]
    ref = "refs" + url[len(base):]
    sha = value.removeprefix("sha=")
    old = git("rev-parse", "--verify", ref)
    git("merge-base", "--is-ancestor", old, sha)
assert ref in ("refs/heads/ring-3", "refs/heads/ring-7")
git("update-ref", ref, sha, old)
print(json.dumps({"ref": ref, "object": {"type": "commit", "sha": sha}})
      if not os.environ["REPLY"] else os.environ["REPLY"])
"""


class Origin:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.bare = os.path.join(self.dir, "origin.git")
        self.work = os.path.join(self.dir, "work")
        self.clone = os.path.join(self.dir, "clone")
        sh(self.dir, "git", "init", "-q", "--bare", "-b", "main", self.bare)
        sh(self.dir, "git", "init", "-q", "-b", "main", self.work)
        for k, v in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
            sh(self.work, "git", "config", k, v)
        sh(self.work, "git", "remote", "add", "origin", self.bare)
        self.n = 0
        self.releases = []
        self.log = os.path.join(self.dir, "calls.jsonl")
        gh = os.path.join(self.dir, "gh")
        with open(gh, "w") as f:
            f.write(FAKE_GH)
        os.chmod(gh, 0o700)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def commit(self, days_ago, tag=None, annotated=False, published_days_ago=None):
        """A commit on main dated DAYS_AGO before NOW, optionally tagged and
        released; the release is published PUBLISHED_DAYS_AGO before NOW
        (the commit's own age unless given)."""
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
            pub = published_days_ago if published_days_ago is not None else days_ago
            self.release(tag, sha, pub)
        return sha

    def release(self, tag, sha, published_days_ago, **extra):
        when = datetime.datetime.fromtimestamp(NOW - int(published_days_ago * DAY), datetime.timezone.utc)
        self.releases.append(dict({"tag_name": tag, "target_commitish": sha, "draft": False, "prerelease": False,
                                   "published_at": when.strftime("%Y-%m-%dT%H:%M:%SZ")}, **extra))

    def publish(self):
        sh(self.work, "git", "push", "-q", "--tags", "origin", "main")

    def set_ring(self, ring, sha, force=False):
        sh(self.work, "git", "push", "-q", *(["--force"] if force else []), "origin", f"{sha}:refs/heads/{ring}")

    def ring(self, ring):
        p = subprocess.run(["git", "--git-dir", self.bare, "rev-parse", "-q", "--verify", f"refs/heads/{ring}"],
                           capture_output=True, text=True)
        return p.stdout.strip() or None

    def run(self, *args, now=NOW, reply="", repository="example/machine"):
        if not os.path.isdir(self.clone):
            sh(self.dir, "git", "clone", "-q", self.bare, self.clone)
            sh(self.clone, "git", "config", "user.name", "t")
            sh(self.clone, "git", "config", "user.email", "t@example.org")
        rel = os.path.join(self.dir, "releases.jsonl")
        with open(rel, "w") as f:
            f.write("".join(json.dumps(r) + "\n" for r in self.releases))
        env = dict(os.environ, PATH=self.dir + os.pathsep + os.environ["PATH"],
                   GITHUB_REPOSITORY=repository, BARE=self.bare, CALLS=self.log, REPLY=reply)
        return subprocess.run([sys.executable, "-I", SCRIPT, "--repo", self.clone, "--releases", rel,
                               "--now", str(now), *args],
                              capture_output=True, text=True, env=env)


class ReleaseCredentials(unittest.TestCase):
    def test_git_does_not_inherit_the_ref_token(self):
        git = runpy.run_path(SCRIPT)["git"]
        with patch.dict(os.environ, GH_TOKEN="write-token"), patch("subprocess.run") as run:
            git(".", "fetch", check=False)
            self.assertNotIn("GH_TOKEN", run.call_args.kwargs["env"])

    def test_only_ref_writes_mint_a_machine_token(self):
        import yaml

        workflows = Path(HERE).parents[1] / ".github/workflows"
        for name, job, gate in (
            ("release", "release", "steps.tag.outputs.tag != ''"),
            ("rings", "advance", "github.event_name == 'workflow_dispatch'"),
        ):
            with self.subTest(name=name):
                source = (workflows / (name + ".yml")).read_text()
                flow = yaml.safe_load(source)
                # PyYAML reads the unquoted key 'on' as True.
                events = flow[True]
                if name == "release":
                    self.assertEqual(events, {"workflow_run": {
                        "workflows": ["CI"], "types": ["completed"], "branches": ["main"]}})
                else:
                    self.assertEqual(set(events), {"schedule", "workflow_dispatch"})
                self.assertEqual(flow["permissions"], {"contents": "read"})
                self.assertEqual(list(flow["jobs"]), [job])
                writer = flow["jobs"][job]
                self.assertNotIn("permissions", writer)
                self.assertEqual(writer["environment"], {"name": "machine-release", "deployment": False})
                steps = writer["steps"]
                conditions = ["github.repository == 'backbar-dev/machine'", "github.ref == 'refs/heads/main'"]
                if name == "release":
                    conditions += [
                        "github.event.workflow_run.event == 'push'",
                        "github.event.workflow_run.conclusion == 'success'",
                        "github.event.workflow_run.head_repository.full_name == github.repository",
                        "github.event.workflow_run.path == '.github/workflows/ci.yml'",
                    ]
                    for step in (steps[1], steps[-1]):
                        self.assertEqual(step["env"]["SHA"], "${{ github.event.workflow_run.head_sha }}")
                    self.assertIn('--target "$SHA"', steps[-1]["run"])
                else:
                    conditions.append("github.run_attempt == 1")
                    self.assertEqual(steps[1]["env"]["GH_TOKEN"], "${{ github.token }}")
                    self.assertEqual(steps[2]["if"], "github.event_name == 'schedule'")
                    self.assertNotIn("--push", steps[2]["run"])
                self.assertEqual(" ".join(writer["if"].split()), " && ".join(conditions))
                self.assertEqual(steps[0]["with"]["ref"], "${{ github.workflow_sha }}")
                self.assertIs(steps[0]["with"]["persist-credentials"], False)
                mint, write = steps[-2:]
                self.assertRegex(mint["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}$")
                self.assertEqual(mint["with"], {
                    "client-id": "${{ vars.FLEET_APP_CLIENT_ID }}",
                    "private-key": "${{ secrets.FLEET_APP_PRIVATE_KEY }}",
                    "owner": "backbar-dev", "repositories": "machine",
                    "permission-contents": "write", "permission-workflows": "write",
                })
                self.assertEqual(mint["if"], gate)
                self.assertEqual(write["if"], gate)
                token = "${{ steps." + mint["id"] + ".outputs.token }}"
                self.assertEqual(write["env"]["GH_TOKEN"], token)
                self.assertIn("gh release create" if name == "release" else "--push", write["run"])
                self.assertEqual(source.count("FLEET_APP_PRIVATE_KEY"), 1)
                self.assertEqual(source.count(token), 1)


class ReleaseTags(unittest.TestCase):
    def test_release_workflow_ignores_a_delayed_success_already_shipped(self):
        # Only the workflow revision supplies executable code. The CI
        # revision may predate the publisher, or contain an older one.
        import yaml

        root = Path(HERE).parents[1]
        steps = yaml.safe_load((root / ".github/workflows/release.yml").read_text())["jobs"]["release"]["steps"]
        decide = next(step["run"] for step in steps if step.get("id") == "tag")
        origin = Origin()
        self.addCleanup(shutil.rmtree, origin.dir)
        work = Path(origin.work)
        output, notes = work / "output", work / "notes.md"

        def decide_for(sha, *, refuse=False):
            output.write_text("")
            notes.unlink(missing_ok=True)
            env = dict(os.environ, GITHUB_OUTPUT=str(output), RUNNER_TEMP=str(work), SHA=sha, WORKFLOW_SHA=workflow)
            result = subprocess.run(["bash", "-c", decide], cwd=work, capture_output=True, text=True, env=env)
            if refuse:
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(output.read_text(), "")
                self.assertFalse(notes.exists())
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
            return output.read_text().strip()

        origin.commit(5, "v2026.12.01")
        delayed = origin.commit(4)
        released = origin.commit(3, "v2026.12.02.11", annotated=True)
        for path in ("scripts/release-tag.sh", "scripts/upgrading-notes.py", "scripts/server/presets.py"):
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(root / path, work / path)
        sh(work, "git", "add", "scripts")
        pending = origin.commit(2)
        workflow = origin.commit(1, "v2026.12.02.01")  # Not a calendar release.
        # A branch from before the tagged commit can be merged and
        # reachable from main without ever appearing in its release order.
        sh(work, "git", "switch", "-q", "-c", "side", delayed)
        sh(work, "git", "checkout", "main", "--", "scripts")
        sh(work, "git", "commit", "-qm", "side")
        side = sh(work, "git", "rev-parse", "HEAD")
        sh(work, "git", "switch", "-q", "main")
        sh(work, "git", "merge", "-q", "--no-ff", "-m", "merge", "side")
        merged = sh(work, "git", "rev-parse", "HEAD")
        origin.publish()
        sh(work, "git", "switch", "-q", "--detach", pending)
        off = origin.commit(0, "v2026.12.03")  # Unmerged experiment.
        sh(work, "git", "switch", "-q", "--detach", workflow)
        for sha in (side, off):
            with self.subTest(refused=sha):
                decide_for(sha, refuse=True)
        for sha in (delayed, released):
            with self.subTest(commit=sha):
                self.assertIn(decide_for(sha), ("", "tag="))
                self.assertFalse(notes.exists())
        # A newer push alone must not suppress the latest successful build.
        for sha in (pending, merged):
            self.assertRegex(decide_for(sha), r"^tag=v[0-9]{4}\.[0-9]{2}\.[0-9]{2}$")
            self.assertIn("after v2026.12.02.11.", notes.read_text())
        # Neither a wrong publisher checkout nor an absent tracking ref may publish.
        workflow = delayed
        decide_for(merged, refuse=True)
        workflow = merged
        sh(work, "git", "switch", "-q", "--detach", workflow)
        self.assertTrue(decide_for(merged).startswith("tag=v"))
        sh(work, "git", "update-ref", "-d", "refs/remotes/origin/main")
        decide_for(merged, refuse=True)

    def test_tag_selection_and_preset_changes_agree(self):
        presets = runpy.run_path(SCRIPT)["presets"]
        reader = Path(HERE).parent / "server/presets.py"
        first = "v2026.12.15"
        for tag in ("v2026.12.16", first + ".2", first + ".5", first + ".10"):
            with self.subTest(tag=tag):
                new = presets["preset_change"](ReleaseAge.config(first), ReleaseAge.config(tag), ring=True)
                self.assertEqual(new, tag)
                self.assertEqual(presets["release_tag_key"](new)[-1], int(tag[12:] or 0))
        bad = ["v2026.02.30", "vTAG", first + ".0", first + ".1", first + ".02",
               first + ".2.3", first + "-rc", first + ".2-rc", first + ".２"]
        tags = "\n".join(bad + [first + ".5", first])
        self.assertEqual(subprocess.check_output([sys.executable, "-I", str(reader)],
                                                 input=tags, text=True).strip(), first + ".5")
        for tag in bad:
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                presets["preset_change"](ReleaseAge.config(first), ReleaseAge.config(tag))

    def test_preset_moves_forward_in_calendar_and_numeric_order(self):
        change = runpy.run_path(SCRIPT)["presets"]["preset_change"]
        day = "v2026.12.15"
        for old, new in [(day, "v2026.12.01"), (day + ".2", day), (day + ".10", day + ".9")]:
            for ring in (False, True):
                with self.subTest(old=old, new=new, ring=ring), self.assertRaises(ValueError):
                    change(ReleaseAge.config(old), ReleaseAge.config(new), ring=ring)
        self.assertEqual(change(ReleaseAge.config(day + ".9"), ReleaseAge.config(day + ".10")), day + ".10")

    def test_comments_cannot_move_a_nested_preset_to_the_top_level(self):
        change = runpy.run_path(SCRIPT)["presets"]["preset_change"]
        tag = "v2026.12.15"
        nested = ReleaseAge.config(tag)
        for end in ("\n", "\r\n", "\r", "\u2028", "\u2029"):
            with self.subTest(line_end=end):
                old = '{\n// rule' + end + '"packageRules":[{\n' + nested[1:-1] + '\n// end' + end + '}]\n}'
                with self.assertRaises(ValueError):
                    change(old, old.replace(tag, tag + ".2"))
                top = "// presets" + end + nested
                self.assertEqual(change(top, top.replace(tag, tag + ".2")), tag + ".2")

    def test_reject_escaped_and_excessively_nested_preset_changes(self):
        change = runpy.run_path(SCRIPT)["presets"]["preset_change"]
        tag = "v2026.12.15"
        base = ReleaseAge.config(tag)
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
            for ring in (True, False):
                for old, new, count in ((nested, base, 0), (base, nested, 1)):
                    # The decoder may see the shallow file only.
                    with self.subTest(size=len(nested), ring=ring, count=count), patch(
                            "json.loads", wraps=json.loads) as decode:
                        with self.assertRaisesRegex(ValueError, "preset nesting"):
                            change(old, new.replace(tag, tag + ".2"), ring=ring)
                        self.assertEqual(decode.call_count, count)

    def test_preserve_literals_and_reject_incomplete_comments(self):
        strip = runpy.run_path(SCRIPT)["presets"]["strip_json5"]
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
        change = runpy.run_path(SCRIPT)["presets"]["preset_change"]
        a, b = "v2026.12.15", "v2026.12.15.5"
        old = "// server presets\n" + ReleaseAge.config(a)
        self.assertEqual(change(old, old.replace(a, b)), b)
        for other in (old.replace("extends", "description"), old.replace("backbar-dev", "example"),
                      old.replace("}", ', "extends": []}')):
            with self.subTest(config=other), self.assertRaises(ValueError):
                change(other, other.replace(a, b))
        for new in (old.replace(a, b, 1), old.replace(a, b).replace("recommended", "base"),
                    old.replace(a, b).replace("// server", "// different")):
            with self.subTest(config=new), self.assertRaises(ValueError):
                change(old, new)


class ReleaseAge(unittest.TestCase):
    """Use real server commits and first-parent history without a ring branch."""

    def setUp(self):
        o = self.o = Origin()
        self.addCleanup(shutil.rmtree, o.dir)
        self.old = o.commit(20, "v2026.01.01")
        self.seven = o.commit(10, "v2026.01.06", annotated=True, published_days_ago=7)
        self.three = o.commit(9, "v2026.01.05.2", published_days_ago=3)
        self.young = o.commit(8, "v2026.01.07", published_days_ago=1)
        o.publish()
        for row in o.releases:
            row["immutable"] = True
        o.releases[0]["immutable"] = False
        self.repo = Path(o.dir) / "server"
        self.repo.mkdir()
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "CI")
        self.git("config", "user.email", "ci@example.org")
        self.git("config", "commit.gpgsign", "false")
        self.base = self.commit(self.old, "v2026.01.01", 3)
        self.age = runpy.run_path(os.path.join(HERE, "..", "check-release-age.py"))
        self.check = self.age["check"]
        local = {"URL": Path(o.bare).as_uri(), "releases": lambda _: o.releases}
        bindings = patch.dict(self.check.__globals__, local)
        bindings.start()
        self.addCleanup(bindings.stop)
        clock = patch("time.time", return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def git(self, *args):
        return sh(self.repo, "git", *args)

    @staticmethod
    def config(tag):
        return json.dumps({"extends": ["config:recommended"] + [
            f"github>backbar-dev/machine//renovate/{name}.json5#{tag}" for name in ("server", "server-ring")]})

    def commit(self, sha, tag, days=3, extra=""):
        (self.repo / ".gitmodules").write_text(
            '[submodule "scaffold"]\npath = scaffold\nurl = https://github.com/backbar-dev/machine.git\n'
            f'branch = ring-{days}\n' + extra)
        (self.repo / "renovate.json5").write_text(self.config(tag))
        self.git("add", ".gitmodules", "renovate.json5")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{sha},scaffold")
        self.git("commit", "--allow-empty", "-qm", "update")
        return self.git("rev-parse", "HEAD")

    def test_suggestion_follows_publication_time_and_history_then_ci_rechecks_the_pin(self):
        for days, tag, target in [(3, "v2026.01.05.2", self.three), (7, "v2026.01.06", self.seven)]:
            base = self.commit(self.old, "v2026.01.01", days)
            proposal = self.config(tag)
            self.clock.return_value = NOW - 1
            with self.assertRaises(ValueError):
                self.check(self.repo, base, None, proposal)
            self.clock.return_value = NOW
            result = self.check(self.repo, base, None, proposal)
            self.assertEqual(result, {"tag": tag, "commit": target})
            candidate = self.commit(target, tag, days)
            self.clock.return_value = NOW + 8 * DAY
            with self.assertRaises(ValueError):
                self.check(self.repo, base, None, proposal)
            self.assertEqual(self.check(self.repo, base, candidate, None), result)
            self.assertEqual(self.git("rev-parse", "HEAD"), candidate)
            self.assertFalse((self.repo / "scaffold").exists())
        self.assertEqual(self.o.calls(), [])

    def test_recheck_needs_the_exact_gitlink_and_protected_base(self):
        for sha, days, tag in [(self.seven, 3, "v2026.01.05.2"), (self.young, 3, "v2026.01.07"),
                               (self.three, 7, "v2026.01.05.2")]:
            candidate = self.commit(sha, tag, days)
            with self.assertRaises(ValueError):
                self.check(self.repo, self.base, candidate, None)
        base = self.commit(self.three, "v2026.01.05.2")
        older = self.commit(self.seven, "v2026.01.06")
        with self.assertRaises(subprocess.CalledProcessError):
            self.check(self.repo, base, older, None)

    def test_no_mutable_release_or_unverified_tag(self):
        candidate = self.commit(self.three, "v2026.01.05.2")
        for change in ({"immutable": False}, {"immutable": "true"}, {"prerelease": True}, {"draft": True},
                       {"target_commitish": "main"}, {"target_commitish": self.old},
                       {"published_at": None}, {"published_at": "2026-13-01T00:00:00Z"}):
            with self.subTest(change=change), patch.dict(self.o.releases[2], change), self.assertRaises(ValueError):
                self.check(self.repo, self.base, candidate, None)
        self.o.releases.append(dict(self.o.releases[2]))
        with self.assertRaises(ValueError):
            self.check(self.repo, self.base, candidate, None)

    def test_reject_policy_or_unrelated_changes_before_fetch(self):
        for extra in ('url = https://example.org/elsewhere\n', 'branch = ring-3\n',
                      '[submodule "other"]\npath = ./scaffold\n'):
            base = self.commit(self.old, "v2026.01.01", extra=extra)
            with self.assertRaises(ValueError):
                self.check(self.repo, base, None, self.config("v2026.01.05.2"))
        valid = self.config("v2026.01.05.2")
        for text in (valid.replace("v2026.01.05.2", "v2026.01.06", 1),
                     valid.replace("config:recommended", "config:best-practices"),
                     valid.replace("server-ring.", "else.")):
            with self.assertRaises(ValueError):
                self.check(self.repo, self.base, None, text)

    def test_enforce_one_config_and_one_occurrence_of_each_pin(self):
        cfg = json.loads(self.config("v2026.01.01"))
        cfg["packageRules"] = [{"matchDepNames": [cfg["extends"][1]]}]
        text = json.dumps(cfg)
        with self.assertRaisesRegex(ValueError, "ambiguous preset"):
            self.age["proposal"](text, text.replace("v2026.01.01", "v2026.01.05.2"))
        for name in ("renovate.jsonc", ".renovaterc.json5", ".github/renovate.json"):
            other = self.repo / name
            other.parent.mkdir(exist_ok=True)
            other.write_text("{}")
            self.git("add", name)
            candidate = self.commit(self.three, "v2026.01.05.2")
            with self.assertRaisesRegex(ValueError, "tree"):
                self.check(self.repo, self.base, candidate, None)
            other.unlink()
            self.git("add", "-u", name)

    def test_recheck_does_not_use_an_earlier_selection_or_a_local_tag(self):
        text = self.config("v2026.01.05.2")
        self.check(self.repo, self.base, None, text)
        candidate = self.commit(self.three, "v2026.01.05.2")
        self.git("tag", "v2026.01.05.2", self.base)
        sh(self.o.dir, "git", "--git-dir", self.o.bare, "tag", "-f", "v2026.01.05.2", self.old)
        with self.assertRaisesRegex(ValueError, "tag or first parent"):
            self.check(self.repo, self.base, candidate, None)

    def test_refuse_two_tags_for_the_same_immutable_target(self):
        self.o.release("v2026.01.05.3", self.three, 6, immutable=True)
        with self.assertRaisesRegex(ValueError, "target"):
            self.check(self.repo, self.base, None, self.config("v2026.01.05.2"))

    def test_release_pages_are_complete_or_fail(self):
        fetch = self.age["releases"]
        first = [{"id": i} for i in range(100)]
        with patch("subprocess.check_output", return_value=json.dumps([first, self.o.releases])) as get:
            self.assertEqual(fetch(self.repo), first + self.o.releases)
            args = get.call_args.args[0]
            self.assertIn("--paginate", args)
            self.assertIn("--slurp", args)
            self.assertIn("repos/backbar-dev/machine/releases?per_page=100", args)
        for bad in ([], [{}], [[{}], self.o.releases], [first, []]):
            with patch("subprocess.check_output", return_value=json.dumps(bad)), self.assertRaises(ValueError):
                fetch(self.repo)


class AdvanceRings(unittest.TestCase):
    def setUp(self):
        self.o = Origin()
        self.addCleanup(shutil.rmtree, self.o.dir)

    def test_each_ring_takes_the_newest_released_commit_old_enough(self):
        o = self.o
        o.commit(10, "v2026.01.01")
        c8 = o.commit(8, "v2026.01.03", annotated=True)
        o.commit(7.5)                       # old enough, but untagged
        c4 = o.commit(4, "v2026.01.07")
        o.commit(2, "v2026.01.09")          # too new for either ring
        o.commit(0.1, "v2026.01.11")
        o.publish()
        p = o.run("--push")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(o.ring("ring-7"), c8)
        self.assertEqual(o.ring("ring-3"), c4)
        self.assertIn("ring-3: create at", p.stdout)

    def test_the_age_is_inclusive_of_the_cutoff(self):
        o = self.o
        exact = o.commit(3, "v2026.01.01")
        o.publish()
        o.run("--push", "ring-3=3")
        self.assertEqual(o.ring("ring-3"), exact)

    def test_without_push_nothing_moves(self):
        o = self.o
        o.commit(9, "v2026.01.01")
        o.publish()
        p = o.run()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ring-7: create at", p.stdout)
        self.assertIsNone(o.ring("ring-7"))
        self.assertEqual(o.calls(), [])

    def test_nothing_old_enough_leaves_the_ring_absent(self):
        o = self.o
        o.commit(1, "v2026.01.01")
        o.publish()
        p = o.run("--push")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("nothing to do", p.stdout)
        self.assertIsNone(o.ring("ring-3"))

    def test_a_ring_fast_forwards_on_a_later_day(self):
        o = self.o
        c10 = o.commit(10, "v2026.01.01")
        c5 = o.commit(5, "v2026.01.05")
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), c10)
        p = o.run("--push", "ring-7=7", now=NOW + 3 * DAY)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("fast-forward", p.stdout)
        self.assertEqual(o.ring("ring-7"), c5)
        p = o.run("--push", "ring-7=7", now=NOW + 3 * DAY)
        self.assertIn("already at", p.stdout)
        self.assertEqual(o.calls(), [
            ["api", "-X", "POST", "repos/example/machine/git/refs",
             "-f", "ref=refs/heads/ring-7", "-f", f"sha={c10}"],
            ["api", "-X", "PATCH", "repos/example/machine/git/refs/heads/ring-7",
             "-f", f"sha={c5}", "-F", "force=false"],
        ])

    def test_a_ring_never_moves_backwards(self):
        o = self.o
        c10 = o.commit(10, "v2026.01.01")
        c2 = o.commit(2, "v2026.01.09")
        o.publish()
        o.set_ring("ring-7", c2)            # newer than the rule would pick
        p = o.run("--push", "ring-7=7")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("never moves back", p.stdout)
        self.assertEqual(o.ring("ring-7"), c2)
        self.assertNotEqual(o.ring("ring-7"), c10)

    def test_a_ring_off_main_is_refused(self):
        o = self.o
        o.commit(10, "v2026.01.01")
        o.publish()
        sh(o.work, "git", "checkout", "-q", "-b", "side")
        side = o.commit(9, "v2026.01.02")
        o.set_ring("ring-7", side)
        p = o.run("--push")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(o.calls(), [])
        self.assertIn("not on main", p.stdout)
        self.assertEqual(o.ring("ring-7"), side)

    def test_only_mains_first_parent_line_counts(self):
        o = self.o
        base = o.commit(20, "v2026.01.01")
        o.publish()
        sh(o.work, "git", "checkout", "-q", "-b", "feature")
        feat = o.commit(15, "v2026.01.02")   # tagged, old, but reached main only by a merge
        sh(o.work, "git", "checkout", "-q", "main")
        when = f"{NOW - 1 * DAY} +0000"
        env = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        sh(o.work, "git", "merge", "-q", "--no-ff", "-m", "merge", "feature", env=env)
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), base)
        self.assertNotEqual(o.ring("ring-7"), feat)

    def test_a_forged_old_commit_date_does_not_count(self):
        o = self.o
        honest = o.commit(10, "v2026.01.01")
        o.commit(30, "v2026.01.10", published_days_ago=1)  # committer date set back; released yesterday
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), honest)

    def test_a_recent_commit_date_released_long_ago_counts(self):
        o = self.o
        c = o.commit(0, "v2026.01.01", published_days_ago=8)
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), c)

    def test_drafts_prereleases_and_moved_tags_are_ignored(self):
        o = self.o
        good = o.commit(20, "v2026.01.01")
        a = o.commit(15)
        o.release("v2026.01.02", a, 15, draft=True)
        b = o.commit(14)
        o.release("v2026.01.03", b, 14, prerelease=True)
        c = o.commit(13, "v2026.01.04")
        o.releases[-1]["target_commitish"] = b      # the tag no longer names the released commit
        o.publish()
        o.run("--push", "ring-7=7")
        self.assertEqual(o.ring("ring-7"), good)
        self.assertNotIn(o.ring("ring-7"), (a, b, c))

    def test_a_refusal_stops_before_the_other_ring(self):
        o = self.o
        base = o.commit(12, "v2026.01.01")
        o.commit(9, "v2026.01.04")
        o.publish()
        p = o.run("--push", reply="refuse")
        self.assertEqual(p.returncode, 1)
        self.assertIn("HTTP 403", p.stderr)
        self.assertIsNone(o.ring("ring-3"))
        self.assertEqual([call[2] for call in o.calls()], ["POST"])
        o.set_ring("ring-3", base)
        p = o.run("--push", reply="refuse")
        self.assertEqual(p.returncode, 1)
        self.assertEqual([call[2] for call in o.calls()], ["POST", "PATCH"])
        self.assertEqual(o.ring("ring-3"), base)
        self.assertIsNone(o.ring("ring-7"))

    def test_an_unconfirmed_write_stops_even_after_a_success_status(self):
        o = self.o
        sha = o.commit(10, "v2026.01.01")
        o.publish()
        reply = json.dumps({"ref": "refs/heads/ring-3", "object": {"type": "commit", "sha": sha}})
        for bad in ("not JSON", "null", "{}", reply.replace("ring-3", "main"),
                    reply.replace("commit", "tag"), reply.replace(sha, "a" * 40)):
            with self.subTest(reply=bad):
                count = len(o.calls())
                p = o.run("--push", reply=bad)
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertIn("unexpected reference", p.stderr)
                self.assertEqual(len(o.calls()), count + 1)
                self.assertIsNone(o.ring("ring-7"))
                sh(o.bare, "git", "update-ref", "-d", "refs/heads/ring-3")

    def test_only_the_two_standard_rings_can_be_written(self):
        o = self.o
        o.commit(10, "v2026.01.01")
        o.publish()
        for args in (("ring-3=0",), ("ring-4=4",), ("ring-7=7", "ring-7=7"), ("--no-fetch",)):
            with self.subTest(args=args):
                self.assertEqual(o.run("--push", *args).returncode, 2)
        self.assertEqual(o.run("--push", repository="").returncode, 2)
        self.assertEqual(o.calls(), [])

    def test_a_bad_ring_spec_is_refused(self):
        p = self.o.run("ring7")
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
