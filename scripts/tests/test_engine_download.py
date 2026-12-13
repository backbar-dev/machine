#!/usr/bin/env python3
"""Run only extracted engine installation tasks against disposable local files.

Requires Ansible and PyYAML. No role, service, external URL or real engine
executes: fixed installation paths are redirected into a temporary fixture,
publishers are file:// folders, and the binary prints a fixed test version.
Run as an unprivileged user; CI/local sandbox should also disable networking.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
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
        return {k: str(os.getuid() if k == "owner" else os.getgid())
                if k in ("owner", "group") and v == "root" else redirected(v, folder)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redirected(v, folder) for v in value]
    if isinstance(value, str):
        return value.replace("/usr/local/sbin/", str(folder) + "/")
    return value


class EngineDownload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.geteuid() == 0:
            raise RuntimeError("run this fixture as a nonroot user")
        # Refuse to execute a broadened subtree. Only these modules/paths and
        # the version-printing fixture command may run in this harness.
        allowed = {"ansible.builtin.stat", "ansible.builtin.assert", "ansible.builtin.get_url",
                   "ansible.builtin.copy", "ansible.builtin.command"}
        for task in leaves(SELECTED):
            modules = {k for k in task if k.startswith("ansible.")}
            if len(modules) != 1 or not modules <= allowed:
                raise RuntimeError("engine fixture subtree has an unexpected action")
            module = next(iter(modules))
            if module == "ansible.builtin.command" and task[module] != "/usr/local/sbin/.vps-deployd.staged version":
                raise RuntimeError("engine fixture command changed")
            for key, value in task[module].items() if isinstance(task[module], dict) else []:
                if key in ("path", "src", "dest") and value != "{{ deploy_engine_binary_src }}":
                    if value not in ("/usr/local/sbin/vps-deployd", "/usr/local/sbin/vps-deployd.prev", "/usr/local/sbin/.vps-deployd.staged"):
                        raise RuntimeError("engine fixture filesystem path changed")

    def run_case(self, first, second, *, controller=None, installed=False, stale=False, check=False, invalid_sources=False):
        with tempfile.TemporaryDirectory(prefix="engine-download-") as d:
            root = Path(d)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            live, staged = bin_dir / "vps-deployd", bin_dir / ".vps-deployd.staged"
            live.write_bytes(BINARY if installed else OLD)
            live.chmod(0o750)
            if stale:
                staged.write_bytes(BINARY)
                staged.chmod(0o700)
            urls = []
            for name, data in (("first", first), ("fallback", second)):
                base = root / name
                dest = base / ("deployd-v" + VERSION) / "vps-deployd-linux-fixture"
                dest.parent.mkdir(parents=True)
                if data is not None:
                    dest.write_bytes(data)
                urls.append(base.as_uri())
            if invalid_sources:
                urls = urls[:1]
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
                         "deploy_engine_release_urls": urls, "deploy_engine_version": VERSION,
                         "deploy_engine_arch": "fixture", "deploy_engine_sha256": SHA,
                         "deploy_engine_binary_src": source},
                "tasks": redirected(copy.deepcopy(SELECTED), bin_dir)}], sort_keys=False))
            env = dict(os.environ, HOME=str(root), ANSIBLE_CONFIG=str(config),
                       ANSIBLE_CALLBACK_PLUGINS=str(callbacks), ANSIBLE_LOCAL_TEMP=str(root / "local"),
                       ANSIBLE_REMOTE_TEMP=str(root / "remote"), ENGINE_FIXTURE_TRACE=str(trace),
                       PYTHONDONTWRITEBYTECODE="1")
            command = ["ansible-playbook", "-i", "localhost,", str(play)]
            if check:
                command.append("--check")
            result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=35)
            events = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
            attempts = [(e["name"], e["status"]) for e in events
                        if e["name"] in ("Download the engine from the first publisher", "Download the engine from the fallback publisher")
                        and e["status"] != "skipped"]
            return result, attempts, live.read_bytes(), (bin_dir / "vps-deployd.prev").read_bytes() if (bin_dir / "vps-deployd.prev").exists() else None

    def test_sources_and_identical_checksum_guards(self):
        defaults = yaml.safe_load((ROOT / "ansible/roles/deploy-user/defaults/main.yml").read_text())
        self.assertEqual(defaults["deploy_engine_release_urls"], [
            "https://github.com/backbar-dev/machine/releases/download",
            "https://github.com/uppertoe/vps-base-template/releases/download"])
        downloads = [t["ansible.builtin.get_url"] for t in leaves(SELECTED) if "ansible.builtin.get_url" in t]
        self.assertEqual(len(downloads), 2)
        for d in downloads:
            self.assertEqual(d["checksum"], "sha256:{{ deploy_engine_sha256 }}")
            self.assertEqual(d["dest"], "/usr/local/sbin/.vps-deployd.staged")
            self.assertEqual((d["owner"], d["group"], d["mode"], d["timeout"]), ("root", "root", "0700", 20))
            self.assertIs(d["force"], True)

    def test_first_publisher_success(self):
        r, attempts, live, previous = self.run_case(BINARY, None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(attempts), 1)
        self.assertEqual((live, previous), (BINARY, OLD))

    def test_fallback_after_unavailable_or_wrong_checksum(self):
        for first in (None, b"wrong bytes"):
            with self.subTest(first=first):
                r, attempts, live, previous = self.run_case(first, BINARY)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual([s for _, s in attempts], ["failed", "ok"])
                self.assertEqual((live, previous), (BINARY, OLD))

    def test_both_failed_never_install_even_with_old_staging(self):
        for stale in (False, True):
            r, attempts, live, previous = self.run_case(None, None, stale=stale)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual([s for _, s in attempts], ["failed", "failed"])
            self.assertEqual((live, previous), (OLD, None))

    def test_wrong_fallback_checksum_never_installs(self):
        r, attempts, live, previous = self.run_case(None, b"wrong fallback bytes")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual([s for _, s in attempts], ["failed", "failed"])
        self.assertEqual((live, previous), (OLD, None))

    def test_invalid_source_count_refuses_before_download(self):
        r, attempts, live, previous = self.run_case(BINARY, BINARY, invalid_sources=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((attempts, live, previous), ([], OLD, None))

    def test_matching_installed_engine_needs_no_source(self):
        r, attempts, live, previous = self.run_case(None, None, installed=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((attempts, live, previous), ([], BINARY, None))

    def test_controller_source_skips_download_but_keeps_checksum(self):
        for source, success in ((BINARY, True), (b"wrong controller bytes", False)):
            r, attempts, live, previous = self.run_case(None, None, controller=source)
            self.assertEqual(r.returncode == 0, success, r.stdout + r.stderr)
            self.assertEqual(attempts, [])
            self.assertEqual(live, BINARY if success else OLD)
            self.assertEqual(previous, OLD if success else None)

    def test_check_mode_preserves_live_file(self):
        for first in (BINARY, None):
            r, _, live, previous = self.run_case(first, BINARY, check=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((live, previous), (OLD, None))


if __name__ == "__main__":
    unittest.main()
