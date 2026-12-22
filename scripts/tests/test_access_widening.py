#!/usr/bin/env python3
"""Tests for scripts/host/access-widening.py: a change to the host layer that
adds access is named, one that does not is silent, and an unreadable one is
never taken for silent. Run: python3 scripts/tests/test_access_widening.py"""
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../host/access-widening.py")
TASKS = "ansible/roles/x/tasks/main.yml"
DEFAULTS = "ansible/roles/deploy-user/defaults/main.yml"


class AccessWidening(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.git("init", "-q")

    def tearDown(self):
        self.dir.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.dir.name, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for path, content in files.items():
            full = os.path.join(self.dir.name, path)
            if content is None:
                os.remove(full)
                continue
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(content)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def judge(self, before, after):
        old, new = self.commit(before), self.commit(after)
        run = subprocess.run([sys.executable, "-I", SCRIPT, "--git-dir", os.path.join(self.dir.name, ".git"), old, new],
                             capture_output=True, text=True)
        return run.returncode, run.stdout

    def adds(self, words, before, after):
        code, out = self.judge(before, after)
        self.assertEqual(code, 1, out)
        self.assertIn(words, out)

    def silent(self, before, after):
        self.assertEqual(self.judge(before, after), (0, ""))

    def test_tasks_that_grant_access(self):
        for task in ("ansible.builtin.user:\n    name: eve\n    shell: /bin/bash",
                     "user:\n    name: deploy\n    groups: docker\n    append: true",
                     "ansible.builtin.group:\n    name: wheel",
                     "ansible.posix.authorized_key:\n    user: admin\n    key: k",
                     "ansible.builtin.copy:\n    dest: /etc/sudoers.d/eve\n    content: x",
                     "ansible.builtin.command: usermod -aG docker eve",
                     "ansible.builtin.copy:\n    dest: /etc/ssh/allowed_signers\n    content: x",
                     "ansible.builtin.copy:\n    dest: /etc/polkit-1/rules.d/x.rules\n    content: x"):
            with self.subTest(task=task):
                self.adds("the task 'Grant' is new or changed", {TASKS: "---\n"}, {TASKS: f"---\n- name: Grant\n  {task}\n"})

    def test_a_grant_in_a_block_a_playbook_or_a_new_role(self):
        grant = "ansible.builtin.command: gpasswd -a eve sudo"
        self.adds("'Grant'", {TASKS: "---\n"}, {TASKS: f"---\n- when: a\n  block:\n    - name: Grant\n      {grant}\n"})
        self.adds("'Grant'", {TASKS: "---\n"}, {"ansible/site-new.yml": f"---\n- hosts: all\n  tasks:\n    - name: Grant\n      {grant}\n"})
        self.adds("'Grant'", {TASKS: "---\n"}, {"ansible/roles/new/handlers/main.yml": f"---\n- name: Grant\n  {grant}\n"})

    def test_a_grant_whose_condition_widens(self):
        task = "---\n- when: %s\n  block:\n    - name: Grant\n      user:\n        name: deploy\n        groups: docker\n"
        self.adds("'Grant'", {TASKS: task % "a and b"}, {TASKS: task % "a"})

    def test_taking_access_away(self):
        away = "---\n- name: Take\n  user:\n    name: eve\n    state: absent\n"
        self.silent({TASKS: "---\n"}, {TASKS: away})
        self.adds("which takes access away, is removed", {TASKS: away}, {TASKS: "---\n"})
        self.silent({TASKS: "---\n- name: G\n  group:\n    name: g\n"}, {TASKS: "---\n"})

    def test_a_check_on_an_access_setting(self):
        check = "---\n- name: Refuse it\n  ansible.builtin.fail:\n    msg: no\n  when: not deploy_verify_signature\n"
        self.adds("the check 'Refuse it' is removed or changed", {TASKS: check}, {TASKS: "---\n"})
        self.silent({TASKS: "---\n"}, {TASKS: check})

    def test_settings(self):
        for name, old, new in (("deploy_restricted_mode", "true", "false"), ("deploy_allowed_signers", "[a]", "[a, b]"),
                               ("deploy_user_groups", "[]", "[docker]"), ("ssh_permit_root_login", "'no'", "'yes'"),
                               ("firewall_allowed_tcp", "[80]", "[80, 22]")):
            with self.subTest(name=name):
                self.adds(f"{name} has a new value", {DEFAULTS: f"{name}: {old}\n"}, {DEFAULTS: f"{name}: {new}\n"})
        self.silent({DEFAULTS: "deploy_allowed_signers: [a, b]\n"}, {DEFAULTS: "deploy_allowed_signers: [a]\n"})
        self.silent({DEFAULTS: "deploy_probe_timeout: 1\n"}, {DEFAULTS: "deploy_probe_timeout: 2\n"})

    def test_templates_and_scripts(self):
        sudoers = "ansible/roles/deploy-user/templates/sudoers-deploy.j2"
        self.adds("which grants access, changed", {sudoers: "a\n"}, {sudoers: "a\nb\n"})
        self.silent({sudoers: "# old\na\n"}, {sudoers: "# new\n\na\n"})
        tool = "ansible/roles/x/files/tool"
        self.adds("changes an account", {tool: "#!/bin/bash\n"}, {tool: "#!/bin/bash\nuseradd eve\n"})
        self.silent({tool: "#!/bin/bash\n"}, {tool: "#!/bin/bash\necho hello\n"})

    def test_the_rules_themselves(self):
        for path in ("scripts/server/inventory-widening.py", "scripts/host/access-widening.py"):
            with self.subTest(path=path):
                self.adds("which decides what counts as new access", {path: "a\n"}, {path: "b\n"})

    def test_ordinary_changes_are_silent(self):
        self.silent({TASKS: "---\n"}, {TASKS: "---\n- name: Install a tool\n  ansible.builtin.copy:\n    src: tool\n    dest: /usr/local/bin/tool\n"})
        self.silent({TASKS: "---\n"}, {TASKS: "---\n- name: A service account\n  user:\n    name: svc\n    shell: /usr/sbin/nologin\n    system: true\n"})
        self.silent({TASKS: "---\n- name: Old\n  user:\n    name: a\n"}, {TASKS: "---\n- name: New name\n  user:\n    name: a\n"})
        self.silent({"docs/a.md": "x\n"}, {"docs/a.md": "useradd eve\n"})

    def test_a_service_account_that_joins_a_group_is_not_ordinary(self):
        self.adds("'Svc'", {TASKS: "---\n"}, {TASKS: "---\n- name: Svc\n  user:\n    name: svc\n    shell: /usr/sbin/nologin\n    groups: docker\n"})

    def test_what_cannot_be_read_is_never_silent(self):
        self.assertEqual(self.judge({TASKS: "---\n"}, {TASKS: "a: [\n"})[0], 2)
        for args in (["--git-dir", os.path.join(self.dir.name, ".git"), "HEAD", "0" * 40], ["HEAD"], ["--output=x", "HEAD"]):
            run = subprocess.run([sys.executable, "-I", SCRIPT, *args], cwd=self.dir.name, capture_output=True, text=True)
            self.assertEqual(run.returncode, 2, args)

    def test_ansible_tags_are_read_as_data(self):
        self.silent({TASKS: "---\n"}, {TASKS: "---\n- name: V\n  debug:\n    msg: !unsafe '{{ x }}'\n"})


if __name__ == "__main__":
    unittest.main()
