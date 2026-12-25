#!/usr/bin/env python3
"""What the real Ansible loads from beside a server's inventory, and that both
guards hold: check-inventory.sh refuses each place, and the copy of the
inventory that vps-host-apply gives the play has nothing beside it. Needs
ansible-playbook. Run: python3 scripts/tests/test_unjudged_host_settings.py"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
HOST_APPLY = os.path.join(ROOT, "ansible/roles/host-apply/files/vps-host-apply")
SECURE = "restricted=True admin=GOOD"
LOADED = {
    "host_vars/myserver.yml": "deploy_admin_public_key: OTHER\n",
    "host_vars/myserver.json": '{"deploy_admin_public_key": "OTHER"}\n',
    "host_vars/myserver": "deploy_admin_public_key: OTHER\n",
    "host_vars/myserver/deep/x": "deploy_admin_public_key: OTHER\n",
    "group_vars/all.yml": "deploy_restricted_mode: false\n",
    "group_vars/all/x.yaml": "deploy_restricted_mode: false\n",
    "group_vars/servers": "deploy_restricted_mode: false\n",
}


class UnjudgedSettings(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.write("ansible/inventory.yml", "all:\n  children:\n    servers:\n      hosts:\n"
                   "        myserver: {ansible_host: h, deploy_admin_public_key: GOOD}\n")
        self.write("scaffold/ansible/group_vars/all.yml", "from_scaffold: kept\n")
        self.write("scaffold/ansible/play.yml", "- hosts: all\n  gather_facts: false\n  tasks:\n    - ansible.builtin.debug:\n"
                   "        msg: \"restricted={{ deploy_restricted_mode | default(true) }} admin={{ deploy_admin_public_key }}"
                   " scaffold={{ from_scaffold }}\"\n")

    def write(self, rel, text):
        path = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def play(self, inventory, **extra):
        env = dict(os.environ, **extra, ANSIBLE_CONFIG=os.path.join(ROOT, "ansible/ansible.cfg"), ANSIBLE_NOCOLOR="1")
        out = subprocess.run(["ansible-playbook", "-i", inventory, "-l", "myserver", "-c", "local",
                              os.path.join(self.d, "scaffold/ansible/play.yml")], cwd=self.d, env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("scaffold=kept", out.stdout)  # the scaffold's own group_vars still load
        return re.search(r"restricted=\w+ admin=\w+", out.stdout).group(0)

    def play_as_host_apply(self):
        """Run the lines of vps-host-apply that make the play's inventory, then the play."""
        with open(HOST_APPLY, encoding="utf-8") as f:
            text = f.read()
        copy = [line for line in text.splitlines() if re.match(r'install .*"\$workdir/inventory', line) or '"$workdir/inventory"' in line]
        used = re.search(r'^ +-i "([^"]+)" -l', text, re.M).group(1)
        work = os.path.join(self.d, "work")
        path = subprocess.run(["bash", "-euc", "\n".join(copy) + f'\nprintf %s "{used}"'], check=True, capture_output=True, text=True,
                              env=dict(os.environ, workdir=work, release=self.d)).stdout
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        enabled = re.search(r"--setenv=(ANSIBLE_INVENTORY_ENABLED)=(\S+)", text)
        return self.play(path, **{enabled.group(1): enabled.group(2)})

    def test_an_ordinary_server(self):
        self.assertEqual(self.play(os.path.join(self.d, "ansible/inventory.yml")), SECURE)
        self.assertEqual(self.play_as_host_apply(), SECURE)

    def assert_guarded(self, name):
        self.assertNotEqual(self.play(os.path.join(self.d, "ansible/inventory.yml")), SECURE, "Ansible no longer loads this place")
        self.assertEqual(self.play_as_host_apply(), SECURE)
        check = subprocess.run(["bash", os.path.join(ROOT, "scripts/server/check-inventory.sh")], capture_output=True, text=True,
                               env=dict(os.environ, SERVER_ROOT=self.d))
        self.assertEqual(check.returncode, 3, check.stderr)
        self.assertIn(name, check.stderr)

    def test_each_place_ansible_loads(self):
        for rel, text in LOADED.items():
            with self.subTest(rel):
                self.write("ansible/" + rel, text)
                self.assert_guarded("ansible/" + rel)
                shutil.rmtree(os.path.join(self.d, "ansible", rel.split("/")[0]))

    def test_the_exported_inventory_is_the_committed_one(self):
        """exported_is_committed, from vps-host-apply, against a real git archive."""
        with open(HOST_APPLY, encoding="utf-8") as f:
            text = f.read()
        parts = [re.search(r"^" + n + r"\(\) \{\n.*?^\}", text, re.S | re.M).group(0) for n in ("rgit", "exported_is_committed")]
        git = ["git", "-C", self.d, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]

        def commit():
            subprocess.run(git + ["add", "-A"], check=True)
            subprocess.run(git + ["commit", "-qm", "c"], check=True)
            return subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        def same(rev, path, released=""):
            work = tempfile.mkdtemp(dir=self.d)
            code = "\n".join(parts).replace("PATH=/usr/sbin:/usr/bin:/sbin:/bin", 'PATH="$PATH"') + '\nexported_is_committed "$@"'
            return subprocess.run(["bash", "-uo", "pipefail", "-c", code, "x", rev, path] + ([released] if released else []),
                                  env=dict(os.environ, workdir=work, REPO_GIT=os.path.join(self.d, ".git"))).returncode == 0

        inv = "ansible/inventory.yml"
        subprocess.run(git + ["init", "-q"], check=True)
        with open(os.path.join(self.d, inv), "a", encoding="utf-8") as f:
            f.write("# $Format:%H$\n")
        plain = commit()
        self.assertTrue(same(plain, inv))
        self.assertTrue(same(plain, inv, os.path.join(self.d, inv)))
        self.assertFalse(same(plain, inv, os.path.join(self.d, "scaffold/ansible/play.yml")))
        self.assertTrue(same(plain, "secrets/host/vars.env.sops", os.path.join(self.d, "absent")))
        self.assertFalse(same(plain, "secrets/host/vars.env.sops", os.path.join(self.d, inv)))
        self.assertFalse(same("0" * 40, inv))
        for rule in ("export-subst", "export-ignore"):
            self.write(".gitattributes", f"{inv} {rule}\n")
            self.assertFalse(same(commit(), inv), rule)

    def test_a_linked_folder(self):
        self.write("docs/v/all.yml", "deploy_restricted_mode: false\n")
        os.symlink("../docs/v", os.path.join(self.d, "ansible/group_vars"))
        self.assert_guarded("ansible/group_vars")


if __name__ == "__main__":
    unittest.main()
