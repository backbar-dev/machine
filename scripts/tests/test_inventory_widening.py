#!/usr/bin/env python3
"""Tests for scripts/server/inventory-widening.py."""
import os
import re
import subprocess
import sys
import tempfile
import unittest

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "inventory-widening.py")
BASE = """all:
  hosts:
    myserver:
      deploy_admin_public_key: "ssh-ed25519 AAAAOLD admin@laptop"
      deploy_restricted_mode: true
      deploy_access_exceptions: []
"""


def judge(old, new):
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, "a.yml"), os.path.join(d, "b.yml")
        open(a, "w").write(old)
        open(b, "w").write(new)
        p = subprocess.run([sys.executable, TOOL, a, b], capture_output=True, text=True)
        return p.returncode, p.stdout


class Widening(unittest.TestCase):
    def test_other_changes_stay_automatic(self):
        self.assertEqual(judge(BASE, BASE + "      provision_data_class: health\n")[0], 0)

    def test_a_new_or_changed_admin_key_needs_a_person(self):
        rc, out = judge(BASE, BASE.replace("AAAAOLD", "AAAANEW"))
        self.assertEqual(rc, 1)
        self.assertIn("deploy_admin_public_key", out)

    def test_removing_a_key_is_a_reduction(self):
        self.assertEqual(judge(BASE, BASE.replace('"ssh-ed25519 AAAAOLD admin@laptop"', '""'))[0], 0)

    def test_restricted_mode_off_needs_a_person_and_on_does_not(self):
        self.assertEqual(judge(BASE, BASE.replace("restricted_mode: true", "restricted_mode: false"))[0], 1)
        self.assertEqual(judge(BASE.replace("restricted_mode: true", "restricted_mode: false"), BASE)[0], 0)

    def test_signature_verification_off_needs_a_person(self):
        self.assertEqual(judge(BASE, BASE + "      deploy_verify_signature: false\n")[0], 1)

    def test_an_access_exception_needs_a_person_and_removing_one_does_not(self):
        added = BASE.replace("deploy_access_exceptions: []", "deploy_access_exceptions:\n        - name: unsigned-deploy\n          reason: test")
        self.assertEqual(judge(BASE, added)[0], 1)
        self.assertEqual(judge(added, BASE)[0], 0)

    def test_a_stack_exception_needs_a_person(self):
        self.assertEqual(judge(BASE, BASE + '      deploy_stack_exceptions:\n        "x@y": [non_root]\n')[0], 1)

    def test_app_manage_commands_gained_need_a_person_and_dropped_do_not(self):
        one = BASE + "      deploy_allowed_app_manage_commands:\n        planka: [restart]\n"
        two = BASE + "      deploy_allowed_app_manage_commands:\n        planka: [restart, logs]\n"
        empty = BASE + "      deploy_allowed_app_manage_commands: {}\n"
        self.assertEqual(judge(empty, one)[0], 1)
        self.assertEqual(judge(BASE, one)[0], 1)
        self.assertEqual(judge(one, two)[0], 1)
        self.assertIn("deploy_allowed_app_manage_commands", judge(one, two)[1])
        self.assertEqual(judge(two, one)[0], 0)
        self.assertEqual(judge(one, empty)[0], 0)

    def test_direct_docker_for_admin_on_needs_a_person(self):
        self.assertEqual(judge(BASE, BASE + "      deploy_allow_direct_docker_for_admin: true\n")[0], 1)

    def test_a_new_source_or_checksum_for_a_root_tool_needs_a_person(self):
        for line in ("host_apply_galaxy_artifacts: https://example.org/a", "host_apply_ansible_core_artifacts: file:///srv/a",
                     "host_apply_ansible_core_wheel_sha256: abc", "host_apply_collections: [{name: a.b, version: '1', sha256: abc}]",
                     "deploy_secrets_sops_checksums: {amd64: abc}", "deploy_engine_release_urls: [https://example.org/a]",
                     "vuln_scan_trivy_image: example.org/scanner:1", "audit_vuln_trivy_image: example.org/scanner:1"):
            with self.subTest(line):
                new = BASE + f"      {line}\n"
                self.assertEqual(judge(BASE, new)[0], 1)
                self.assertIn(line.split(":")[0], judge(BASE, new)[1])
                self.assertEqual(judge(new, new)[0], 0)
                self.assertEqual(judge(new, BASE)[0], 0)
        self.assertEqual(judge(BASE, BASE + "      host_apply_schedule: daily\n")[0], 0)

    def test_another_repository_or_branch_needs_a_person(self):
        for k, default in (("deploy_repo_url", ""), ("deploy_branch", "main")):
            with self.subTest(k):
                a, b = (BASE + f'      {k}: "{v}"\n' for v in ("one", "two"))
                for old, new in ((a, b), (BASE, a), (a, BASE)):
                    self.assertEqual(judge(old, new), (1, f"{k} changes\n"))
                self.assertEqual(judge(a, a)[0], 0)
                self.assertEqual(judge(BASE, BASE + f'      {k}: "{default}"\n')[0], 0)

    def test_a_change_to_trusting_github_merges_needs_a_person(self):
        on, off = (BASE + f"      deploy_trust_github_merges: {v}\n" for v in ("true", "false"))
        for old, new in ((on, off), (off, on), (BASE, off), (off, BASE)):
            self.assertEqual(judge(old, new), (1, "deploy_trust_github_merges changes\n"))
        self.assertEqual(judge(BASE, on)[0], 0)

    def test_two_signature_off_needs_a_person_and_on_does_not(self):
        on, off = (BASE + f"      deploy_two_signature: {v}\n" for v in ("true", "false"))
        for old, new in ((on, off), (on, BASE)):
            self.assertEqual(judge(old, new), (1, "deploy_two_signature is turned off\n"))
        for old, new in ((off, on), (BASE, on), (BASE, off), (off, BASE), (on, on)):
            self.assertEqual(judge(old, new)[0], 0)

    def test_a_shorter_wait_for_a_release_needs_a_person_and_a_longer_one_does_not(self):
        def says(*values):
            return BASE + "".join(f"      host_apply_release_wait_days: {v}\n" for v in values)
        asked = (1, "host_apply_release_wait_days may shorten the wait for a release\n")
        for old, new in ((BASE, says(0)), (says(3), says(0)), (says(2), says(1)), (says(7), BASE), (says("x"), says(2)),
                         (BASE, says("'{{ 0 }}'")), (BASE, says("false")), (BASE, says("0x0"))):
            with self.subTest(old=old, new=new):
                self.assertEqual(judge(old, new), asked)
        for old, new in ((says(0), says(0)), (says(0), BASE), (says(0), says(3)), (BASE, says(3)), (BASE, says(7)),
                         (says("x"), says("x"))):
            with self.subTest(old=old, new=new):
                self.assertEqual(judge(old, new)[0], 0)

    def test_each_host_is_compared_with_itself(self):
        def two(name, one, other):
            return f"all:\n  hosts:\n    one: {{{name}: {one}}}\n    other: {{{name}: {other}}}\n"
        for name, a, b in (("host_apply_release_wait_days", 3, 0), ("deploy_admin_public_key", "k1", "k2"),
                           ("deploy_restricted_mode", "true", "false"), ("deploy_allowed_signers", "[a]", "[b]")):
            with self.subTest(name=name):
                rc, out = judge(two(name, a, b), two(name, b, a))
                self.assertEqual(rc, 1)
                self.assertIn(name, out)
                self.assertEqual(judge(two(name, a, b), two(name, a, b)), (0, ""))
        # The same values in the same order, under the other names.
        rc, out = judge("all: {hosts: {one: {host_apply_release_wait_days: 3}, other: {host_apply_release_wait_days: 0}}}",
                        "all: {hosts: {other: {host_apply_release_wait_days: 3}, one: {host_apply_release_wait_days: 0}}}")
        self.assertEqual((rc, out), (1, "host_apply_release_wait_days may shorten the wait for a release\n"))
        # A new host has no recorded value, so it starts from the usual wait.
        old = "all:\n  hosts:\n    one: {host_apply_release_wait_days: 0}\n"
        self.assertEqual(judge(old, old + "    new: {host_apply_release_wait_days: 0}\n")[0], 1)
        self.assertEqual(judge(old, old + "    new: {}\n")[0], 0)

    def test_a_group_gives_its_hosts_a_value_and_the_host_comes_first(self):
        def grouped(group, host):
            return ("all:\n  children:\n    servers:\n      children:\n        web:\n          hosts:\n            myserver: {" + host
                    + "}\n      vars: {" + group + "}\n")
        zero = "host_apply_release_wait_days: 0"
        self.assertEqual(judge(grouped("", ""), grouped(zero, ""))[0], 1)
        self.assertEqual(judge(grouped("", zero), grouped(zero, ""))[0], 0)
        for text, days in ((grouped("", ""), "3"), (grouped(zero, ""), "0"), (grouped(zero, "host_apply_release_wait_days: 7"), "7"),
                           (grouped("", "host_apply_release_wait_days: x"), "3")):
            with self.subTest(text=text), tempfile.NamedTemporaryFile("w", suffix=".yml") as f:
                f.write(text)
                f.flush()
                for host, want in (("myserver", days), ("unknown", "3")):
                    self.assertEqual(subprocess.run([sys.executable, TOOL, "--release-wait", host, f.name],
                                                    capture_output=True, text=True).stdout, want + "\n")


    def test_the_account_names_and_the_settings_that_hold_rules_need_a_person(self):
        for name, one, other in (("deploy_user", "deploy", "ops"), ("deploy_admin_user", "admin", "ops"), ("sshd_custom_options", "[A yes]", "[A yes, B no]"),
                                 ("sysctl_overwrite", "{a.b: 1}", "{a.b: 0}"), ("baseline_host_sysctls", "{a.b: 1}", "{a.b: 0}"),
                                 ("baseline_aide_rule_overrides", "[/a R]", "[/b R]"), ("firewall_ufw_drop_default_lines", "[]", "[{line: a}]")):
            with self.subTest(name):
                a, b = (BASE + f"      {name}: {v}\n" for v in (one, other))
                self.assertEqual(judge(a, b), (1, f"{name} changes\n"))
                self.assertEqual(judge(a, a)[0], 0)
                self.assertEqual(judge(BASE, b)[0], 1)
        self.assertEqual(judge(BASE, BASE + "      deploy_user: deploy\n      deploy_admin_user: admin\n")[0], 0)

    def one(self, name, old, new):
        a, b = (BASE + ("" if v is None else f"      {name}: {v}\n") for v in (old, new))
        rc, out = judge(a, b)
        self.assertEqual(out, f"{name} {'is turned off' if name == 'deploy_auto_update' else 'changes'}\n" if rc else "")
        return rc

    def test_a_guard_that_is_loosened_needs_a_person_and_one_that_is_tightened_does_not(self):
        for name, loose, tight in (("docker_firewall_enabled", "false", "true"), ("baseline_enable_aide", "false", "true"),
                                   ("lock_root_password", "false", "true"), ("host_apply_check_first", "false", "true"),
                                   ("firewall_default_incoming_policy", "allow", "deny"), ("firewall_default_outgoing_policy", "allow", "deny"),
                                   ("firewall_default_routed_policy", "allow", "deny"), ("ssh_permit_root_login", '"yes"', '"no"'),
                                   ("ssh_server_password_login", "true", "false"), ("sshd_strict_modes", "false", "true"),
                                   ("os_auditd_enabled", "false", "true")):
            with self.subTest(name):
                self.assertEqual([self.one(name, *v) for v in ((tight, loose), (None, loose), (loose, '"{{ other }}"'))], [1, 1, 1])
                self.assertEqual([self.one(name, *v) for v in ((loose, tight), (loose, None), (None, tight), (tight, None), (loose, loose))], [0] * 5)

    def test_the_stack_gate_may_only_become_stricter(self):
        self.assertEqual([self.one("deploy_stack_gate", *v) for v in (("enforce", "warn"), ("enforce", None))], [1, 1])
        self.assertEqual([self.one("deploy_stack_gate", *v) for v in (("warn", "enforce"), (None, "enforce"), (None, "warn"))], [0] * 3)

    def test_settings_without_a_stricter_value_and_unknown_names_with_a_prefix_need_a_person(self):
        for name in ("docker_daemon_config", "docker_apt_key_fingerprint", "deploy_release_key_source", "ssh_new", "sshd_new", "os_new",
                     "sftp_new", "ufw_new", "sysctl_new"):
            with self.subTest(name):
                self.assertEqual([self.one(name, *v) for v in ((None, "a"), ("a", "b"), ("a", None), ("a", "a"))], [1, 1, 1, 0])

    def test_a_list_of_accounts_or_signers_may_lose_an_entry_but_not_gain_one(self):
        for old, new, rc in ((None, "admin", 0), ("deploy admin", "admin", 0), ("admin", "deploy admin", 1), ("admin", None, 1), ("admin", '""', 1),
                             (None, "admin ops", 1), (None, "'*'", 1), ("deploy admin", "admin deploy", 0)):
            with self.subTest(old=old, new=new):
                self.assertEqual(self.one("ssh_allow_users", old, new), rc)
        name, usual, other = "deploy_github_webflow_fingerprints", "968479A1AFF927E37D1A566BB5690EEEBB952194", "A" * 40
        for old, new, rc in ((None, f"[{other}]", 1), (f"[{usual}, {other}]", f"[{usual}]", 0), (f"[{usual}]", f"[{usual}, {other}]", 1), (None, f"[{usual}]", 0)):
            with self.subTest(old=old, new=new):
                self.assertEqual(self.one(name, old, new), rc)

    def test_automatic_deploys_turned_off_need_a_person_and_on_do_not(self):
        self.assertEqual([self.one("deploy_auto_update", *v) for v in (("true", "false"), ("true", None))], [1, 1])
        self.assertEqual([self.one("deploy_auto_update", *v) for v in ((None, "true"), ("false", "true"), (None, "false"), ("true", "true"))], [0] * 4)

    def test_guards_are_judged_for_each_host(self):
        def two(a, b, first="one"):
            return f"all:\n  hosts:\n    {first}:\n      docker_firewall_enabled: {a}\n      ssh_allow_users: {b}\n    two:\n      docker_firewall_enabled: false\n      ssh_allow_users: ops\n"
        self.assertEqual(judge(two("false", "admin deploy"), two("true", "admin"))[0], 0)
        self.assertEqual(judge(two("true", "admin"), two("false", "admin"))[0], 1)
        self.assertEqual(judge(two("true", "admin"), two("true", "ops"))[0], 1)
        # A host may have a name that begins like a setting.
        self.assertEqual(judge(two("true", "admin", "os_one"), two("true", "admin", "os_one") + "      provision_data_class: personal\n")[0], 0)
        self.assertEqual(judge(two("true", "admin", "ssh_one"), two("true", "admin", "ssh_one").replace("one:\n", "one:\n      notify_phone_titles: true\n"))[0], 0)

    def test_a_host_in_no_group_has_the_values_of_ungrouped(self):
        wait = "host_apply_release_wait_days: "
        def alone(vars_, host="", group="ungrouped"):
            return ("all:\n  hosts:\n    myserver: {" + host + "}\n  vars: {" + wait + "5}\n  children:\n    "
                    + group + ":\n      vars: {" + vars_ + "}\n")
        in_a_group = ("all:\n  children:\n    web:\n      hosts:\n        myserver: {}\n    ungrouped:\n      vars: {" + wait + "9}\n")
        for text, days in ((alone(wait + "9"), "9"), (alone(""), "5"), (alone(wait + "9", wait + "1"), "1"), (alone(wait + "9", group="web"), "5"),
                           (in_a_group, "3")):
            with self.subTest(text=text), tempfile.NamedTemporaryFile("w", suffix=".yml") as f:
                f.write(text)
                f.flush()
                self.assertEqual(subprocess.run([sys.executable, TOOL, "--release-wait", "myserver", f.name],
                                                capture_output=True, text=True).stdout, days + "\n")
        self.assertEqual(judge(alone(wait + "9"), alone(wait + "6"))[0], 1)


