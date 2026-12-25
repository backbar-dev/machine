#!/usr/bin/env python3
"""Tests for the Ansible collections that Machine carries: the installer, the
script that moves a pin, and the invariant that ties archives to pins."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FOLDER = "ansible/roles/host-apply/files/collections"
DEFAULTS = "ansible/roles/host-apply/defaults/main.yml"
POSIX = "ansible-posix"


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def archive(name, version, licence="COPYING"):
    namespace, short = name.split(".")
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        info = {"namespace": namespace, "name": short, "version": version, "license": [], "dependencies": {}}
        for path, text in (("MANIFEST.json", json.dumps({"collection_info": info})), (licence, "fictional")):
            entry = tarfile.TarInfo(path)
            entry.size = len(text)
            tar.addfile(entry, io.BytesIO(text.encode()))
    return out.getvalue()


class Collections(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "machine"
        files = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                               check=True, capture_output=True, text=True).stdout.split("\0")
        for name in filter(None, files):
            if (ROOT / name).is_file():
                (self.root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / name, self.root / name)
        self.folder = self.root / FOLDER
        self.posix, = self.folder.glob(f"{POSIX}-*.tar.gz")
        self.bin = Path(tmp.name) / "bin"
        self.bin.mkdir()
        self.calls = Path(tmp.name) / "calls"
        stub = self.bin / "ansible-galaxy"
        stub.write_text(f'#!/bin/sh\necho "$@" >>{self.calls}\n')
        stub.chmod(0o755)

    def install(self, *args):
        return subprocess.run([sys.executable, "-I", self.root / "scripts/install-collections.py", *args],
                              env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"},
                              capture_output=True, text=True)

    def invariants(self):
        return subprocess.run([sys.executable, self.root / "scripts/check-scaffold-invariants.py"],
                              capture_output=True, text=True)

    def test_install_uses_only_the_archives(self):
        for args, count in (([], 4), (["--molecule"], 6)):
            self.calls.unlink(missing_ok=True)
            result = self.install(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            call, = self.calls.read_text().splitlines()
            self.assertIn("--offline --no-deps", call)
            self.assertEqual(len(re.findall(r"\.tar\.gz", call)), count)

    def test_a_wrong_or_missing_archive_stops_the_install(self):
        data = self.posix.read_bytes()
        self.posix.write_bytes(data[:-1] + bytes([data[-1] ^ 0xFF]))
        for says in ("does not match its checksum", "cannot be read"):
            result = self.install()
            self.assertEqual(result.returncode, 1)
            self.assertIn(says, result.stderr)
            self.assertIn("nothing was installed", " ".join(result.stderr.split()))
            self.assertFalse(self.calls.exists())
            self.posix.unlink(missing_ok=True)

    def test_the_invariant_ties_each_archive_to_its_pins(self):
        self.assertEqual(self.invariants().returncode, 0, self.invariants().stdout)
        saved = {p: (self.root / p).read_bytes() for p in (DEFAULTS, "ansible/requirements.yml", f"{FOLDER}/SHA256SUMS")}
        good = hashlib.sha256(self.posix.read_bytes()).hexdigest()
        data = self.posix.read_bytes()

        def edit(path, old, new):
            text = (self.root / path).read_text()
            self.assertIn(old, text)
            (self.root / path).write_text(text.replace(old, new))

        cases = {
            "an archive that changed": lambda: self.posix.write_bytes(data + b"x"),
            "a missing archive": self.posix.unlink,
            "an unlisted archive": lambda: (self.folder / "a-b-1.0.0.tar.gz").write_bytes(b"x"),
            "another checksum in SHA256SUMS": lambda: edit(f"{FOLDER}/SHA256SUMS", good, "0" * 64),
            "another checksum in the role": lambda: edit(DEFAULTS, good, "0" * 64),
            "another version in the requirements": lambda: edit("ansible/requirements.yml", '"2.2.2"', '"2.2.1"'),
        }
        for name, change in cases.items():
            with self.subTest(name):
                change()
                result = self.invariants()
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Traceback", result.stderr)
                for path, content in saved.items():
                    (self.root / path).write_bytes(content)
                self.posix.write_bytes(data)
                (self.folder / "a-b-1.0.0.tar.gz").unlink(missing_ok=True)

    def test_moving_a_pin_changes_the_archive_and_every_pin(self):
        move = load("move-collection-pin").move
        old = hashlib.sha256(self.posix.read_bytes()).hexdigest()
        for name in ("ansible.posix", "community.docker"):
            data, out = archive(name, "99.0.0"), io.StringIO()
            with contextlib.redirect_stdout(out):
                move(self.root, name, "99.0.0", data)
            self.assertIn(hashlib.sha256(data).hexdigest(), out.getvalue())
            if name == "ansible.posix":
                self.assertIn(old, out.getvalue())
        self.assertFalse(self.posix.exists())
        self.assertEqual(self.invariants().returncode, 0, self.invariants().stdout)
        self.assertEqual(self.install("--molecule").returncode, 0)
        for wrong in (archive("ansible.posix", "98.0.0"), archive("ansible.posix", "99.1.0", licence="README")):
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
                move(self.root, "ansible.posix", "99.1.0", wrong)
        self.assertTrue((self.folder / f"{POSIX}-99.0.0.tar.gz").exists())

    def test_an_older_version_is_named_as_older(self):
        move, out = load("move-collection-pin").move, io.StringIO()
        with contextlib.redirect_stdout(out):
            move(self.root, "ansible.posix", "10.0.0", archive("ansible.posix", "10.0.0"))
            self.assertNotIn("older", out.getvalue())
            move(self.root, "ansible.posix", "9.0.0", archive("ansible.posix", "9.0.0"))
        self.assertIn("Version 9.0.0 is older than the pinned 10.0.0.", out.getvalue())

    def test_a_download_must_have_the_checksum_that_galaxy_publishes(self):
        module = load("move-collection-pin")
        data = archive("ansible.posix", "99.0.0")

        def galaxy(sha):
            answer = json.dumps({"artifact": {"sha256": sha}}).encode()
            return lambda url, timeout: io.BytesIO(answer if "/versions/99.0.0/" in url else data)
        self.assertEqual(module.fetch("ansible.posix", "99.0.0", galaxy(hashlib.sha256(data).hexdigest())), data)
        with self.assertRaisesRegex(SystemExit, "does not have the checksum that Galaxy publishes"):
            module.fetch("ansible.posix", "99.0.0", galaxy("0" * 64))

    def test_an_unknown_name_or_version_is_answered_plainly(self):
        module = load("move-collection-pin")

        def answers(error):
            def get(url, timeout):
                raise error
            return get
        for error, says in ((urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO()), "Galaxy has no version 9.9.9 of ansible.posix"),
                            (urllib.error.HTTPError("u", 503, "Busy", {}, io.BytesIO()), "status 503"),
                            (urllib.error.URLError("no route"), "could not be reached")):
            with self.assertRaisesRegex(SystemExit, says):
                module.fetch("ansible.posix", "9.9.9", answers(error))
            if isinstance(error, urllib.error.HTTPError):
                error.close()
        with self.assertRaisesRegex(SystemExit, "a.b is not one of the collections"):
            module.pinned(self.root, "a.b")

    def test_nothing_installs_from_galaxy(self):
        # Only the script that moves a pin may name Galaxy's address, and CI,
        # which blocks it.
        allowed = {"scripts/move-collection-pin.py", "scripts/tests/test_collections.py", f"{FOLDER}/README.md",
                   ".github/workflows/ci.yml", ".github/workflows/compliance-audits.yml"}
        for path in self.root.rglob("*"):
            name = str(path.relative_to(self.root))
            if not path.is_file() or name in allowed or name.startswith("upgrading.d/") or path.suffix == ".gz":
                continue
            text = path.read_bytes()
            self.assertNotIn(b"galaxy.ansible.com", text, name)
            self.assertNotRegex(text, rb"ansible-galaxy collection install", name)


if __name__ == "__main__":
    unittest.main()
