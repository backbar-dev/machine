#!/usr/bin/env python3
"""Exercise release bridge functions with disconnected local Git fixtures only."""
import os
import re
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "ansible/roles/deploy-user/files/vps-release").read_text()
FUNCTIONS = SOURCE[SOURCE.index("normalise_scaffold_url() {"):SOURCE.index("# A symlink in the export")]
# The old authority's URL, as vps-release selects it.
OLD_URL = re.search(r"SCAFFOLD_URL=(\S+)\n\s+SCAFFOLD_REMOTE=machine-old\b", SOURCE).group(1)
BEHIND = SOURCE[SOURCE.index("do_scaffold_behind() {"):SOURCE.index("\n}", SOURCE.index("do_scaffold_behind() {")) + 2]


class Bridge(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                        GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
        self.repos = {}
        for name in ("old", "new"):
            repo = self.dir / name
            self.git("init", "-q", "-b", "main", str(repo))
            self.git("-C", str(repo), "config", "user.name", "Fixture")
            self.git("-C", str(repo), "config", "user.email", "fixture@example.invalid")
            (repo / "name").write_text(name)
            # Each fixture carries the scaffold gate level, so the floor holds.
            level = repo / "ansible/roles/deploy-user/files/scaffold-gate-level"
            level.parent.mkdir(parents=True)
            level.write_text("1\n")
            first = self.commit(repo, "first")
            (repo / "next").write_text(name)
            tip = self.commit(repo, "next")
            self.git("-C", str(repo), "checkout", "-q", "-b", "feature", first)
            (repo / "feature").write_text(name)
            feature = self.commit(repo, "feature")
            self.git("-C", str(repo), "checkout", "-q", "main")
            self.repos[name] = (repo, first, tip, feature)
        self.mirror = self.dir / "mirror.git"
        self.git("init", "-q", "--bare", str(self.mirror))
        self.env.update(OLD_REPO=str(self.repos["old"][0]), NEW_REPO=str(self.repos["new"][0]),
                        SCAFFOLD_MIRROR=str(self.mirror), DRILL_MARKER=str(self.dir / "drill"),
                        SCAFFOLD_URL="", SCAFFOLD_REMOTE="", SCAFFOLD_MAIN="")

    def git(self, *args):
        return subprocess.check_output(["git", *args], env=self.env, text=True).strip()

    def commit(self, repo, message):
        self.git("-C", str(repo), "add", ".")
        self.git("-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-qm", message)
        return self.git("-C", str(repo), "rev-parse", "HEAD")

    def run_shell(self, script, **extra):
        # Production functions run unchanged. Only Git transport is mapped to
        # the two local fixtures; any other network URL fails without a fetch.
        shim = r'''
set -eu
rgit() {
  local arg args=()
  for arg; do
    case "$arg" in
      https://github.com/uppertoe/vps-base-template) args+=("$OLD_REPO") ;;
      https://github.com/backbar-dev/machine) args+=("$NEW_REPO") ;;
      https://*|http://*|ssh://*|git@*) return 98 ;;
      *) args+=("$arg") ;;
    esac
  done
  command git "${args[@]}"
}
# net_git starts git as a program of its own, past the mapping above. Its limits
# and retries have a test of their own, test_vps_release_network.sh.
net_git() { local dir="$3"; shift 3; rgit --git-dir="$dir" "$@" || return 69; }
init_mirror() { test -d "$1"; }
'''
        return subprocess.run(["bash", "-c", shim + FUNCTIONS + BEHIND + "\n" + script],
                              env=dict(self.env, **extra), text=True, capture_output=True)

    def test_both_repository_identities_and_url_forms(self):
        for repo, remote in (("uppertoe/vps-base-template", "machine-old"), ("backbar-dev/machine", "machine")):
            for url in (f"https://github.com/{repo}", f"https://github.com/{repo}.git", f"git@github.com:{repo}.git", f"ssh://git@github.com/{repo}"):
                with self.subTest(url=url):
                    r = self.run_shell('select_scaffold_repository "$URL"; echo "$SCAFFOLD_MAIN"', URL=url)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(r.stdout.strip(), f"refs/remotes/{remote}/main")
        for url in ("https://github.com/example/machine", "https://github.com/backbar-dev/machine-fork", "file:///tmp/machine"):
            r = self.run_shell('select_scaffold_repository https://github.com/backbar-dev/machine; ! select_scaffold_repository "$URL"; test -z "$SCAFFOLD_MAIN"', URL=url)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_selected_main_and_legacy_cached_ref(self):
        old = self.repos["old"]
        new = self.repos["new"]
        self.git("--git-dir=" + str(self.mirror), "fetch", "-q", str(old[0]), "+refs/heads/main:refs/remotes/machine/main")
        r = self.run_shell('select_scaffold_repository https://github.com/backbar-dev/machine; scaffold_commit_ok "$TIP"; ! scaffold_commit_ok "$OTHER"; ! scaffold_commit_ok "$FEATURE"', TIP=new[2], OTHER=old[2], FEATURE=new[3])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.git("--git-dir=" + str(self.mirror), "rev-parse", "refs/remotes/machine/main"), new[2])
        r = self.run_shell('OLD_AUTHORITY_CEILING=$TIP; select_scaffold_repository "$OLD_URL"; scaffold_commit_ok "$TIP"; ! scaffold_commit_ok "$OTHER"', TIP=old[1], OTHER=new[2], OLD_URL=OLD_URL)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_old_authority_is_capped_at_its_ceiling(self):
        old = self.repos["old"]
        r = self.run_shell('OLD_AUTHORITY_CEILING=$FIRST; select_scaffold_repository "$OLD_URL"; '
                           'scaffold_commit_ok "$FIRST"; ! scaffold_commit_ok "$TIP"', FIRST=old[1], TIP=old[2], OLD_URL=OLD_URL)
        self.assertEqual(r.returncode, 0, r.stderr)
        new = self.repos["new"]
        r = self.run_shell('OLD_AUTHORITY_CEILING=$FIRST; select_scaffold_repository https://github.com/backbar-dev/machine; '
                           'scaffold_commit_ok "$TIP"', FIRST=old[1], TIP=new[2])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_failed_fetch_cannot_use_cached_authority(self):
        old = self.repos["old"]
        self.git("--git-dir=" + str(self.mirror), "fetch", "-q", str(old[0]), "+refs/heads/main:refs/remotes/machine/main")
        r = self.run_shell('select_scaffold_repository https://github.com/backbar-dev/machine; ! scaffold_commit_ok "$TIP"', NEW_REPO=str(self.dir / "missing"), TIP=old[2])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_drill_branches_belong_to_selected_repository(self):
        (self.dir / "drill").touch()
        old, new = self.repos["old"], self.repos["new"]
        self.git("-C", str(old[0]), "branch", "legacy-only", old[3])
        self.git("--git-dir=" + str(self.mirror), "fetch", "-q", str(old[0]), "+refs/heads/*:refs/remotes/machine/*")
        r = self.run_shell('select_scaffold_repository https://github.com/backbar-dev/machine; scaffold_commit_ok "$FEATURE"; ! scaffold_commit_ok "$OTHER"', FEATURE=new[3], OTHER=old[3])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_behind_uses_current_server_commit_repository(self):
        repo, first, _, _ = self.repos["new"]
        (repo / ".gitmodules").write_text('[submodule "scaffold"]\n path = scaffold\n url = https://github.com/backbar-dev/machine.git\n')
        server_commit = self.commit(repo, "server metadata fixture")
        r = self.run_shell('''
current_dir() { echo fixture; }
is_release() { return 0; }
release_field() { case "$2" in commit) echo "$SERVER_COMMIT";; scaffold) echo "$SCAFFOLD_COMMIT";; esac; }
SHA_RE='^[0-9a-f]{40}$'
do_scaffold_behind
''', MIRROR=str(repo / ".git"), SERVER_COMMIT=server_commit, SCAFFOLD_COMMIT=first)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "2")


