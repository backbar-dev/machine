#!/usr/bin/env python3
"""Tests for scripts/server/server-push.

Each test builds a small server repo (the template shape under
docker/tests/fixtures/server-shapes/, this scaffold's docker/ folder as a
real submodule commit, a bare repository as origin) and runs the script on it
with a throwaway ~/.ssh folder. The checks need docker compose, so those
tests are skipped where it is missing.

Run: python3 scripts/tests/test_server_push.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SCRIPT = REPO / "scripts" / "server" / "server-push"
SHAPE = REPO / "docker" / "tests" / "fixtures" / "server-shapes" / "template"
DIGEST = "@sha256:" + "a" * 64
HAVE_COMPOSE = shutil.which("docker") and subprocess.run(
    ["docker", "compose", "version"], capture_output=True).returncode == 0
EXIT = {"not_ready": 10, "not_checked": 11, "repo_state": 12, "message": 13, "no_signers": 14, "no_key": 15,
        "several_keys": 16, "behind": 17, "bad_signature": 18, "push_refused": 19, "unpushed": 21}


def sh(*args, cwd=None, env=None, check=True, stdin=None):
    p = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, input=stdin)
    if check and p.returncode != 0:
        raise AssertionError(f"{args} failed: {p.stderr}{p.stdout}")
    return p


def keygen(path, comment):
    sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path))
    return Path(str(path) + ".pub").read_text().strip()


class Fixture:
    """A server repo clone with origin, an ssh folder and a message file."""

    def __init__(self, test, signers=("a",), keys=("a",), scaffold_copy=(), scaffold_text=None, inventory_extra=""):
        self.tmp = Path(tempfile.mkdtemp(prefix="sp-test-"))
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.ssh = self.tmp / "ssh"
        self.ssh.mkdir()
        self.pubs = {}
        for name in set(signers) | set(keys):
            self.pubs[name] = keygen(self.tmp / f"k_{name}", f"{name}@example.org")
        for name in keys:
            shutil.copy(self.tmp / f"k_{name}", self.ssh / f"id_{name}")
            shutil.copy(self.tmp / f"k_{name}.pub", self.ssh / f"id_{name}.pub")
            os.chmod(self.ssh / f"id_{name}", 0o600)
        self.remote = self.tmp / "origin.git"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.remote))
        scaf = self.tmp / "scaf"
        scaf.mkdir()
        shutil.copytree(REPO / "docker", scaf / "docker", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        (scaf / "scripts" / "server").mkdir(parents=True)
        for n in ("check-generated-sync.sh", "check-image-pins.sh", "backbarlib.py", "render-links.py"):
            shutil.copy(REPO / "scripts" / "server" / n, scaf / "scripts" / "server" / n)
        for rel in scaffold_copy:
            (scaf / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, scaf / rel)
        for rel, text in (scaffold_text or {}).items():
            (scaf / rel).parent.mkdir(parents=True, exist_ok=True)
            (scaf / rel).write_text(text)
        self.git_in(scaf, "init", "-q", "-b", "main")
        self.git_in(scaf, "add", "-A")
        self.git_in(scaf, "commit", "-q", "-m", "scaffold")
        self.srv = self.tmp / "srv"
        shutil.copytree(SHAPE, self.srv)
        self.git_in(self.srv, "init", "-q", "-b", "main")
        self.git_in(self.srv, "remote", "add", "origin", str(self.remote))
        shutil.copytree(scaf, self.srv / "scaffold")
        (self.srv / ".gitignore").write_text(".env\napps/*/.env\n")
        (self.srv / ".env.example").write_text("DOMAIN=\n")
        app = self.srv / "apps" / "ntfy" / "docker-compose.yml"
        app.write_text(app.read_text().replace("registry.example/ntfy:1", "registry.example/ntfy:1" + DIGEST))
        (self.srv / "apps" / "ntfy" / ".env.example").write_text("NTFY_TOKEN=\n")
        (self.srv / "apps" / "ntfy" / "ntfy.caddy").write_text(
            '# scaffold-lint: public -- the test app\nntfy.{$DOMAIN} {\n\trespond "ok" 200\n}\n')
        lines = "".join(f'            - "{n}@example.org {self.pubs[n]}"\n' for n in signers)
        (self.srv / "ansible").mkdir()
        (self.srv / "ansible" / "inventory.yml").write_text(
            "all:\n  children:\n    servers:\n      hosts:\n        box:\n" + inventory_extra
            + "          deploy_allowed_signers:\n" + lines)
        self.render()
        # scaffold becomes a gitlink, as in a real server repo
        shutil.rmtree(self.srv / "scaffold" / ".git", ignore_errors=True)
        shutil.move(str(scaf / ".git"), str(self.srv / "scaffold" / ".git"))
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "a@example.org")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        self.git("push", "-q", "origin", "main")
        self.msg = self.tmp / "msg.txt"
        self.msg.write_text("Change something\n")

    def git_in(self, d, *a):
        sh("git", "-C", str(d), "-c", "user.name=T", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false",
           "-c", "maintenance.auto=false", "-c", "gc.auto=0", *a)

    def git(self, *a, **kw):
        return sh("git", "-C", str(self.srv), *a, **kw)

    def render(self):
        sh("bash", "scaffold/docker/render-caddy-routes.sh", cwd=self.srv)

    def write(self, rel, text):
        p = self.srv / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def env(self, **extra):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp / "home"), "SERVER_PUSH_SSH_DIR": str(self.ssh),
               "SERVER_ROOT": str(self.srv), "TMPDIR": str(self.tmp / "tmpdir")}
        (self.tmp / "tmpdir").mkdir(exist_ok=True)
        (self.tmp / "home").mkdir(exist_ok=True)
        env.update(extra)
        return env

    def sp(self, *args, **extra):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                              env=self.env(**extra), cwd=str(self.tmp))

    def leftovers(self):
        return list((self.tmp / "tmpdir").iterdir())


def tracked():
    """Every file of this checkout, less its tests."""
    files = sh("git", "-C", str(REPO), "ls-files", "-co", "--exclude-standard").stdout.splitlines()
    return [f for f in files if not re.search(r"(^|/)(tests|molecule|e2e)/", f) and (REPO / f).is_file()]


def make_stale(fx):
    snip = fx.srv / "apps" / "ntfy" / "ntfy.caddy"
    snip.write_text(snip.read_text().replace('respond "ok" 200', 'respond "changed" 200'))


def change(fx):
    fx.write("apps/ntfy/notes.txt", "a harmless change\n")


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class Check(unittest.TestCase):
    def test_passes_and_records_the_tree(self):
        fx = Fixture(self)
        change(fx)
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        marker = Path(fx.git("rev-parse", "--git-path", "server-push-checked").stdout.strip())
        marker = marker if marker.is_absolute() else fx.srv / marker
        self.assertEqual(json.loads(marker.read_text())["tree"], fx.git("write-tree").stdout.strip())
        self.assertEqual(fx.leftovers(), [])

    def test_a_change_goes_from_check_to_push_with_the_real_checks(self):
        """The whole of this scaffold and its own server files, as on a server,
        and no Docker daemon: DOCKER_HOST names a socket that does not exist."""
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI"
        settings = {"ansible_host": "192.0.2.10", "provision_data_class": "public",
                    "deploy_user_public_key": key + "A" * 43 + " deploy@example.org",
                    "deploy_admin_public_key": key + "B" * 43 + " admin@example.org",
                    "deploy_repo_url": "git@github.com:example/server.git",
                    "notify_deadman_accept_none": True, "notify_alerts_accept_none": True, "log_export_accept_none": True}
        fx = Fixture(self, scaffold_copy=tracked(),
                     inventory_extra="".join(f"          {k}: {json.dumps(v)}\n" for k, v in settings.items()))
        fx.write("Caddyfile", "# Routes come from the apps.\n")
        fx.write(".env.example", "DOMAIN=myserver.example.com\n")
        sh("bash", "scaffold/scripts/server/check-server-files.sh", "--fix", cwd=fx.srv, check=False)
        fx.render()
        fx.git("add", "-A")
        fx.git("commit", "-q", "-m", "server files")
        fx.git("push", "-q", "origin", "main")
        change(fx)
        nowhere = {"DOCKER_HOST": f"unix://{fx.tmp}/none.sock"}
        r = fx.sp("--json", "check", **nowhere)
        self.assertEqual(r.returncode, 0, r.stderr)
        body = json.loads(r.stdout)
        names = {c["name"]: c for c in body["checks"]}
        for name in ("server files", "docker compose resolves the stack", "stack gate: outbound access", "stack gate: volume owners"):
            self.assertTrue(names[name]["ok"] and not names[name].get("skipped"), name)
        r = fx.sp("--json", "sign", str(fx.msg), **nowhere)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-parse", "main").stdout.strip(), json.loads(r.stdout)["commit"])
        # check stages the scaffold commit that is checked out. Another one that
        # is staged afterwards was not checked, so it is not signed.
        fx.write("apps/ntfy/notes.txt", "a second change\n")
        self.assertEqual(fx.sp("check", **nowhere).returncode, 0)
        fx.git("update-index", "--cacheinfo", f"160000,{'1' * 40},scaffold")
        self.assertEqual(fx.sp("sign", str(fx.msg), **nowhere).returncode, EXIT["not_checked"])

    def test_an_old_compose_is_refused_with_both_versions(self):
        fx = Fixture(self)
        change(fx)
        bindir = fx.tmp / "bin"
        bindir.mkdir()
        for name in ("docker", "docker-compose"):
            (bindir / name).write_text("#!/bin/sh\necho 2.40.3\n")
            (bindir / name).chmod(0o755)
        r = fx.sp("check", PATH=f"{bindir}:{os.environ['PATH']}")
        self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
        self.assertIn("Docker Compose 2.40.3 is installed on this computer, and version 5.0.0 or later is needed", r.stderr)

    def test_a_computer_with_only_docker_compose(self):
        tool = shutil.which("docker-compose")
        if not tool:
            p = subprocess.run(["docker", "info", "-f", "{{range .ClientInfo.Plugins}}{{if eq .Name \"compose\"}}{{.Path}}{{end}}{{end}}"],
                               capture_output=True, text=True, check=False)
            tool = p.stdout.strip()
        fx = Fixture(self)
        change(fx)
        bindir = fx.tmp / "bin"
        bindir.mkdir()
        (bindir / "docker-compose").symlink_to(tool)
        # Every program that is on this computer's PATH, but for docker.
        for d in os.environ["PATH"].split(":"):
            for f in (Path(d).iterdir() if d and Path(d).is_dir() else ()):
                if f.name not in ("docker", "docker-compose") and not (bindir / f.name).is_symlink():
                    (bindir / f.name).symlink_to(f)
        r = fx.sp("--json", "check", PATH=str(bindir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(next(c for c in json.loads(r.stdout)["checks"] if c["name"] == "stack gate: Compose settings")["ok"])

    def test_a_scaffold_that_does_not_descend_names_the_site_play(self):
        fx = Fixture(self)
        scaf = fx.srv / "scaffold"
        told = "bash scripts/site-play.sh scaffold/ansible/site-quick.yml"
        fx.git_in(scaf, "commit", "-q", "--allow-empty", "-m", "a later version")
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(told, r.stderr)
        fx.git_in(scaf, "checkout", "-q", "--orphan", "moved")
        fx.git_in(scaf, "commit", "-q", "-m", "another history")
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(told, r.stderr)

    def test_json_goes_to_stdout_and_text_to_stderr(self):
        fx = Fixture(self)
        change(fx)
        r = fx.sp("--json", "check")
        body = json.loads(r.stdout)
        self.assertTrue(body["ok"])
        self.assertEqual(body["exit"], 0)
        self.assertIn("docker compose resolves the stack", [c["name"] for c in body["checks"]])
        self.assertIn("ok", r.stderr)

    def test_nothing_to_push(self):
        fx = Fixture(self)
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["repo_state"])
        self.assertIn("nothing to push", r.stderr)

    def test_stack_gate_failure(self):
        fx = Fixture(self)
        app = fx.srv / "apps" / "ntfy" / "docker-compose.yml"
        app.write_text(app.read_text().replace("      - path: ./.env\n", "      - path: ../../.env\n"))
        r = fx.sp("--json", "check")
        self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
        self.assertIn("lies outside apps/ntfy", r.stderr)
        self.assertFalse(json.loads(r.stdout)["ok"])
        self.assertEqual(fx.leftovers(), [])

    def test_a_renamed_app_needs_a_subnet_of_its_own(self):
        fx = Fixture(self)
        app = fx.srv / "apps" / "ntfy" / "docker-compose.yml"
        app.write_text("# scaffold-proxy-subnet: 10.232.1.0/24\n" + app.read_text())
        fx.render()
        self.assertEqual(fx.sp("check").returncode, 0)  # a subnet that no app had
        fx.git("commit", "-q", "-m", "a fixed subnet")
        fx.git("mv", "apps/ntfy/ntfy.caddy", "apps/ntfy/alerts.caddy")
        fx.git("mv", "apps/ntfy", "apps/alerts")
        for f in ("docker-compose.yml", "apps/alerts/docker-compose.yml", "apps/alerts/alerts.caddy"):
            p = fx.srv / f
            p.write_text(p.read_text().replace("ntfy", "alerts"))
        fx.render()
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
        self.assertIn("The app alerts has the subnet 10.232.1.0/24, which ntfy has on main", r.stderr)
        self.assertIn('to "# scaffold-proxy-subnet: 10.232.2.0/24"', r.stderr)
        # What the text says to do passes.
        p = fx.srv / "apps" / "alerts" / "docker-compose.yml"
        p.write_text(p.read_text().replace("10.232.1.0/24", "10.232.2.0/24"))
        fx.render()
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_an_egress_subnet_that_another_app_has_on_main(self):
        fx = Fixture(self)
        rows = fx.srv / ".generated" / "caddy" / "egress-subnets.tsv"
        rows.write_text("# header\nold\t10.231.0.0/28\n")
        fx.git("add", "-A")
        fx.git("commit", "-q", "-m", "an egress subnet")
        rows.write_text("# header\nnew\t10.231.0.0/28\n")
        self.assertIn("The app new has the subnet 10.231.0.0/28, which old has on main", fx.sp("check").stderr)

    def test_stale_generated_bundle(self):
        fx = Fixture(self)
        make_stale(fx)
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
        self.assertIn("out of sync", r.stderr)
        self.assertIn("render-caddy-routes.sh", r.stderr)

    def test_a_failed_check_leaves_no_record(self):
        fx = Fixture(self)
        change(fx)
        self.assertEqual(fx.sp("check").returncode, 0)
        make_stale(fx)
        self.assertEqual(fx.sp("check").returncode, EXIT["not_ready"])
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["not_checked"])

    def test_empty_config_fails(self):
        fx = Fixture(self)
        change(fx)
        bindir = fx.tmp / "bin"
        bindir.mkdir()
        fake = bindir / "docker"
        fake.write_text("#!/bin/sh\nif [ \"$2\" = version ]; then echo 5.0.0; exit; fi\nif [ \"$1\" = compose ]; then echo '{\"services\":{}}'; fi\n")
        fake.chmod(0o755)
        r = fx.sp("check", PATH=f"{bindir}:{os.environ['PATH']}")
        self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
        self.assertIn("no services", r.stderr)

    def test_real_env_files_are_left_alone(self):
        fx = Fixture(self)
        change(fx)
        real = fx.srv / "apps" / "ntfy" / ".env"
        real.write_text("NTFY_TOKEN=do-not-touch\n")
        root_env = fx.srv / ".env"
        root_env.write_text("DOMAIN=real.example\n")
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(real.read_text(), "NTFY_TOKEN=do-not-touch\n")
        self.assertEqual(root_env.read_text(), "DOMAIN=real.example\n")
        self.assertNotIn("do-not-touch", r.stderr)
        self.assertEqual(fx.git("ls-files", ".env", "apps/ntfy/.env").stdout, "")

    def test_shell_environment_does_not_reach_compose(self):
        fx = Fixture(self)
        change(fx)
        r = fx.sp("check", COMPOSE_FILE="/nonexistent.yml", DOMAIN="evil.example")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_same_result_through_the_shim(self):
        fx = Fixture(self)
        change(fx)
        shutil.copy(REPO / "server-files" / "scripts" / "server-push", fx.srv / "scripts-server-push")
        (fx.srv / "scripts").mkdir(exist_ok=True)
        os.replace(fx.srv / "scripts-server-push", fx.srv / "scripts" / "server-push")
        # in place from the scaffold, and through the shim, with no SERVER_ROOT
        shutil.copy(SCRIPT, fx.srv / "scaffold" / "scripts" / "server" / "server-push")
        env = fx.env()
        del env["SERVER_ROOT"]
        for cmd in ([sys.executable, str(fx.srv / "scripts" / "server-push"), "check"],
                    [sys.executable, str(fx.srv / "scaffold" / "scripts" / "server" / "server-push"), "check"]):
            p = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(fx.tmp))
            self.assertEqual(p.returncode, 0, p.stderr)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class Hostile(unittest.TestCase):
    def test_odd_file_names_are_staged_and_checked(self):
        fx = Fixture(self)
        for name in ("with space.txt", "-leading-dash.txt", "quote'single.txt", "unié.txt", "$(touch pwned).txt"):
            fx.write("apps/ntfy/" + name, "x\n")
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((fx.srv / "pwned").exists())
        self.assertFalse((fx.tmp / "pwned").exists())

    def test_a_newline_in_a_name_is_refused(self):
        fx = Fixture(self)
        fx.write("apps/ntfy/bad\nname.txt", "x\n")
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["repo_state"])
        self.assertIn("control character", r.stderr)

    def test_a_link_out_of_the_repo_is_refused(self):
        fx = Fixture(self)
        os.symlink("/etc/passwd", fx.srv / "apps" / "ntfy" / "link")
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["repo_state"])
        self.assertIn("leaves the repository", r.stderr)
        fx.git("reset", "-q")
        os.unlink(fx.srv / "apps" / "ntfy" / "link")
        os.symlink("../../../outside", fx.srv / "apps" / "ntfy" / "link2")
        self.assertEqual(fx.sp("check").returncode, EXIT["repo_state"])

    def test_a_link_inside_the_repo_is_allowed(self):
        fx = Fixture(self)
        os.symlink("../../.env.example", fx.srv / "apps" / "ntfy" / "example-link")
        self.assertEqual(fx.sp("check").returncode, 0)

    def test_a_marker_that_is_a_link_is_not_trusted(self):
        fx = Fixture(self)
        change(fx)
        self.assertEqual(fx.sp("check").returncode, 0)
        marker = fx.srv / ".git" / "server-push-checked"
        real = fx.tmp / "elsewhere.json"
        shutil.copy(marker, real)
        marker.unlink()
        os.symlink(real, marker)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["not_checked"])

    def test_a_link_where_the_marker_goes_is_replaced_not_followed(self):
        fx = Fixture(self)
        change(fx)
        victim = fx.tmp / "victim.txt"
        victim.write_text("keep\n")
        os.symlink(victim, fx.srv / ".git" / "server-push-checked")
        self.assertEqual(fx.sp("check").returncode, 0)
        self.assertEqual(victim.read_text(), "keep\n")

    def test_repository_config_cannot_run_programs(self):
        fx = Fixture(self)
        change(fx)
        hooks = fx.tmp / "hooks"
        hooks.mkdir()
        flag = fx.tmp / "ran"
        for h in ("pre-commit", "commit-msg", "post-commit", "pre-push"):
            (hooks / h).write_text(f"#!/bin/sh\ntouch {flag}\n")
            (hooks / h).chmod(0o755)
        evil = fx.tmp / "evil-keygen"
        evil.write_text(f"#!/bin/sh\ntouch {flag}\nexit 1\n")
        evil.chmod(0o755)
        fx.git("config", "core.hooksPath", str(hooks))
        fx.git("config", "gpg.ssh.program", str(evil))
        fx.git("config", "core.sshCommand", str(evil))
        self.assertEqual(fx.sp("check").returncode, 0)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(flag.exists())

    def test_caller_git_variables_are_ignored(self):
        fx = Fixture(self)
        change(fx)
        other = fx.tmp / "other"
        other.mkdir()
        sh("git", "init", "-q", str(other))
        r = fx.sp("check", GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other), GIT_INDEX_FILE=str(fx.tmp / "idx"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((fx.tmp / "idx").exists())

    def test_not_a_repository_top(self):
        fx = Fixture(self)
        r = fx.sp("check", SERVER_ROOT=str(fx.srv / "apps"))
        self.assertEqual(r.returncode, EXIT["repo_state"])

    def test_wrong_branch(self):
        fx = Fixture(self)
        change(fx)
        fx.git("checkout", "-q", "-b", "side")
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["repo_state"])
        self.assertIn("not main", r.stderr)

    def test_scaffold_with_local_changes_is_refused(self):
        fx = Fixture(self)
        change(fx)
        (fx.srv / "scaffold" / "docker" / "render-caddy-routes.sh").write_text("# edited\n")
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["repo_state"])
        self.assertIn("scaffold has changes", r.stderr)

    def test_usage(self):
        fx = Fixture(self)
        self.assertEqual(fx.sp().returncode, 2)
        self.assertEqual(fx.sp("--json", "nonsense").returncode, 2)
        self.assertEqual(fx.sp("check", "extra").returncode, 2)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class Sign(unittest.TestCase):
    def ready(self, fx):
        change(fx)
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_happy_path_signs_with_the_declared_key_and_pushes(self):
        fx = Fixture(self, signers=("a", "other"), keys=("a", "unrelated"))
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        body = json.loads(r.stdout)
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["commit"]), 40)
        self.assertEqual(body["deployment"]["state"], "unobserved")
        self.assertIsNone(body["deployment"]["automatic_timers"])
        self.assertIsNone(body["deployment"]["push_trigger"])
        self.assertIn("Deployment has not been observed", r.stderr)
        head = sh("git", "-C", str(fx.remote), "rev-parse", "main").stdout.strip()
        self.assertEqual(head, body["commit"])
        allowed = fx.tmp / "allowed"
        allowed.write_text(f"a@example.org {fx.pubs['a']}\n")
        v = sh("git", "-C", str(fx.remote), "-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={allowed}",
               "verify-commit", head)
        self.assertIn("Good", v.stderr + v.stdout)
        self.assertEqual(sh("git", "-C", str(fx.remote), "log", "-1", "--format=%s", head).stdout.strip(), "Change something")
        self.assertEqual(fx.leftovers(), [])
        # the record is spent
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, EXIT["not_checked"])

    def test_delivery_uses_parent_settings_not_the_change_being_pushed(self):
        fx = Fixture(self, inventory_extra="          deploy_auto_update: false\n          deploy_push_trigger: false\n")
        parent = fx.git("rev-parse", "HEAD").stdout.strip()
        inventory = fx.srv / "ansible" / "inventory.yml"
        inventory.write_text(inventory.read_text().replace("deploy_auto_update: false", "deploy_auto_update: true"))
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        receipt = json.loads(r.stdout)["deployment"]
        self.assertEqual(receipt["inventory_revision"], parent)
        self.assertIs(receipt["automatic_timers"], False)
        self.assertIn("disables automatic deployment timers", r.stderr)

    def test_disabled_push_trigger_reports_timer_without_claiming_delivery(self):
        fx = Fixture(self, inventory_extra='          deploy_auto_update: true\n          deploy_push_trigger: false\n          deploy_auto_update_schedule: "*-*-* *:20:00"\n')
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        receipt = json.loads(r.stdout)["deployment"]
        self.assertEqual(receipt["state"], "unobserved")
        self.assertEqual(receipt["schedule"], "*-*-* *:20:00")
        self.assertIn("Delivery depends on the installed timers", r.stderr)
        self.assertIn("random delay is additional", r.stderr)

    def test_enabled_subscriber_is_reported_when_timers_are_disabled(self):
        fx = Fixture(self, inventory_extra="          deploy_auto_update: false\n          deploy_push_trigger: true\n")
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        receipt = json.loads(r.stdout)["deployment"]
        self.assertIs(receipt["automatic_timers"], False)
        self.assertIs(receipt["push_trigger"], True)
        self.assertIn("enables the push trigger", r.stderr)
        self.assertIn("disables automatic deployment timers", r.stderr)

    def test_delivery_inherits_global_inventory_settings(self):
        fx = Fixture(self, inventory_extra="          deploy_auto_update: false\n")
        inventory = fx.srv / "ansible" / "inventory.yml"
        inventory.write_text(inventory.read_text().replace("all:\n", "all:\n  vars:\n    deploy_push_trigger: true\n    deploy_auto_update: true\n"))
        fx.git("add", "ansible/inventory.yml")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "declared trigger")
        fx.git("push", "-q", "origin", "main")
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        receipt = json.loads(r.stdout)["deployment"]
        self.assertIs(receipt["push_trigger"], True)
        self.assertIs(receipt["automatic_timers"], False)

    def test_the_principal_is_used_when_the_configured_email_does_not_match(self):
        fx = Fixture(self)
        fx.git("config", "user.email", "someone-else@example.org")
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_not_checked(self):
        fx = Fixture(self)
        change(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["not_checked"])
        self.assertEqual(json.loads(r.stdout)["kind"], "not_checked")

    def test_tree_changed_after_the_check(self):
        fx = Fixture(self)
        self.ready(fx)
        fx.write("apps/ntfy/more.txt", "sneaked in\n")
        fx.git("add", "-A")
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["not_checked"])
        self.assertIn("not the ones that were checked", r.stderr)
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-list", "--count", "main").stdout.strip(), "1")

    def test_unstaged_change_after_the_check(self):
        fx = Fixture(self)
        self.ready(fx)
        fx.write("apps/ntfy/notes.txt", "edited again\n")
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["not_checked"])
        fx.git("checkout", "--", "apps/ntfy/notes.txt")
        fx.write("apps/ntfy/new-untracked.txt", "x\n")
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, EXIT["not_checked"])

    def test_main_moved_after_the_check(self):
        fx = Fixture(self)
        self.ready(fx)
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "moved")
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, EXIT["not_checked"])

    def test_origin_has_moved_on(self):
        fx = Fixture(self)
        other = fx.tmp / "other"
        sh("git", "clone", "-q", str(fx.remote), str(other))
        sh("git", "-C", str(other), "-c", "user.name=T", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false",
           "commit", "-q", "--allow-empty", "-m", "someone else")
        sh("git", "-C", str(other), "push", "-q", "origin", "main")
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["behind"])
        self.assertIn("Pull", r.stderr)

    def test_no_matching_key(self):
        fx = Fixture(self, signers=("a",), keys=("unrelated",))
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["no_key"])
        self.assertIn("SHA256:", r.stderr)
        self.assertIn(r.stderr.count("SHA256:") and "declares 1 signer", r.stderr)
        self.assertNotIn("PRIVATE", r.stderr + r.stdout)
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-list", "--count", "main").stdout.strip(), "1")

    def test_two_matching_keys(self):
        fx = Fixture(self, signers=("a", "b"), keys=("a", "b"))
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["several_keys"])
        self.assertIn("id_a.pub", r.stderr)
        self.assertIn("id_b.pub", r.stderr)
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-list", "--count", "main").stdout.strip(), "1")

    def test_a_copy_of_the_same_key_is_one_key(self):
        fx = Fixture(self)
        shutil.copy(fx.ssh / "id_a.pub", fx.ssh / "copy_of_a.pub")
        self.ready(fx)
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, 0)

    def test_a_key_file_that_is_a_link_is_not_used(self):
        fx = Fixture(self)
        pub = fx.ssh / "id_a.pub"
        real = fx.tmp / "real.pub"
        shutil.move(pub, real)
        os.symlink(real, pub)
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["no_key"])
        self.assertIn("is a link", r.stderr)

    def test_a_private_key_that_is_a_link_is_the_owners_own_choice(self):
        # Only the .pub file picks the key, and a link there is refused. The
        # private file is never read by this program; ssh-keygen finds it, so
        # an owner who links their own private key still signs, and the
        # signature is verified against the declared signers all the same.
        fx = Fixture(self)
        priv = fx.ssh / "id_a"
        real = fx.tmp / "real_priv"
        shutil.move(priv, real)
        os.symlink(real, priv)
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg), SSH_AUTH_SOCK="")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_garbage_and_huge_pub_files_are_skipped(self):
        fx = Fixture(self)
        (fx.ssh / "junk.pub").write_text("not a key\n")
        (fx.ssh / "huge.pub").write_text("ssh-ed25519 " + "A" * 100000 + "\n")
        (fx.ssh / "dir.pub").mkdir()
        self.ready(fx)
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, 0)

    def test_no_declared_signers(self):
        fx = Fixture(self)
        (fx.srv / "ansible" / "inventory.yml").write_text(
            "all:\n  children:\n    servers:\n      hosts:\n        box:\n          deploy_allowed_signers: []\n")
        fx.git("add", "-A")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "no signers")
        fx.git("push", "-q", "origin", "main")
        self.ready(fx)
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, EXIT["no_signers"])

    def test_signers_come_from_the_pushed_inventory_not_the_staged_one(self):
        fx = Fixture(self, signers=("a",), keys=("a", "evil"))
        evil = fx.pubs["evil"]
        inv = fx.srv / "ansible" / "inventory.yml"
        inv.write_text(inv.read_text() + f'            - "a@example.org {evil}"\n')
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg))
        # the staged inventory adds "evil" as a signer; the server does not trust it yet
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(os.path.basename(str(fx.ssh / "id_a.pub")), r.stderr)

    def test_legacy_ansible_hosts_ini(self):
        fx = Fixture(self)
        fx.git("rm", "-q", "-r", "ansible")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "drop inventory")
        fx.git("push", "-q", "origin", "main")
        line = json.dumps([f"a@example.org {fx.pubs['a']}"])
        (fx.srv / "ansible").mkdir()
        (fx.srv / "ansible" / "hosts").write_text(
            "[servers]\nbox ansible_host=1.2.3.4 deploy_user_public_key=\"ssh-ed25519 AAAA x\" "
            f"deploy_allowed_signers='{line}' deploy_auto_update=true\n")
        (fx.srv / ".gitignore").write_text(".env\napps/*/.env\nansible/hosts\n")
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_message_file_problems(self):
        fx = Fixture(self)
        self.ready(fx)
        empty = fx.tmp / "empty"
        empty.write_text("  \n")
        big = fx.tmp / "big"
        big.write_text("x" * 70000)
        for arg in (str(empty), str(big), str(fx.tmp), str(fx.tmp / "missing")):
            self.assertEqual(fx.sp("sign", arg).returncode, EXIT["message"], arg)
        self.assertEqual(fx.sp("sign").returncode, 2)

    def test_message_with_odd_content_is_kept_verbatim(self):
        fx = Fixture(self)
        self.ready(fx)
        fx.msg.write_text("Subject with $(touch pwned) and `ticks`\n\n- body line\n")
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, 0)
        body = sh("git", "-C", str(fx.remote), "log", "-1", "--format=%B", "main").stdout
        self.assertIn("$(touch pwned) and `ticks`", body)
        self.assertFalse((fx.srv / "pwned").exists())

    def test_a_bad_signature_is_undone_and_not_pushed(self):
        fx = Fixture(self)
        # the declared signer has expired, so the key matches but the signature cannot verify
        inv = fx.srv / "ansible" / "inventory.yml"
        line = json.dumps(f'a@example.org valid-before="20000101" {fx.pubs["a"]}')
        head = inv.read_text().split("deploy_allowed_signers:")[0]
        inv.write_text(head + "deploy_allowed_signers:\n            - " + line + "\n")
        fx.git("add", "-A")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "expire the signer")
        fx.git("push", "-q", "origin", "main")
        self.ready(fx)
        before = fx.git("rev-parse", "HEAD").stdout
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["bad_signature"], r.stderr)
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-list", "--count", "main").stdout.strip(), "2")
        self.assertEqual(fx.git("rev-parse", "HEAD").stdout, before)
        self.assertEqual(fx.git("write-tree").stdout.strip(), json.loads(
            (fx.srv / ".git" / "server-push-checked").read_text())["tree"])

    def test_a_refused_push_keeps_the_signed_commit(self):
        fx = Fixture(self)
        self.ready(fx)
        hook = fx.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho refused >&2\nexit 1\n")
        hook.chmod(0o755)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["push_refused"])
        self.assertIn("git push origin main", r.stderr)



HARDEN = "ansible/files/compose-audit/check-compose-hardening.py"
DECL = ("scripts/server/check-app-declarations.py", "scripts/server/declaration-requirements.json")


def load_module():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("server_push_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader("server_push_under_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def add_a_setting(fx, setting):
    app = fx.srv / "apps" / "ntfy" / "docker-compose.yml"
    app.write_text(app.read_text().replace("    init: true\n", "    init: true\n    " + setting + "\n", 1))


def make_privileged(fx):
    app = fx.srv / "apps" / "ntfy" / "docker-compose.yml"
    app.write_text(app.read_text().replace('user: "10011:10011"', 'user: "0:0"', 1))


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class Review(unittest.TestCase):
    """The harder cases."""

    def test_a_late_git_add_is_not_signed(self):
        # The signing program runs while the key is in use (a passphrase prompt
        # can take minutes). Whatever is staged then must not be signed.
        fx = Fixture(self)
        self.ready(fx)
        want = fx.git("write-tree").stdout.strip()
        real = shutil.which("ssh-keygen")
        bindir = fx.tmp / "bin"
        bindir.mkdir()
        wrapper = bindir / "ssh-keygen"
        wrapper.write_text(f"""#!/bin/sh
