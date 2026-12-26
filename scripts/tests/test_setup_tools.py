#!/usr/bin/env python3
"""Every program that setting up a server needs on a person's computer is one
that new-server checks for before a server is bought.

The programs come from the code. The test starts at new-server, follows each
script that a script names, and takes from every one of them the programs that
Python starts (run_cmd, subprocess, shutil.which) and that a shell script asks
for (command -v, require_cmd)."""
import ast
import importlib.machinery
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True

# On every macOS and Ubuntu computer.
SYSTEM = {"bash", "sh", "python3", "ps", "mktemp", "base64", "awk", "sed", "date", "tar"}
# Used only where it exists, with something else in its place otherwise.
OPTIONAL = {
    "caffeinate": "keeps a Mac awake", "systemd-inhibit": "keeps a Linux computer awake", "security": "macOS's keychain",
    "brew": "installs the tools on macOS", "dig": "a fallback for a DNS lookup", "docker": "Compose's other form",
    "zstd": "or the rebuilt server's, over SSH", "sha256sum": "or shasum", "shasum": "or sha256sum",
    "ssh-add": "part of openssh", "scp": "part of openssh", "ansible-inventory": "part of ansible", "ansible-config": "part of ansible",
}

# Called on the server, through SSH.
ON_THE_SERVER = {"cloud-init", "setpriv", "ip6tables-save", "vps-notify"}
# check-tls-pq.sh, which a person runs apart from the setup.
NOT_IN_THE_SETUP = {"go"}