class FromInventoryToServer(unittest.TestCase):
    """An inventory value, through the role's template, to what the server reads."""
    ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")

    def text(self, path):
        with open(os.path.join(self.ROOT, path), encoding="utf-8") as f:
            return f.read()

    def read_on_the_server(self, given):
        import jinja2
        import yaml
        example = self.text("ansible/inventory/inventory.example.yml")
        inventory = example.replace("          ansible_user: admin", "          ansible_user: admin\n" + given, 1)
        self.assertNotEqual(inventory, example)
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "ansible"))
            with open(os.path.join(d, "ansible/inventory.yml"), "w", encoding="utf-8") as f:
                f.write(inventory)
            check = subprocess.run(["bash", os.path.join(self.ROOT, "scripts/server/check-inventory.sh")],
                                   env={**os.environ, "SERVER_ROOT": d}, capture_output=True, text=True)
            self.assertLess(check.returncode, 2, check.stderr)
            (host, settings), = yaml.safe_load(inventory)["all"]["children"]["servers"]["hosts"].items()
            env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
            env.filters["bool"] = lambda v: str(v).strip().lower() in ("true", "yes", "1", "on")
            defaults = yaml.safe_load(self.text("ansible/roles/host-apply/defaults/main.yml"))
            conf = os.path.join(d, "host-apply.env")
            with open(conf, "w", encoding="utf-8") as f:
                f.write(env.from_string(self.text("ansible/roles/host-apply/templates/host-apply.env.j2")).render(
                    {**defaults, **settings}, ansible_managed="x", inventory_hostname=host))
            reader = re.search(r"(?ms)^setting\(\) \{.*?^WAIT_DAYS=.*?^\[\[ \"\$WAIT_DAYS\".*?$",
                               self.text("ansible/roles/host-apply/files/vps-host-apply"))
            return subprocess.run(["bash", "-euc", reader.group(0) + '\necho "$WAIT_DAYS $MEM_HIGH $INV_HOST"'], env={**os.environ, "CONF": conf},
                                  capture_output=True, text=True, check=True).stdout.split()

    def test_the_server_reads_the_wait_that_its_inventory_gives(self):
        name = "          host_apply_release_wait_days: "
        for given, days in (("", "3"), (name + "0", "0"), (name + '"0"', "0"), (name + "14", "14"), (name + "30", "30"),
                            (name + "31", "3"), (name + "0.5", "3"), (name + "false", "3"), (name + "", "3"), (name + "soon", "3")):
            with self.subTest(given=given):
                self.assertEqual(self.read_on_the_server(given + "\n          host_apply_memory_high: 512M"), [days, "512M", "myserver"])

    def test_the_settings_files_keep_their_order(self):
        def lines(path):
            return [line for line in self.text(path).splitlines() if re.match("[A-Z_]+=", line)]
        apply = lines("ansible/roles/host-apply/templates/host-apply.env.j2")
        self.assertTrue(apply.pop().startswith("HOST_APPLY_RELEASE_WAIT_DAYS="))
        for found in (apply, lines("ansible/roles/deploy-user/templates/release.env.j2")):
            converted = [bool(re.search(r"\| (bool|int)\b", line)) for line in found]
            self.assertEqual(converted, sorted(converted), found)


if __name__ == "__main__":
    unittest.main()
