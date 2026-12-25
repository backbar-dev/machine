"""A release stays as its manifest lists it: no program that Machine runs from
one writes Python bytecode into it.

    python3 scripts/tests/test_release_bytecode.py

`python3 -I` ignores PYTHONDONTWRITEBYTECODE, so the caller's environment is not
enough. Every script that imports a file beside it turns the cache files off
itself, before the import, and so stays right whatever starts it. Two are then
run as root runs them, on a copy of the tree.
"""
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLACES = ("docker", "scripts/server", "scripts/host", "ansible/files")
IMPORTS = re.compile(r"\.exec_module\(|\.load_module\(|SourceFileLoader\(|\bsys\.path\.(insert|append)\(|^from aws_setup_common\b", re.M)
OFF = re.compile(r"^sys\.dont_write_bytecode = True\b", re.M)


def is_python(path):
    if path.suffix == ".py":
        return True
    if path.suffix or not path.is_file():
        return False
    with path.open("rb") as f:
        return b"python3" in f.readline()


def importers():
    for place in PLACES:
        for path in sorted((ROOT / place).rglob("*")):
            if "tests" in path.parts or path.name.startswith("test_") or not is_python(path):
                continue
            text = path.read_text(encoding="utf-8")
            if IMPORTS.search(text):
                yield path, text


class Bytecode(unittest.TestCase):
    def test_every_importer_turns_it_off(self):
        found = list(importers())
        self.assertIn(ROOT / "scripts/server/check-app-declarations.py", [p for p, _ in found])
        for path, text in found:
            with self.subTest(path=str(path.relative_to(ROOT))):
                off, first = OFF.search(text), IMPORTS.search(text)
                self.assertTrue(off, "it imports a file beside it, and does not set sys.dont_write_bytecode = True")
                self.assertLess(off.start(), first.start(), "it sets sys.dont_write_bytecode after the import")

    def test_the_checks_leave_the_tree_as_it_was(self):
        with tempfile.TemporaryDirectory() as d:
            release = Path(d) / "release"
            tree = release / "scaffold"
            for place in ("docker", "scripts/server", "spec"):
                shutil.copytree(ROOT / place, tree / place, ignore=shutil.ignore_patterns("__pycache__"))
            app = release / "apps" / "files"
            app.mkdir(parents=True)
            (app / "backbar.yaml").write_text("backbar: 1\n")
            (release / "docker-compose.yml").write_text("services: {}\n")
            for args in (["scripts/server/check-app-declarations.py", "--root", str(release), "--labels", "local",
                          "--holds", str(Path(d) / "holds")],
                         ["docker/render-egress.py", "--verify", str(release)]):
                subprocess.run([sys.executable, "-I", str(tree / args[0]), *args[1:]], input="{}", text=True,
                               capture_output=True, cwd=release, check=False, timeout=120)
                self.assertEqual([str(p.relative_to(release)) for p in release.rglob("__pycache__")], [], args[0])


if __name__ == "__main__":
    unittest.main()