def load():
    os.environ.setdefault("SERVER_ROOT", tempfile.gettempdir())
    loader = importlib.machinery.SourceFileLoader("new_server_tools", str(HERE / "scripts/server/new-server"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("new_server_tools", loader))
    loader.exec_module(module)
    return module


def run_as_module(path):
    names = {"__file__": str(HERE / path), "__name__": "under_test"}
    exec(compile((HERE / path).read_text(), path, "exec"), names)
    return names


def is_python(path):
    return path.suffix == ".py" or path.read_bytes().startswith(b"#!/usr/bin/env python3")


def reached():
    """new-server, and every script that it or another reached script names."""
    known = {p.name: p for d in ("scripts", "scripts/server", "scripts/server/lib", "docker") for p in sorted((HERE / d).iterdir())
             if p.is_file() and (p.suffix in (".sh", ".py") or p.name == "new-server")}
    todo, seen = ["new-server"], {}
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen[name] = known[name]
        code = "\n".join(ln for ln in known[name].read_text().splitlines() if not ln.lstrip().startswith("#"))
        todo += [n for n in known if n not in seen and re.search(rf"(?<![\w.-]){re.escape(n)}(?![\w-])", code)]
    return seen


def python_programs(path):
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        called, first = ast.unparse(node.func), node.args[0]
        if isinstance(first, ast.List) and first.elts and re.search(r"(^|\.)(run|run_cmd|Popen|check_output|check_call)$", called):
            first = first.elts[0]
        elif not called.endswith("which"):
            continue
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            found.add(first.value)
    return found


def shell_programs(path):
    asked = set()
    for ln in re.sub(r"\\\n", " ", path.read_text()).splitlines():
        if not ln.lstrip().startswith("#"):
            asked |= set(re.findall(r"command -v ([a-z][\w.-]*)", ln))
            for words in re.findall(r"require_cmd ([a-z][\w. -]*)", ln):
                asked |= set(words.split())
    return asked


class SetupTools(unittest.TestCase):
    def test_every_program_that_the_setup_calls_is_checked_for(self):
        listed = {t[0] for t in load().LAPTOP_TOOLS}
        scripts, missing = reached(), {}
        for name in ("provision.sh", "setup.sh", "heartbeat-setup.py", "render-caddy-routes.sh", "check-restore-guard.py", "preflight.sh"):
            self.assertIn(name, scripts)
        for name, path in sorted(scripts.items()):
            more = (python_programs if is_python(path) else shell_programs)(path) - listed - SYSTEM - set(OPTIONAL) - ON_THE_SERVER - NOT_IN_THE_SETUP
            if more:
                missing[name] = sorted(more)
        self.assertEqual(missing, {}, "LAPTOP_TOOLS in new-server does not name these programs")

    def test_the_linux_command_brings_what_the_list_names(self):
        module = load()
        text = " ".join(module.STRINGS["setup"]["linux_commands"]) + " " + module.STRINGS["setup"]["linux_release"]
        packages = {"ssh": "openssh-client", "ssh-keygen": "openssh-client", "ssh-keyscan": "openssh-client",
                    "age-keygen": "age", "ansible-playbook": "ansible", "ansible-galaxy": "ansible", "aws": "AWS CLI",
                    "htpasswd": "apache2-utils"}
        for tool in {t[0] for t in module.LAPTOP_TOOLS} - {"docker-compose"}:  # setup-laptop installs that one itself
            self.assertRegex(text, rf"\b{re.escape(packages.get(tool, tool))}\b")

    def test_the_shim_says_what_to_install_when_python_is_missing_or_too_old(self):
        shim = (HERE / "server-files/scripts/new-server").read_text()
        needed = re.search(r"^NEEDED=(3\.\d+)$", shim, re.M).group(1)
        minor = int(needed[2:])
        self.assertIn(f"Python {needed} or later", " ".join(load().STRINGS["guide"]["steps"][0]["text"]))
        self.assertIn(f"Python {needed} or later", (HERE / "docs/01-prerequisites.md").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            repo, tools = Path(tmp) / "a server", Path(tmp) / "tools"
            (repo / "scripts").mkdir(parents=True)
            (repo / "scripts/new-server").write_text(shim)
            tools.mkdir()
            (tools / "dirname").symlink_to(shutil.which("dirname"))

            def program(name, body):
                (tools / name).write_text("#!/bin/sh\n" + body)
                (tools / name).chmod(0o755)

            def run(system):
                program("uname", f"echo {system}\n")
                return subprocess.run([shutil.which("bash"), str(repo / "scripts/new-server"), "run", "two words"],
                                      env={"PATH": str(tools)}, capture_output=True, text=True)

            missing = f"new-server needs Python {needed} or later, but python3 does not run on this computer."
            for system, command in (("Darwin", "brew install python"), ("Linux", "sudo apt-get install -y python3")):
                got = run(system)
                self.assertEqual((got.returncode, got.stdout), (3, ""))
                self.assertIn(missing, got.stderr)
                self.assertIn(command, got.stderr)
                self.assertEqual(len(got.stderr.splitlines()), 3, got.stderr)
            # What macOS puts in the place of python3 without the developer tools.
            program("python3", "echo 'xcode-select: note: No developer tools were found' >&2; exit 1\n")
            self.assertIn(missing, run("Darwin").stderr)
            for version, accepted in ((f"3.{minor - 1}.20", False), ("2.7.18", False), (f"{needed}.0", True), ("3.14.5", True), ("4.0.0", True)):
                program("python3", f'[ "$1" != -c ] || {{ echo {version}; exit; }}\nprintf "%s|" "$@"\n')
                got = run("Linux")
                if accepted:
                    self.assertEqual((got.returncode, got.stderr), (0, ""))
                    self.assertEqual(got.stdout, f"{(repo / 'scaffold/scripts/server/new-server').resolve()}|run|two words|".replace(str(repo.resolve()), str(repo)))
                else:
                    self.assertEqual((got.returncode, got.stdout), (3, ""))
                    self.assertIn(f"but python3 on this computer is version {version}.", got.stderr)

    def test_a_compose_that_is_new_enough_is_found_without_docker(self):
        tool = run_as_module("docker/compose_tool.py")
        with tempfile.TemporaryDirectory() as tmp:
            def program(name, code, version=""):
                (Path(tmp) / name).write_text(f"#!/bin/sh\necho {version}\nexit {code}\n")
                (Path(tmp) / name).chmod(0o755)

            def find():
                return tool["find"]({"PATH": tmp})
            self.assertEqual(find(), (None, ""))
            program("docker", 1)  # Docker's client without the Compose plugin
            self.assertEqual(find(), (None, ""))
            for old in ("1.29.2", "2.40.3+ds1-0ubuntu1~24.04.1", "v2.24.0"):
                program("docker", 0, f"'{old}'")
                self.assertIsNone(find()[0])
                self.assertIn(f"Docker Compose {find()[1]} is installed on this computer, and version 5.0.0 or later is needed", tool["problem"](find()[1]))
            program("docker-compose", 0, "5.8.1")
            self.assertEqual(find(), (["docker-compose"], "5.8.1"))
            program("docker", 0, "v5.0.0")
            self.assertEqual(find(), (["docker", "compose"], "5.0.0"))

    def test_the_pinned_compose_is_installed_only_with_its_own_checksum(self):
        tools = run_as_module("scripts/host-tools.py")
        with tempfile.TemporaryDirectory() as tmp:
            asked = []
            with self.assertRaisesRegex(tools["Refused"], "not the pinned"):
                tools["install_compose"](tmp, get=lambda url: asked.append(url) or b"something else")
            self.assertEqual(os.listdir(tmp), [])
            self.assertRegex(asked[0], r"^https://github\.com/docker/compose/releases/download/v[\d.]+/docker-compose-linux-(x86_64|aarch64)$")

    def test_the_recovery_key_is_made_where_a_restart_keeps_it(self):
        line = 'dir="$(mktemp -d ${RECOVERY_KEY_DIR:+"$RECOVERY_KEY_DIR/recovery.XXXXXX"})"'
        self.assertIn(line, (HERE / "scripts/server/setup.sh").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            got = subprocess.run(["bash", "-c", line + '; echo "$dir"'], env={**os.environ, "RECOVERY_KEY_DIR": tmp},
                                 capture_output=True, text=True, check=True).stdout
            self.assertTrue(got.startswith(tmp + "/recovery."), got)


if __name__ == "__main__":
    unittest.main()
