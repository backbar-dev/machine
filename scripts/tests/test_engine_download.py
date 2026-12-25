#!/usr/bin/env python3
"""Run extracted download tasks against disposable local files.

Requires Ansible and PyYAML. No role, service, external URL or real engine
executes: fixed installation paths are redirected into a temporary fixture,
publishers use file:// or loopback, and the binary prints a fixed test version.
Run as an unprivileged user without external networking.
"""
import copy
import hashlib
import http.server
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: loader.construct_scalar(node))
TASKS = yaml.load((ROOT / "ansible/roles/deploy-user/tasks/main.yml").read_text(), Loader=Loader)
ENGINE = next(t["block"] for t in TASKS if t.get("name") == "Deploy engine")
SELECTED = [next(t for t in ENGINE if t.get("name") == name)
            for name in ("Hash the installed engine", "Install a new engine")]
VERSION = "fixture-1.2.3"
BINARY = b"#!/bin/sh\nprintf 'fixture-1.2.3\\n'\n"
SHA = hashlib.sha256(BINARY).hexdigest()
OLD = b"previous fixture engine\n"
PREVIOUS_VERSION = "fixture-1.2.2"
PREVIOUS = b"#!/bin/sh\nprintf 'fixture-1.2.2\\n'\n"
TRACE_PLUGIN = '''
from ansible.plugins.callback import CallbackBase
import json, os
class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = 'aggregate'
    CALLBACK_NAME = 'fixture_trace'
    CALLBACK_NEEDS_ENABLED = True
    def record(self, result, status):
        with open(os.environ['ENGINE_FIXTURE_TRACE'], 'a') as f:
            f.write(json.dumps({'name': result._task.get_name(), 'status': status})+'\\n')
    def v2_runner_on_ok(self, result): self.record(result, 'ok')
    def v2_runner_on_failed(self, result, ignore_errors=False): self.record(result, 'failed')
    def v2_runner_on_skipped(self, result): self.record(result, 'skipped')
'''


def leaves(tasks):
    for task in tasks:
        nested = False
        for key in ("block", "rescue", "always"):
            if key in task:
                nested = True
                yield from leaves(task[key])
        if not nested:
            yield task


def redirected(value, folder):
    if isinstance(value, dict):
        value = {k: 0 if k == "delay" else v for k, v in value.items()}
        return {k: str(os.getuid() if k == "owner" else os.getgid())
                if k in ("owner", "group") and v == "root" else redirected(v, folder)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redirected(v, folder) for v in value]
    if isinstance(value, str):
        return value.replace("/usr/local/sbin/", str(folder) + "/")
    return value


def setUpModule():
    if os.geteuid() == 0:
        raise RuntimeError("run this fixture as a nonroot user")