class GatewayConfig(unittest.TestCase):
    def test_workflow_gateway_repository_selection(self):
        workflow = (ROOT / ".github/workflows/server-ci.yml").read_text()
        start = workflow.index("      - name: Read this server's choices")
        block = workflow[start:].split("python3 - <<'PY' >> \"$GITHUB_OUTPUT\"\n", 1)[1].split("\n          PY", 1)[0]
        code = textwrap.dedent(block)
        for setting, expected in (("", "uppertoe/vps-scaffold-auth"),
                                  ("gateway_repo: uppertoe/vps-scaffold-auth\n", "uppertoe/vps-scaffold-auth"),
                                  ('gateway_repo: "backbar-dev/interlock"\n', "backbar-dev/interlock"),
                                  ("gateway_repo: example/interlock\n", None)):
            with self.subTest(setting=setting), tempfile.TemporaryDirectory() as temp:
                (Path(temp) / ".scaffold-server.yml").write_text(setting)
                result = subprocess.run([os.sys.executable, "-I", "-B", "-c", code], cwd=temp,
                                        capture_output=True, text=True)
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"gateway_repo={expected}\n", result.stdout)
        self.assertIn("repository: ${{ needs.static-checks.outputs.gateway_repo }}", workflow)
        self.assertIn("GATEWAY_REF: ${{ needs.static-checks.outputs.gateway_ref }}", workflow)

    def test_gateway_suite_must_be_on_main_before_setup(self):
        workflow = (ROOT / ".github/workflows/server-ci.yml").read_text()
        checkout, rest = workflow.split("      - name: Select the gateway suite from main history\n")
        checkout = checkout.rsplit("      - name: Check out the gateway's suite\n", 1)[1]
        self.assertIn("ref: refs/heads/main\n", checkout)
        self.assertIn("fetch-depth: 0\n", checkout)
        self.assertIn("working-directory: .gateway\n", rest.split("      - name:", 1)[0])
        self.assertIn("      - name: Set up Go\n", rest)
        select = textwrap.dedent(rest.split("        run: |\n", 1)[1].split("      - name:", 1)[0])
        with tempfile.TemporaryDirectory() as temp:
            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                                "-c", "commit.gpgsign=false", *args], cwd=temp, text=True).strip()

            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "base")
            base = git("rev-parse", "HEAD")
            git("checkout", "-q", "-b", "unmerged")
            git("commit", "-q", "--allow-empty", "-m", "other")
            other = git("rev-parse", "HEAD")
            git("checkout", "-q", "main")
            git("commit", "-q", "--allow-empty", "-m", "tip")
            tip = git("rev-parse", "HEAD")
            for value in (other, "", "main", base[:12], tip, base):
                with self.subTest(value=value):
                    git("checkout", "-q", "main")
                    result = subprocess.run(["bash", "-c", select], cwd=temp, capture_output=True, text=True,
                                            env=dict(os.environ, GATEWAY_REF=value))
                    accepted = value in (tip, base)
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)
                    self.assertEqual(git("rev-parse", "HEAD"), value if accepted else tip)


if __name__ == "__main__":
    unittest.main()