case "$*" in
  *"-Y sign"*) echo sneaked > "{fx.srv}/late.txt"; git -C "{fx.srv}" add late.txt ;;
esac
exec {real} "$@"
""")
        wrapper.chmod(0o755)
        r = fx.sp("--json", "sign", str(fx.msg), PATH=f"{bindir}:{os.environ['PATH']}")
        self.assertEqual(r.returncode, 0, r.stderr)
        commit = json.loads(r.stdout)["commit"]
        pushed = sh("git", "-C", str(fx.remote), "ls-tree", "-r", "--name-only", commit).stdout
        self.assertNotIn("late.txt", pushed)
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-parse", commit + "^{tree}").stdout.strip(), want)
        self.assertTrue((fx.srv / "late.txt").exists())

    def ready(self, fx):
        change(fx)
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_checked_tree_is_what_is_signed(self):
        fx = Fixture(self)
        self.ready(fx)
        want = fx.git("write-tree").stdout.strip()
        r = fx.sp("--json", "sign", str(fx.msg))
        commit = json.loads(r.stdout)["commit"]
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-parse", commit + "^{tree}").stdout.strip(), want)

    def test_an_ssh_remote_works(self):
        # core.sshCommand must be the real ssh, not empty: an empty value breaks every ssh remote.
        fx = Fixture(self)
        bindir = fx.tmp / "bin"
        bindir.mkdir()
        log = fx.tmp / "ssh.log"
        fake = bindir / "ssh"
        fake.write_text(f"""#!/bin/sh