class PinnedDownloads(unittest.TestCase):
    """Check the CI downloads and run the Ansible tasks against loopback."""

    def test_retained_core_uses_the_same_wheel_and_checksum(self):
        from jinja2 import Template
        role = ROOT / "ansible/roles/host-apply"
        pins = yaml.safe_load((role / "defaults/main.yml").read_text())
        tasks = yaml.load((role / "tasks/main.yml").read_text(), Loader=Loader)
        fetch, = [t["ansible.builtin.get_url"] for t in leaves(tasks)
                  if t.get("register") == "host_apply_core_dl"]
        wheel = f"ansible_core-{pins['host_apply_ansible_core_version']}-py3-none-any.whl"
        for base in (pins["host_apply_ansible_core_artifacts"], "file:///media/ansible"):
            settings = {**pins, "host_apply_ansible_core_artifacts": base}
            self.assertEqual(Template(fetch["url"]).render(settings), f"{base}/{wheel}")
            self.assertEqual(Template(fetch["checksum"]).render(settings),
                             "sha256:" + pins["host_apply_ansible_core_wheel_sha256"])

    def test_a_new_pin_set_holds_every_collection(self):
        # A play that vps-host-apply runs carries the old set's collections
        # path. ansible-galaxy skips whatever it finds there, and the old set
        # is then removed, so the install names the new set's path alone.
        tasks = list(leaves(yaml.load((ROOT / "ansible/roles/host-apply/tasks/main.yml").read_text(), Loader=Loader)))
        names = [t.get("name") for t in tasks]
        install = names.index("Install the collections from the copied files")
        check = names.index("Check each collection is in this pin set")
        self.assertLess(install, check)
        self.assertLess(check, names.index("Mark this pin set complete"))
        self.assertLess(check, names.index("Remove older pin sets"))
        install, check = tasks[install], tasks[check]
        argv = install["ansible.builtin.command"]["argv"]
        self.assertIn("--force", argv)
        self.assertEqual(install["environment"]["ANSIBLE_COLLECTIONS_PATH"], argv[argv.index("-p") + 1])
        self.assertEqual(check["loop"], install["loop"])
        self.assertTrue(check["ansible.builtin.command"]["argv"][2].startswith(argv[argv.index("-p") + 1]))
        self.assertNotIn("failed_when", check)

    def pinned_download(self, tool, arch, text):
        """What a role would download with TEXT as pins/host-tools.yml: (the play's
        run, the URL and checksum or None). The role's own check and resolve tasks run."""
        role, download, resolve, checksum = {
            "restic": ("backup", "Download restic binary", "Resolve restic release architecture and checksum",
                       "backup_restic_checksum"),
            "sops": ("deploy-user", "Download sops", "Resolve the sops architecture and checksum",
                     "deploy_sops_checksum"),
            "age": ("deploy-user", "Download age", "Resolve the age checksum", "deploy_age_checksum")}[tool]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            here = base / "ansible/roles" / role
            (here / "tasks").mkdir(parents=True)
            (here / "defaults").mkdir()
            (base / "pins").mkdir()
            (base / "pins/host-tools.yml").write_text(text)
            (here / "defaults/main.yml").write_bytes((ROOT / "ansible/roles" / role / "defaults/main.yml").read_bytes())
            tasks = list(leaves(yaml.load((ROOT / "ansible/roles" / role / "tasks/main.yml").read_text(), Loader=Loader)))
            names = [t.get("name") for t in tasks]
            refuse = names.index("Refuse a pin that is not a release version and checksum")
            self.assertLess(refuse, min(names.index(n) for n in names if n and re.match(
                "(Resolve|Download|Check the installed|Check installed) .*(restic|sops|age )", n)))
            get = tasks[names.index(download)]
            show = {"name": "show", "vars": {**get.get("vars", {}), "url": get["ansible.builtin.get_url"]["url"]},
                    "ansible.builtin.copy": {"dest": str(base / "out"),
                                             "content": "{{ url | trim }} {{ " + checksum + " | trim }}"}}
            machine = {"amd64": "x86_64", "arm64": "aarch64"}[arch]
            (here / "tasks/main.yml").write_text(yaml.safe_dump(
                [{"ansible.builtin.set_fact": {"ansible_facts": {"architecture": machine}, "deploy_sops_arch": arch}},
                 tasks[refuse], tasks[names.index(resolve)], show]))
            (base / "ansible/play.yml").write_text(yaml.safe_dump(
                [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                  "vars": {"ansible_python_interpreter": sys.executable}, "roles": [role]}]))
            run = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml"], cwd=base / "ansible",
                                 env=dict(PATH=os.environ["PATH"], HOME=tmp, LANG="C.UTF-8"),
                                 capture_output=True, text=True, timeout=60)
            out = base / "out"
            return run, out.read_text().split() if out.exists() else None

    def test_roles_install_the_pinned_releases(self):
        """The URL and checksum each role gives a download are those in pins/host-tools.yml."""
        text = (ROOT / "pins/host-tools.yml").read_text()
        files = {"restic": "restic_{}_linux_{}.bz2", "sops": "sops-v{}.linux.{}", "age": "age-v{}-linux-{}.tar.gz"}
        for tool, file in files.items():
            for arch in ("amd64", "arm64"):
                with self.subTest(tool=tool, arch=arch):
                    pin = yaml.safe_load(text)[tool][arch]
                    run, got = self.pinned_download(tool, arch, text)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertEqual(got[1], "sha256:" + pin["sha256"])
                    self.assertEqual(got[0].rsplit("/", 2)[1:], [pin["version"], file.format(pin["version"][1:], arch)])

    def test_roles_refuse_a_pin_that_is_not_a_release(self):
        """No URL is built from a malformed version or checksum."""
        good = yaml.safe_load((ROOT / "pins/host-tools.yml").read_text())
        for tool in good:
            version, sha = good[tool]["amd64"]["version"], good[tool]["amd64"]["sha256"]
            for key, value in (("version", version + "/../.."), ("version", version + "\n"), ("version", version[1:]),
                               ("version", "v1.2"), ("sha256", sha[:-1]), ("sha256", sha.upper()),
                               ("sha256", sha + "\n")):
                pins = yaml.safe_load(yaml.safe_dump(good))
                for arch in ("amd64", "arm64") if key == "version" else ("arm64",):
                    pins[tool][arch][key] = value
                with self.subTest(tool=tool, key=key, value=value):
                    run, got = self.pinned_download(tool, "amd64", yaml.safe_dump(pins))
                    self.assertNotEqual(run.returncode, 0)
                    self.assertIn("is not a release version and checksum", run.stdout)
                    self.assertIsNone(got)

    def test_retry_before_installation(self):
        backup = yaml.load((ROOT / "ansible/roles/backup/tasks/main.yml").read_text(), Loader=Loader)
        for name, pin in (("Download sops", "deploy_sops_checksum"),
                          ("Download age", "deploy_age_checksum"),
                          ("Download restic binary", "backup_restic_checksum")):
            task = next(t for t in leaves(TASKS + backup) if t.get("name") == name)
            options = task["ansible.builtin.get_url"]
            self.assertEqual(options["checksum"], "{{ " + pin + " }}")
            self.assertEqual((task["retries"], task["delay"]), (2, 3))
            self.assertLessEqual(options["timeout"], 30)
            for replies, success in ((("disconnect", 503, 200), True), ((503, 503, 503), False),
                                     ((404,), False), (("wrong digest",), False), (("short",), False)):
                with self.subTest(tool=name, replies=replies):
                    self.fetch(task, pin, replies, success)

    def fetch(self, task, pin, replies, success):
        calls = []

        class Publisher(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                reply = replies[min(len(calls), len(replies) - 1)]
                calls.append(reply)
                if reply == "disconnect":
                    self.close_connection = True
                    return
                self.send_response(reply if isinstance(reply, int) else 200)
                if reply == "short":
                    self.send_header("Content-Length", str(len(BINARY)))
                self.end_headers()
                self.wfile.write(BINARY if reply == 200 else b"wrong")

        with tempfile.TemporaryDirectory() as tmp, http.server.HTTPServer(("127.0.0.1", 0), Publisher) as server:
            dest = Path(tmp) / "download"
            dest.write_bytes(OLD)
            # Only the download runs, with no installation paths or owner changes.
            step = {k: task[k] for k in ("name", "register", "retries", "until")}
            options = task["ansible.builtin.get_url"]
            step["delay"] = 0
            step["ansible.builtin.get_url"] = {
                "url": f"http://127.0.0.1:{server.server_port}/test", "dest": str(dest),
                "checksum": options["checksum"], "force": options.get("force", False), "use_proxy": False}
            play = Path(tmp) / "test.yml"
            play.write_text(yaml.safe_dump([dict(hosts="localhost", connection="local", gather_facts=False,
                vars={"ansible_python_interpreter": sys.executable, pin: "sha256:" + SHA}, tasks=[step])]))
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                env = dict(PATH=os.environ["PATH"], HOME=tmp, LANG="C.UTF-8", ANSIBLE_NOCOLOR="1")
                run = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], cwd=tmp, env=env,
                                     capture_output=True, text=True, timeout=30)
            finally:
                server.shutdown()
                thread.join()
            self.assertEqual(run.returncode == 0, success, run.stdout + run.stderr)
            self.assertEqual(tuple(calls), replies, run.stdout + run.stderr)
            self.assertEqual(dest.read_bytes(), BINARY if success else OLD)


