#!/usr/bin/env python3
"""Tests for scripts/host/access-widening.py: a change to the host layer that
adds access is named, one that does not is silent, and an unreadable one is
never taken for silent. Run: python3 scripts/tests/test_access_widening.py"""
import copy
import json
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
                     "ansible.builtin.copy:\n    dest: /etc/polkit-1/rules.d/x.rules\n    content: x",
                     # The short names of the same modules.
                     "shell: usermod -aG docker deploy", "command: gpasswd -a deploy docker",
                     "copy:\n    dest: /etc/sudoers.d/eve\n    content: x",
                     # One task that takes from one account and gives to another.
                     "shell: gpasswd -d eve docker; usermod -aG docker deploy",
                     # sshd, the firewall and Docker's socket.
                     "copy:\n    dest: /etc/ssh/sshd_config.d/00-x.conf\n    content: x",
                     "lineinfile:\n    path: /tmp/x\n    line: PermitRootLogin yes",
                     "community.general.ufw:\n    rule: allow\n    port: '2375'",
                     "ufw:\n    state: disabled", "ufw:\n    rule: deny\n    port: '23'\n    delete: true",
                     "command: ufw allow 2375", "command: dockerd -H tcp://0.0.0.0:2375",
                     "file:\n    path: /var/run/docker.sock\n    mode: '0666'",
                     # Who may write a program that root runs.
                     "file:\n    path: /usr/local/sbin/vps-deploy\n    owner: deploy",
                     "copy:\n    src: x\n    dest: /usr/local/sbin/x\n    mode: '0775'",
                     "copy:\n    src: x\n    dest: /usr/local/sbin/x\n    mode: 0775",
                     "file:\n    path: /usr/local/sbin/x\n    mode: u=rwx,g+w",
                     # The same with a command.
                     "command: chown deploy /usr/local/sbin/x", "shell: chown -R deploy:root /usr/local/lib/vps-x",
                     "command: chown '{{ u }}' /usr/local/sbin/x", "command: chown --reference=/tmp/a /usr/local/sbin/x",
                     "command:\n    argv: [chown, deploy, /usr/local/sbin/x]", "command:\n    cmd: chmod g+w /usr/local/sbin/x",
                     "command: chmod 0666 /var/run/docker.sock", "shell: chmod -R 777 /usr/local/sbin",
                     "command: chmod '{{ m }}' /usr/local/sbin/x", "command: chmod --reference=/tmp/a /usr/local/sbin/x",
                     "shell: chown root /usr/local/sbin/x && chmod u=rwx,o+w /usr/local/sbin/x",
                     "command: install -o deploy x /usr/local/sbin/x", "command: /usr/bin/install -m 0755 -odeploy x /usr/local/sbin/x",
                     "shell: cd /tmp && install -Do '{{ u }}' x /usr/local/sbin/x", "command: install --owner=deploy x /usr/local/sbin/x",
                     "command: install -m 0775 x /usr/local/sbin/x", "command: install --mode g+w x /usr/local/sbin/x",
                     "command: install -m '{{ m }}' x /usr/local/sbin/x",
                     "command:\n    argv: [install, -o, deploy, x, /usr/local/sbin/x]",
                     # The older way to name a module.
                     "action: user name=eve groups=sudo", "local_action: ansible.builtin.group name=wheel",
                     "action:\n    module: ansible.builtin.user\n    name: eve", "local_action: ufw rule=allow port=2375",
                     "action: file path=/usr/local/sbin/x owner=deploy", "action: command chown deploy /usr/local/sbin/x",
                     "file:\n    path: '{{ item.p }}'\n    owner: '{{ item.owner }}'\n"
                     "  loop:\n    - {p: /usr/local/sbin/x, owner: deploy}"):
            with self.subTest(task=task):
                self.adds("the task 'Grant' is new or changed", {TASKS: "---\n"}, {TASKS: f"---\n- name: Grant\n  {task}\n"})

    def test_a_task_needs_no_name(self):
        self.adds("the task 'an unnamed task'", {TASKS: "---\n"}, {TASKS: "---\n- user:\n    name: eve\n    groups: sudo\n"})
        self.adds("the task 'an unnamed task'", {TASKS: "---\n"},
                  {"ansible/site-new.yml": "---\n- hosts: all\n  tasks:\n    - user:\n        name: eve\n        groups: sudo\n"})

    def test_a_refusal_in_the_firewall(self):
        deny = "---\n- name: Deny\n  ufw:\n    rule: deny\n    port: '23'\n"
        self.silent({TASKS: "---\n"}, {TASKS: deny})
        self.adds("which refuses traffic, is removed", {TASKS: deny}, {TASKS: "---\n"})

    def test_a_grant_in_a_block_a_playbook_or_a_new_role(self):
        grant = "ansible.builtin.command: gpasswd -a eve sudo"
        self.adds("'Grant'", {TASKS: "---\n"}, {TASKS: f"---\n- when: a\n  block:\n    - name: Grant\n      {grant}\n"})
        self.adds("'Grant'", {TASKS: "---\n"}, {"ansible/site-new.yml": f"---\n- hosts: all\n  tasks:\n    - name: Grant\n      {grant}\n"})
        self.adds("'Grant'", {TASKS: "---\n"}, {"ansible/roles/new/handlers/main.yml": f"---\n- name: Grant\n  {grant}\n"})

    def test_an_ordinary_change_beside_a_grant_in_a_playbook(self):
        play = ("---\n- hosts: all\n  tasks:\n    - name: Grant\n      user:\n        name: eve\n"
                "    - name: Ordinary\n      command: usermod --help\n    - debug:\n        msg: %s\n")
        self.silent({"ansible/site-new.yml": play % "a"}, {"ansible/site-new.yml": play % "b"})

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
        self.silent({DEFAULTS: "deploy_stack_exceptions: {a: [x, y], b: [z]}\n"}, {DEFAULTS: "deploy_stack_exceptions: {a: [x]}\n"})
        for name, old, new in (("firewall_default_outgoing_policy", "deny", "allow"), ("docker_firewall_enabled", "true", "false"),
                               ("firewall_container_to_host_tcp_ports", "['80']", "['80', '22']"),
                               ("docker_firewall_bridge_interfaces", "[docker0, br+]", "[docker0]"),
                               ("sshd_custom_options", "[a, b]", "[a]"), ("ssh_allow_users", "[a]", "[]")):
            with self.subTest(name=name):
                self.adds(f"{name} has a new value", {DEFAULTS: f"{name}: {old}\n"}, {DEFAULTS: f"{name}: {new}\n"})
        # The names that devsec's ssh_hardening role reads, where Machine sets none.
        for name, old, new in (("ssh_gssapi_support", "false", "true"), ("ssh_gssapi_delegation", "false", "true"),
                               ("ssh_server_password_login", "false", "true"), ("ssh_challengeresponseauthentication", "false", "true"),
                               ("ssh_pubkey_authentication", "true", "false"), ("sshd_authenticationmethods", "publickey", "any"),
                               ("ssh_use_pam", "true", "false"), ("sshd_strict_modes", "true", "false"),
                               ("ssh_server_match_user", "false", "[{user: eve, rules: ['PasswordAuthentication yes']}]"),
                               ("ssh_server_match_group", "false", "[a]"), ("ssh_server_match_address", "false", "[a]"),
                               ("ssh_server_match_local_port", "false", "[a]"), ("ssh_server_permit_environment_vars", "'no'", "'yes'"),
                               ("ssh_server_revoked_keys", "[a]", "[]"), ("ssh_hardening_enabled", "true", "false"),
                               ("ssh_server_hardening", "true", "false"), ("ssh_gateway_ports", "false", "true"),
                               ("ssh_listen_to", "[10.0.0.1]", "[0.0.0.0]"), ("ssh_server_ports", "['22']", "['22', '2222']"),
                               ("ssh_server_config_file", "/etc/ssh/sshd_config", "/tmp/x"), ("os_security_users_allow", "[]", "[change_user]")):
            with self.subTest(name=name):
                self.adds(f"{name} is set", {DEFAULTS: "a: 1\n"}, {DEFAULTS: f"a: 1\n{name}: {new}\n"})
                self.adds(f"{name} has a new value", {DEFAULTS: f"{name}: {old}\n"}, {DEFAULTS: f"{name}: {new}\n"})
        for name, old, new in (("ssh_banner", "true", "false"), ("ssh_max_sessions", "2", "3"), ("ssh_client_password_login", "false", "true")):
            self.silent({DEFAULTS: f"{name}: {old}\n"}, {DEFAULTS: f"{name}: {new}\n"})
        # The other forms in which Ansible reads a setting.
        for path in ("ansible/group_vars/all", "ansible/group_vars/all/ssh", "ansible/host_vars/box.example.test",
                     "ansible/roles/x/defaults/main", "ansible/roles/x/vars/main/ssh", "ansible/roles/x/vars/main.json"):
            with self.subTest(path=path):
                old, new = ('{"ssh_use_pam": %s}\n' % v for v in ("true", "false"))
                self.adds(f"ssh_use_pam is set in {path}", {path: "{}\n"}, {path: new})
                self.adds(f"ssh_use_pam has a new value in {path}", {path: old}, {path: new})
                self.silent({path: old}, {path: old + "\n"})
                self.git("rm", "-rq", path)
        for path, content in (("ansible/group_vars/all", "a: [\n"), ("ansible/roles/x/vars/main.json", "a: 1\n")):
            self.assertEqual(self.judge({}, {path: content})[0], 2, path)
            self.git("rm", "-rq", path)
        for path in ("ansible/group_vars/README.md", "ansible/group_vars/README", "ansible/host_vars/README.md",
                     "ansible/group_vars/all/README.md", "ansible/group_vars/all/ssh~", "ansible/host_vars/.x.swp",
                     "ansible/roles/x/templates/daemon.json"):
            self.silent({}, {path: "Notes: `a: [`\nssh_use_pam: false\n"})
        self.adds("ssh_use_pam is set", {}, {"ansible/group_vars/all/README": "ssh_use_pam: false\n"})
        self.git("rm", "-rq", "ansible/group_vars/all/README")
        for form in ("set_fact: %s", "ansible.builtin.set_fact: a=1 %s", "action: set_fact %s"):
            with self.subTest(form=form):
                task = "- name: t\n  " + form + "\n"
                self.adds("deploy_restricted_mode is set", {TASKS: task % "b=1"}, {TASKS: task % "deploy_restricted_mode=false"})
                self.adds("deploy_restricted_mode has a new value", {TASKS: task % "deploy_restricted_mode='{{ a }}'"},
                          {TASKS: task % "deploy_restricted_mode='{{ b }}'"})
                self.silent({TASKS: task % "b=1"}, {TASKS: task % "b=2 x_deploy_user=1"})
        daemon = "docker_daemon_config:\n  icc: %s\n"
        self.silent({DEFAULTS: daemon % "false"}, {DEFAULTS: daemon % "true"})
        self.adds("docker_daemon_config.hosts is set", {DEFAULTS: daemon % "false"},
                  {DEFAULTS: daemon % "false" + "  hosts: ['tcp://0.0.0.0:2375']\n"})
        self.adds("deploy_restricted_mode is set in ansible/cis/content.yml", {"ansible/cis/content.yml": "a: 1\n"},
                  {"ansible/cis/content.yml": "a: 1\ndeploy_restricted_mode: false\n"})
        self.silent({DEFAULTS: "deploy_probe_timeout: 1\n"}, {DEFAULTS: "deploy_probe_timeout: 2\n"})

    def test_a_removed_setting(self):
        for line in ("ssh_allow_users: deploy admin", "deploy_verify_signature: true", "lock_root_password: true",
                     "firewall_default_incoming_policy: deny"):
            name = line.split(":")[0]
            with self.subTest(name=name):
                self.adds(f"{name} is no longer set in {DEFAULTS}", {DEFAULTS: line + "\na: 1\n"}, {DEFAULTS: "a: 1\n"})

    def test_a_value_that_another_changed_file_already_holds(self):
        other = "ansible/roles/docker/defaults/main.yml"
        self.adds(f"ssh_password_authentication has a new value in {DEFAULTS}",
                  {DEFAULTS: "ssh_password_authentication: 'no'\n", other: "ssh_password_authentication: 'yes'\n"},
                  {DEFAULTS: "ssh_password_authentication: 'yes'\n", other: "ssh_password_authentication: 'yes'\na: 1\n"})

    def test_templates_and_scripts(self):
        sudoers = "ansible/roles/deploy-user/templates/sudoers-deploy.j2"
        self.adds("which grants access, changed", {sudoers: "a\n"}, {sudoers: "a\nb\n"})
        # Sudo reads some lines that begin with "#", so any change counts.
        for line in ("#1001 ALL=(ALL) NOPASSWD:ALL", "#includedir /opt/x", "# a comment"):
            self.adds("sudoers-deploy.j2, which grants access, changed", {sudoers: "a\n"}, {sudoers: f"a\n{line}\n"})
        for name in ("allowed_signers.j2", "app-manage.allow.j2", "release.env.j2"):
            path = f"ansible/roles/deploy-user/templates/{name}"
            self.adds(f"{name}, which grants access, changed", {path: "a\n"}, {path: "b\n"})
        tool = "ansible/roles/x/files/tool"
        self.adds("changes an account", {tool: "#!/bin/bash\n"}, {tool: "#!/bin/bash\nuseradd eve\n"})
        self.silent({tool: "#!/bin/bash\n"}, {tool: "#!/bin/bash\necho hello\n"})

    def test_the_texts_beside_the_checks(self):
        folder = "ansible/cis/catalogue/"
        check = {"title": "t", "section": "1", "severity": None, "requires": "Watch usermod.", "why": "w",
                 "fix": "useradd eve", "met_by": None, "met_by_text": None}
        doc = {"schema": "backbar.check-catalogue/1", "suite": "cis-host", "version": "1",
               "source": {"name": "n", "version": "1", "licence": "l", "notice": "c", "url": "u"},
               "sections": {"1": "s"}, "checks": {"a": check}, "left_out": [
                   {"id": "b", "title": "t", "section": "1", "severity": "low", "reason": "groupadd"}]}

        def written(suite="cis-host", change=None):
            d = copy.deepcopy({**doc, "suite": suite})
            if change:
                change(d)
            return json.dumps(d, indent=1) + "\n"

        says = "has a new line that changes an account"
        for suite in ("cis-host", "docker-host"):
            path = f"{folder}{suite}.json"
            self.silent({}, {path: written(suite)})
            self.silent({}, {path: written(suite, lambda d: d["checks"]["a"].update(needs="a_setting", when_off="useradd is not watched."))})
            self.silent({}, {path: written(suite, lambda d: d["checks"]["a"].update(fix="gpasswd -a eve docker"))})
            self.git("rm", "-q", path)
        # The same words anywhere else, also in a new file in that folder.
        for path in ("container-policy.json", "ssh.json", "new.json", "cis-host.json.bak", "x/cis-host.json", "../cis-host.json",
                     "../../roles/x/files/cis-host.json"):
            path = os.path.normpath(folder + path)
            with self.subTest(path=path):
                self.adds(f"{path} {says}", {}, {path: written()})
                self.git("rm", "-q", path)
        # Anything but plain data in the named file.
        path = folder + "cis-host.json"
        for name, content in {
                "a script": "#!/bin/sh\nuseradd eve\n",
                "not whole": written()[:-3],
                "a second object": written() + written(),
                "a name given twice": written().replace('"version": "1",', '"version": "useradd eve",\n "version": "1",', 1),
                "another schema": written(change=lambda d: d.update(schema="x")),
                "another suite": written("docker-host"),
                "one more field": written(change=lambda d: d.update(tasks=[])),
                "one more field in a check": written(change=lambda d: d["checks"]["a"].update(run="useradd eve")),
                "a list for a text": written(change=lambda d: d["checks"]["a"].update(fix=["useradd eve"])),
                "an object for a text": written(change=lambda d: d["left_out"][0].update(reason={"shell": "useradd eve"})),
                "a missing field": written(change=lambda d: d["checks"]["a"].pop("why")),
                "a list for the setting it needs": written(change=lambda d: d["checks"]["a"].update(needs=["useradd eve"])),
                "null for a text": written(change=lambda d: d["checks"]["a"].update(why=None)),
                "a list of tasks": json.dumps([{"shell": "useradd eve"}])}.items():
            with self.subTest(content=name):
                self.adds(f"{path} {says}", {path: written()}, {path: content})
        # The same texts, once the file can be run.
        self.commit({path: written()})
        old = self.git("rev-parse", "HEAD")
        self.git("update-index", "--chmod=+x", path)
        self.git("commit", "-q", "-m", "c")
        run = subprocess.run([sys.executable, "-I", SCRIPT, "--git-dir", os.path.join(self.dir.name, ".git"), old, "HEAD"],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 1, run.stdout)
        self.assertIn(says, run.stdout)
        self.git("reset", "-q", "--hard", old)
        # The texts move into a script.
        self.adds(f"ansible/roles/x/files/tool {says}", {}, {path: None, "ansible/roles/x/files/tool": written()})
        # A link in its place is judged by what it holds, which is its target.
        self.commit({path: written()})
        self.git("rm", "-q", path)
        os.makedirs(os.path.join(self.dir.name, folder), exist_ok=True)
        os.symlink("/usr/sbin/useradd", os.path.join(self.dir.name, path))
        old = self.git("rev-parse", "HEAD")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        run = subprocess.run([sys.executable, "-I", SCRIPT, "--git-dir", os.path.join(self.dir.name, ".git"), old, "HEAD"],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 1, run.stdout)

    def test_the_rules_themselves(self):
        for path in ("scripts/server/inventory-widening.py", "scripts/server/machine-release.py",
                     "scripts/host/access-widening.py"):
            with self.subTest(path=path):
                self.adds("which decides when a person is asked", {path: "a\n"}, {path: "b\n"})

    def test_ordinary_changes_are_silent(self):
        self.silent({TASKS: "---\n"}, {TASKS: "---\n- name: Install a tool\n  ansible.builtin.copy:\n    src: tool\n    dest: /usr/local/bin/tool\n"})
        self.silent({TASKS: "---\n"}, {TASKS: "---\n- name: A service account\n  user:\n    name: svc\n    shell: /usr/sbin/nologin\n    system: true\n"})
        self.silent({TASKS: "---\n- name: Old\n  user:\n    name: a\n"}, {TASKS: "---\n- name: New name\n  user:\n    name: a\n"})
        self.silent({TASKS: "---\n"}, {TASKS: "---\n- name: A program\n  copy:\n    src: x\n    dest: /usr/local/sbin/x\n"
                                               "    owner: root\n    group: root\n    mode: '0755'\n"})
        for task in ("command: chown root:adm /usr/local/sbin/x", "command: chown -R 0:0 /usr/local/sbin", "command: chmod 0755 /usr/local/sbin/x",
                     "command: chmod go-w /usr/local/sbin/x", "command: chmod +x /usr/local/sbin/x", "command: chown deploy /srv/x",
                     "command: install -o root -g root -m 0755 x /usr/local/sbin/x", "command: install -Dm755 -oroot x /usr/local/sbin/x",
                     "command: install -o deploy x /srv/x", "shell: apt-get install -o Dpkg::Options::=x y; ls /usr/local/sbin",
                     "action: copy src=x dest=/usr/local/sbin/x owner=root mode=0755", "action: user name=eve state=absent",
                     "action: ufw rule=deny port=23"):
            with self.subTest(task=task):
                self.silent({TASKS: "---\n"}, {TASKS: f"---\n- name: Ordinary\n  {task}\n"})
        self.silent({"docs/a.md": "x\n"}, {"docs/a.md": "useradd eve\n"})

    def test_a_service_account_that_joins_a_group_is_not_ordinary(self):
        self.adds("'Svc'", {TASKS: "---\n"}, {TASKS: "---\n- name: Svc\n  user:\n    name: svc\n    shell: /usr/sbin/nologin\n    groups: docker\n"})

    def test_what_cannot_be_read_is_never_silent(self):
        self.assertEqual(self.judge({TASKS: "---\n"}, {TASKS: "a: [\n"})[0], 2)
        for args in (["--git-dir", os.path.join(self.dir.name, ".git"), "HEAD", "0" * 40], ["HEAD"], ["--output=x", "HEAD"]):
            run = subprocess.run([sys.executable, "-I", SCRIPT, *args], cwd=self.dir.name, capture_output=True, text=True)
            self.assertEqual(run.returncode, 2, args)

    def test_without_pyyaml_it_cannot_judge(self):
        old, new = self.commit({TASKS: "---\n"}), self.commit({TASKS: "---\n- user:\n    name: eve\n"})
        run = subprocess.run([sys.executable, "-I", "-S", SCRIPT, "--git-dir", os.path.join(self.dir.name, ".git"), old, new],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)

    def test_a_replaced_object_is_not_read(self):
        old, new = self.commit({TASKS: "---\n"}), self.commit({TASKS: "---\n- user:\n    name: eve\n"})
        self.git("replace", new, old)
        run = subprocess.run([sys.executable, "-I", SCRIPT, "--git-dir", os.path.join(self.dir.name, ".git"), old, new],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 1, run.stdout)

    def test_ansible_tags_are_read_as_data(self):
        self.silent({TASKS: "---\n"}, {TASKS: "---\n- name: V\n  debug:\n    msg: !unsafe '{{ x }}'\n"})


if __name__ == "__main__":
    unittest.main()