echo called >> "{log}"
while [ $# -gt 0 ]; do
  case "$1" in -o|-p|-i|-l) shift 2 ;; -*) shift ;; *) break ;; esac
done
shift
exec sh -c "$*"
""")
        fake.chmod(0o755)
        fx.git("remote", "set-url", "origin", f"ssh://fake{fx.remote}")
        fx.git("config", "core.sshCommand", "/bin/false")
        change(fx)
        env = {"PATH": f"{bindir}:{os.environ['PATH']}"}
        self.assertEqual(fx.sp("check", **env).returncode, 0)
        r = fx.sp("sign", str(fx.msg), **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(log.exists())

    def test_a_staged_rename_is_signed(self):
        fx = Fixture(self)
        fx.write("notes-old.txt", "x\n")
        fx.git("add", "-A")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "add a file")
        fx.git("push", "-q", "origin", "main")
        fx.git("mv", "notes-old.txt", "notes new (renamed).txt")
        self.assertEqual(fx.sp("check").returncode, 0)
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        # and a copy-like change: the same content added under a second name
        fx.write("copy-of-new.txt", "x\n")
        self.assertEqual(fx.sp("check").returncode, 0)
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, 0)

    def test_a_rename_after_the_check_is_caught(self):
        fx = Fixture(self)
        fx.write("a-file.txt", "x\n")
        fx.git("add", "-A")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "add a file")
        fx.git("push", "-q", "origin", "main")
        change(fx)
        self.assertEqual(fx.sp("check").returncode, 0)
        os.rename(fx.srv / "a-file.txt", fx.srv / "b-file.txt")
        r = fx.sp("sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["not_checked"], r.stderr)
        fx.git("add", "-A")
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, EXIT["not_checked"])

    def test_unpushed_local_commits_are_refused_and_signers_come_from_origin(self):
        fx = Fixture(self, signers=("a",), keys=("a", "evil"))
        inv = fx.srv / "ansible" / "inventory.yml"
        inv.write_text(inv.read_text() + f'            - "a@example.org {fx.pubs["evil"]}"\n')
        fx.git("add", "-A")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "local only: adds a signer")
        change(fx)
        self.assertEqual(fx.sp("check").returncode, 0)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["unpushed"], r.stderr)
        self.assertEqual(json.loads(r.stdout)["kind"], "unpushed")
        self.assertEqual(sh("git", "-C", str(fx.remote), "rev-list", "--count", "main").stdout.strip(), "1")

    def test_the_source_of_the_signers_is_reported(self):
        fx = Fixture(self)
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertIn("ansible/inventory.yml at origin/main", json.loads(r.stdout)["signers_source"])
        self.assertIn("signers read from ansible/inventory.yml", r.stderr)

    def test_the_legacy_inventory_is_named_as_untracked(self):
        fx = Fixture(self)
        fx.git("rm", "-q", "-r", "ansible")
        fx.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "drop inventory")
        fx.git("push", "-q", "origin", "main")
        line = json.dumps([f"a@example.org {fx.pubs['a']}"])
        (fx.srv / "ansible").mkdir()
        (fx.srv / "ansible" / "hosts").write_text(f"[servers]\nbox deploy_allowed_signers='{line}'\n")
        (fx.srv / ".gitignore").write_text(".env\napps/*/.env\nansible/hosts\n")
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("untracked", json.loads(r.stdout)["signers_source"])

    def test_the_diff_is_shown_before_signing(self):
        fx = Fixture(self)
        self.ready(fx)
        r = fx.sp("--json", "sign", str(fx.msg))
        body = json.loads(r.stdout)
        self.assertTrue(any("notes.txt" in ln for ln in body["diff_stat"]))
        self.assertIn("notes.txt", r.stderr)
        self.assertLess(r.stderr.index("notes.txt"), r.stderr.index("signing with"))

    def test_a_scaffold_pointer_move_is_shown(self):
        fx = Fixture(self)
        before = fx.git("rev-parse", "HEAD:scaffold").stdout.strip()
        (fx.srv / "scaffold" / "NEWS").write_text("new\n")
        sh("git", "-C", str(fx.srv / "scaffold"), "add", "-A")
        sh("git", "-C", str(fx.srv / "scaffold"), "-c", "user.name=T", "-c", "user.email=t@example.org",
           "-c", "commit.gpgsign=false", "commit", "-q", "-m", "news")
        after = sh("git", "-C", str(fx.srv / "scaffold"), "rev-parse", "HEAD").stdout.strip()
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, 0, r.stderr)
        body = json.loads(r.stdout)
        self.assertEqual(body["scaffold"], {"from": before, "to": after})
        self.assertIn("scaffold pointer", r.stderr)

    def test_scaffold_checks_run_on_the_export_not_the_clone(self):
        stub = '#!/usr/bin/env bash\n[ -e "$SERVER_ROOT/local-only.txt" ] && { echo "saw an untracked file"; exit 1; }\n' \
               '[ -e "$SERVER_ROOT/ci-marker.txt" ] || { echo "not the export"; exit 1; }\nexit 0\n'
        fx = Fixture(self, scaffold_text={"scripts/server/check-template-consistency.sh": stub})
        fx.write("ci-marker.txt", "tracked\n")
        (fx.srv / "local-only.txt").write_text("ignored here\n")
        (fx.srv / ".gitignore").write_text(".env\napps/*/.env\nlocal-only.txt\n")
        r = fx.sp("check")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_privilege_findings_warn_by_default_and_refuse_when_enforced(self):
        fx = Fixture(self, scaffold_copy=(HARDEN,))
        make_privileged(fx)
        r = fx.sp("--json", "check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warn", r.stderr)
        self.assertTrue(any(c.get("warning") for c in json.loads(r.stdout)["checks"]))
        fx2 = Fixture(self, scaffold_copy=(HARDEN,), inventory_extra="          deploy_stack_gate: enforce\n")
        make_privileged(fx2)
        r = fx2.sp("check")
        self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
        self.assertIn("enforce", r.stderr)

    def test_a_user_that_cannot_be_read_on_this_computer_is_a_warning(self):
        # The image is not here, and nothing pulls it. The server decides.
        absent = "vps-scaffold-test-absent:1@sha256:" + "0" * 64
        for user in ('user: "app"', ""):
            fx = Fixture(self, scaffold_copy=(HARDEN,), inventory_extra="          deploy_stack_gate: enforce\n")
            app = fx.srv / "apps" / "ntfy" / "docker-compose.yml"
            text = app.read_text()
            self.assertIn('user: "10011:10011"', text)
            app.write_text(re.sub(r"(?m)^    image: .*$", "    image: " + absent,
                                  text.replace('    user: "10011:10011"\n', f"    {user}\n" if user else "", 1)))
            r = fx.sp("--json", "check")
            self.assertEqual(r.returncode, 0, r.stderr)
            found = [c for c in json.loads(r.stdout)["checks"] if c["name"] == "stack gate: privileges"]
            self.assertTrue(found and found[0]["ok"] and found[0].get("warning"), r.stderr)
            self.assertIn("The server looks it up when it deploys.", r.stderr)

    def test_a_setting_the_checks_do_not_know_is_refused_in_warn_mode(self):
        for setting in ("a_later_setting: true", "annotations: {a: b}", "privileged: true",
                        "cap_add: [SYS_ADMIN]", "env_file: /opt/deploy/apps/ntfy/.env"):
            with self.subTest(setting=setting):
                fx = Fixture(self, scaffold_copy=(HARDEN,))
                add_a_setting(fx, setting)
                r = fx.sp("check")
                self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
                self.assertIn(setting.split(":")[0], r.stderr)

    def test_a_privilege_refusal_names_the_exception_that_would_excuse_it(self):
        fx = Fixture(self, scaffold_copy=(HARDEN,), inventory_extra="          deploy_stack_gate: enforce\n")
        make_privileged(fx)
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["not_ready"])
        need = [ln for ln in r.stderr.splitlines() if "deploy-ntfy-1@" in ln]
        self.assertTrue(need, r.stderr)

    def test_a_bad_declaration_marker_fails_the_check(self):
        fx = Fixture(self, scaffold_copy=DECL)
        snip = fx.srv / "apps" / "ntfy" / "ntfy.caddy"
        snip.write_text("# scaffold-data: bogus -- why\n" + snip.read_text())
        r = fx.sp("check")
        self.assertEqual(r.returncode, EXIT["not_ready"], r.stderr)
        self.assertIn("scaffold-data", r.stderr)

    def test_an_unreadable_pub_file_is_skipped(self):
        fx = Fixture(self)
        bad = fx.ssh / "locked.pub"
        bad.write_text("x")
        bad.chmod(0)
        self.addCleanup(bad.chmod, 0o600)
        self.ready(fx)
        self.assertEqual(fx.sp("sign", str(fx.msg)).returncode, 0)

    def test_a_key_held_only_by_ssh_agent_is_found(self):
        fx = Fixture(self, signers=("a",), keys=())
        sock = fx.tmp / "agent.sock"
        out = sh("ssh-agent", "-a", str(sock)).stdout
        pid = [ln for ln in out.split(";") if "SSH_AGENT_PID" in ln][0].split("=")[1].strip()
        self.addCleanup(subprocess.run, ["kill", pid])
        sh("ssh-add", str(fx.tmp / "k_a"), env={"SSH_AUTH_SOCK": str(sock), "PATH": os.environ["PATH"]})
        self.ready(fx)
        r = fx.sp("sign", str(fx.msg), SSH_AUTH_SOCK=str(sock))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ssh-agent", r.stderr)
        # with no agent and no files it is the plain no-key refusal
        fx2 = Fixture(self, signers=("a",), keys=())
        self.ready(fx2)
        self.assertEqual(fx2.sp("sign", str(fx2.msg)).returncode, EXIT["no_key"])

    def test_a_refused_push_reports_the_commit_in_json(self):
        fx = Fixture(self)
        self.ready(fx)
        hook = fx.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        r = fx.sp("--json", "sign", str(fx.msg))
        self.assertEqual(r.returncode, EXIT["push_refused"])
        body = json.loads(r.stdout)
        self.assertEqual(len(body["commit"]), 40)
        self.assertEqual(body["kind"], "push_refused")
        self.assertNotIn("deployment", body)

    def test_an_unexpected_fault_is_reported_as_internal(self):
        mod = load_module()
        def boom():
            raise RuntimeError("secret-looking detail")
        mod.do_check = boom
        import io
        import contextlib
        out, er = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(er):
            code = mod.main(["--json", "check"])
        self.assertEqual(code, 3)
        body = json.loads(out.getvalue())
        self.assertEqual((body["kind"], body["exit"], body["ok"]), ("internal", 3, False))

    def test_interrupt_is_exit_130(self):
        mod = load_module()
        def stop():
            raise KeyboardInterrupt
        mod.do_check = stop
        import io
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = mod.main(["--json", "check"])
        self.assertEqual(code, 130)
        self.assertEqual(json.loads(out.getvalue())["kind"], "interrupted")


if __name__ == "__main__":
    unittest.main()