class EngineDownload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Refuse to execute a broadened subtree. Only these modules/paths and
        # the version-printing fixture command may run in this harness.
        allowed = {"ansible.builtin.stat", "ansible.builtin.assert", "ansible.builtin.get_url",
                   "ansible.builtin.copy", "ansible.builtin.command", "ansible.builtin.tempfile",
                   "ansible.builtin.file", "ansible.builtin.fail"}
        for task in leaves(SELECTED):
            modules = {k for k in task if k.startswith("ansible.")}
            if len(modules) != 1 or not modules <= allowed:
                raise RuntimeError("engine fixture subtree has an unexpected action")
            module = next(iter(modules))
            if module == "ansible.builtin.command" and task[module] != "/usr/local/sbin/.vps-deployd.staged version":
                raise RuntimeError("engine fixture command changed")
            for key, value in task[module].items() if isinstance(task[module], dict) else []:
                if key in ("path", "src", "dest") and value not in (
                        "{{ deploy_engine_binary_src }}", "{{ deploy_engine_probe.path }}",
                        "{{ deploy_engine_probe.path }}/vps-deployd"):
                    if value not in ("/usr/local/sbin/vps-deployd", "/usr/local/sbin/vps-deployd.prev", "/usr/local/sbin/.vps-deployd.staged"):
                        raise RuntimeError("engine fixture filesystem path changed")

    def run_case(self, published, *, controller=None, installed=False, stale=False, check=False,
                 live_bytes=None, staged_bytes=None, previous_bytes=None, pinned=BINARY, version=VERSION, report=None, releases=None):
        with tempfile.TemporaryDirectory(prefix="engine-download-") as d:
            root = Path(d)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            live, staged = bin_dir / "vps-deployd", bin_dir / ".vps-deployd.staged"
            live.write_bytes(live_bytes if live_bytes is not None else BINARY if installed else OLD)
            live.chmod(0o750)
            if stale or staged_bytes is not None:
                staged.write_bytes(staged_bytes if staged_bytes is not None else BINARY)
                staged.chmod(0o700)
            if previous_bytes is not None:
                (bin_dir / "vps-deployd.prev").write_bytes(previous_bytes)
            scratch = root / "scratch"
            scratch.mkdir()
            dest = root / "releases" / ("deployd-v" + version) / "vps-deployd-linux-fixture"
            dest.parent.mkdir(parents=True)
            if published is not None:
                dest.write_bytes(published)
            source = ""
            if controller is not None:
                path = root / "controller"
                path.write_bytes(controller)
                source = str(path)
            callbacks = root / "callbacks"
            callbacks.mkdir()
            (callbacks / "fixture_trace.py").write_text(TRACE_PLUGIN)
            trace = root / "trace.jsonl"
            config = root / "ansible.cfg"
            config.write_text('[defaults]\nretry_files_enabled = False\ncallbacks_enabled = fixture_trace\n')
            play = root / "play.yml"
            play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False,
                "vars": {"ansible_connection": "local", "ansible_python_interpreter": sys.executable,
                         "deploy_engine_release_urls": [releases or (root / "releases").as_uri()], "deploy_engine_version": version,
                         "deploy_engine_arch": "fixture", "deploy_engine_sha256": hashlib.sha256(pinned).hexdigest(),
                         "deploy_engine_binary_src": source},
                "tasks": redirected(copy.deepcopy(SELECTED), bin_dir)}], sort_keys=False))
            env = dict(os.environ, HOME=str(root), ANSIBLE_CONFIG=str(config),
                       ANSIBLE_CALLBACK_PLUGINS=str(callbacks), ANSIBLE_LOCAL_TEMP=str(root / "local"),
                       ANSIBLE_REMOTE_TEMP=str(root / "remote"), ENGINE_FIXTURE_TRACE=str(trace),
                       PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(scratch))
            command = ["ansible-playbook", "-i", "localhost,", str(play)]
            if check:
                command.append("--check")
            result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=35)
            # A dry run's scratch fetch leaves nothing behind.
            self.assertEqual([p.name for p in scratch.iterdir() if p.name.startswith("vps-deployd-check.")], [])
            if report is not None:
                report.update(staged=staged.read_bytes() if staged.exists() else None, trace=trace.read_text() if trace.exists() else "")
            events = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
            attempts = [(e["name"], e["status"]) for e in events
                        if e["name"] == "Download the engine from its release"
                        and e["status"] != "skipped"]
            return result, attempts, live.read_bytes(), (bin_dir / "vps-deployd.prev").read_bytes() if (bin_dir / "vps-deployd.prev").exists() else None

    def test_a_missing_release_is_named_as_missing(self):
        """The message gives the server's own answer, in a play and in a dry run."""
        class Publisher(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_error(404)

            do_HEAD = do_GET  # what a dry run asks with

        with http.server.HTTPServer(("127.0.0.1", 0), Publisher) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                for check in (False, True):
                    with self.subTest(check=check):
                        result, _, live, _ = self.run_case(
                            None, check=check, releases=f"http://127.0.0.1:{server.server_port}")
                        self.assertNotEqual(result.returncode, 0)
                        self.assertRegex(re.sub(r"\s+", " ", result.stdout),
                                         r"could not be downloaded from http://127\.0\.0\.1:\S+: HTTP Error 404: Not Found\.")
                        self.assertEqual(live, OLD)
            finally:
                server.shutdown()
                thread.join()

    def test_one_source_and_the_same_checksum_everywhere(self):
        defaults = yaml.safe_load((ROOT / "ansible/roles/deploy-user/defaults/main.yml").read_text())
        self.assertEqual(defaults["deploy_engine_release_urls"], ["https://github.com/backbar-dev/machine/releases/download"])
        # A dry run fetches from the same source with the same checksum.
        download, check = [t for t in leaves(SELECTED) if "ansible.builtin.get_url" in t]
        self.assertNotIn("check_mode", download)
        self.assertIs(check["check_mode"], False)
        for task, dest, mode in ((download, "/usr/local/sbin/.vps-deployd.staged", "0700"),
                                 (check, "{{ deploy_engine_probe.path }}/vps-deployd", "0600")):
            d = task["ansible.builtin.get_url"]
            self.assertEqual((d["url"], d["checksum"], d["dest"], d["mode"], d["timeout"], d["force"]),
                             ("{{ deploy_engine_url }}", "sha256:{{ deploy_engine_sha256 }}", dest, mode, 20, True))
            self.assertEqual((task["retries"], task["delay"]), (5, 6))
        self.assertEqual((download["ansible.builtin.get_url"]["owner"], download["ansible.builtin.get_url"]["group"]), ("root", "root"))

    def test_a_short_fault_of_the_network_is_tried_again(self):
        for task in [copy.deepcopy(t) for t in leaves(SELECTED) if "ansible.builtin.get_url" in t]:
            task["ansible.builtin.get_url"]["checksum"] = "{{ deploy_engine_checksum }}"
            for replies, success in ((("disconnect", 503, "disconnect", 503, 200), True), ((503,) * 6, False),
                                     (("wrong digest",), False)):
                with self.subTest(task=task["name"], replies=replies):
                    PinnedDownloads.fetch(self, task, "deploy_engine_checksum", replies, success)

    def test_the_published_engine_is_installed(self):
        r, attempts, live, previous = self.run_case(BINARY)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((attempts, live, previous), ([("Download the engine from its release", "ok")], BINARY, OLD))

    def test_a_failed_download_installs_nothing_and_says_why(self):
        for published, words in ((None, f"Version {VERSION} of the deploy engine could not be downloaded from file://"),
                                 (b"wrong bytes", f"does not match the checksum of version {VERSION}")):
            for options in ({}, {"stale": True}, {"check": True}):
                with self.subTest(published=published, **options):
                    r, _, live, previous = self.run_case(published, **options)
                    said = " ".join(r.stdout.split())
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn(words, said)
                    self.assertIn(f"deployd-v{VERSION}/vps-deployd-linux-fixture", said)
                    self.assertEqual("could not be downloaded" in said, published is None)
                    self.assertEqual((live, previous), (OLD, None))

    def test_matching_installed_engine_needs_no_source(self):
        r, attempts, live, previous = self.run_case(None, installed=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((attempts, live, previous), ([], BINARY, None))

    def test_controller_source_skips_download_but_keeps_checksum(self):
        for source, success in ((BINARY, True), (b"wrong controller bytes", False)):
            r, attempts, live, previous = self.run_case(None, controller=source)
            self.assertEqual(r.returncode == 0, success, r.stdout + r.stderr)
            self.assertEqual(attempts, [])
            self.assertEqual(live, BINARY if success else OLD)
            self.assertEqual(previous, OLD if success else None)

    def test_check_mode_preserves_live_file(self):
        r, _, live, previous = self.run_case(BINARY, check=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((live, previous), (OLD, None))

    def test_check_mode_verifies_the_engine_a_rollback_would_install(self):
        # After an upgrade the newer engine is live and staged, and the older
        # one is kept. A dry run of the previous play checks the controller
        # copy it would install, not the staged file it would replace.
        rollback = dict(controller=PREVIOUS, live_bytes=BINARY, staged_bytes=BINARY, previous_bytes=PREVIOUS,
                        pinned=PREVIOUS, version=PREVIOUS_VERSION)
        report = {}
        r, attempts, live, previous = self.run_case(None, check=True, report=report, **rollback)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((attempts, live, previous, report["staged"]), ([], BINARY, PREVIOUS, BINARY))
        self.assertIn('"The engine on the controller matches deployd/SHA256SUMS", "status": "ok"', report["trace"])
        r, attempts, live, previous = self.run_case(None, **rollback)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((live, previous), (PREVIOUS, BINARY))
        # A wrong controller copy fails the dry run even when the staged file matches.
        wrong = dict(rollback, controller=b"wrong controller bytes", staged_bytes=PREVIOUS)
        r, _, live, previous = self.run_case(None, check=True, **wrong)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("would not be installed", r.stdout)
        self.assertEqual((live, previous), (BINARY, PREVIOUS))

    def test_check_mode_verifies_the_engine_a_forward_move_would_download(self):
        # The older engine is live and staged; the dry run fetches the newer one
        # into a scratch folder and checks it, leaving the host as it was.
        forward = dict(live_bytes=PREVIOUS, staged_bytes=PREVIOUS, previous_bytes=OLD)
        for published, success in ((BINARY, True), (None, False), (b"wrong bytes", False)):
            with self.subTest(published=published):
                report = {}
                r, _, live, previous = self.run_case(published, check=True, report=report, **forward)
                self.assertEqual(r.returncode == 0, success, r.stdout + r.stderr)
                self.assertEqual((live, previous, report["staged"]), (PREVIOUS, OLD, PREVIOUS))
        r, attempts, live, previous = self.run_case(BINARY, **forward)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((len(attempts), live, previous), (1, BINARY, PREVIOUS))


if __name__ == "__main__":
    unittest.main()
