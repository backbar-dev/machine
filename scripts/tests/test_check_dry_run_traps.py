#!/usr/bin/env python3
"""Tests for scripts/check-dry-run-traps.py, on small role fixtures.

Run: python3 scripts/tests/test_check_dry_run_traps.py
"""

import importlib.util
import os
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("traps", os.path.join(HERE, "..", "check-dry-run-traps.py"))
traps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(traps)


def run(tasks_yaml):
    with tempfile.TemporaryDirectory() as root:
        os.makedirs(os.path.join(root, "ansible/roles/r/tasks"))
        with open(os.path.join(root, "ansible/roles/r/tasks/main.yml"), "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(tasks_yaml))
        return traps.find_traps(root)


class DryRunTraps(unittest.TestCase):
    def test_assert_on_a_skipped_shell_is_a_trap(self):
        found = run("""
            - name: Read
              ansible.builtin.shell: cat /etc/x
              register: x
              changed_when: false
            - name: Check
              ansible.builtin.assert:
                that: x.stdout_lines | length > 0
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("reads x", found[0])

    def test_check_mode_false_clears_it(self):
        self.assertEqual(run("""
            - name: Read
              ansible.builtin.command: cat /etc/x
              register: x
              check_mode: false
            - name: Check
              ansible.builtin.fail:
                msg: empty
              when: x.stdout | length == 0
        """), [])

    def test_check_mode_false_on_the_block_clears_it(self):
        self.assertEqual(run("""
            - name: Probes
              check_mode: false
              block:
                - name: Read
                  ansible.builtin.command: cat /etc/x
                  register: x
            - name: Check
              ansible.builtin.assert:
                that: x.rc == 0
        """), [])

    def test_a_check_mode_guard_clears_it(self):
        self.assertEqual(run("""
            - name: Change
              ansible.builtin.command: update-grub
              register: g
            - name: Read back
              block:
                - name: Check
                  ansible.builtin.assert:
                    that: g.rc == 0
              when: not ansible_check_mode
        """), [])

    def test_failed_when_on_another_task_is_a_trap(self):
        found = run("""
            - name: Read
              ansible.builtin.command: cat /etc/x
              register: x
            - name: Use
              ansible.builtin.command: echo
              failed_when: x.rc != 0
        """)
        self.assertEqual(len(found), 1)

    def test_own_failed_when_and_stat_are_not_traps(self):
        self.assertEqual(run("""
            - name: Run
              ansible.builtin.command: vps-trim apply
              register: t
              failed_when: t.rc not in [0, 3]
            - name: Look
              ansible.builtin.stat:
                path: /etc/x
              register: s
            - name: Check
              ansible.builtin.assert:
                that: s.stat.exists
        """), [])

    DIR_ROLE = """
        - name: Make the directory
          ansible.builtin.file:
            path: /usr/local/lib/x
            state: directory
          register: made
    """

    def test_a_download_into_a_directory_the_role_makes_is_a_trap(self):
        found = run(self.DIR_ROLE + """
        - name: Download
          ansible.builtin.get_url:
            url: https://example.invalid/x.tgz
            dest: /usr/local/lib/x/x.tgz
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("get_url", found[0])

    def test_a_download_beside_a_templated_directory_is_a_trap(self):
        self.assertEqual(len(run("""
            - name: Make the directory
              ansible.builtin.file:
                path: "{{ x_dir }}"
                state: directory
            - name: Download
              ansible.builtin.get_url:
                url: https://example.invalid/x.tgz
                dest: "{{ x_dir }}.tar.gz"
            - name: Unpack
              ansible.builtin.unarchive:
                src: "{{ x_dir }}.tar.gz"
                dest: "{{ x_dir }}"
                remote_src: true
        """)), 2)

    def test_a_check_mode_guard_clears_a_download(self):
        self.assertEqual(run(self.DIR_ROLE + """
        - name: Download
          ansible.builtin.get_url:
            url: https://example.invalid/x.tgz
            dest: /usr/local/lib/x/x.tgz
          when: not (ansible_check_mode and made is changed)
        """), [])

    def test_alternative_downloads_to_the_same_file_need_no_created_file(self):
        self.assertEqual(run("""
        - name: Fetch
          block:
            - name: First publisher
              ansible.builtin.get_url:
                url: https://example.invalid/first
                dest: /usr/local/lib/existing/engine
          rescue:
            - name: Fallback publisher
              ansible.builtin.get_url:
                url: https://example.invalid/fallback
                dest: /usr/local/lib/existing/engine
        """), [])

    def test_repeated_download_still_needs_its_created_parent_directory(self):
        found = run(self.DIR_ROLE + """
        - name: First publisher
          ansible.builtin.get_url:
            url: https://example.invalid/first
            dest: /usr/local/lib/x/engine
        - name: Fallback publisher
          ansible.builtin.get_url:
            url: https://example.invalid/fallback
            dest: /usr/local/lib/x/engine
        """)
        self.assertEqual(len(found), 2)

    def test_a_block_guard_clears_a_download(self):
        self.assertEqual(run(self.DIR_ROLE + """
        - name: Fetch
          when: not ansible_check_mode
          block:
            - name: Download
              ansible.builtin.get_url:
                url: https://example.invalid/x.tgz
                dest: /usr/local/lib/x/x.tgz
        """), [])

    def test_a_directory_made_by_another_role_or_a_path_not_made_is_not_a_trap(self):
        self.assertEqual(run(self.DIR_ROLE + """
        - name: Download elsewhere
          ansible.builtin.get_url:
            url: https://example.invalid/x.tgz
            dest: /usr/local/lib/other/x.tgz
        - name: Download before the directory exists in this role's order
          ansible.builtin.get_url:
            url: https://example.invalid/y
            dest: /etc/y
        """), [])

    def test_copy_template_and_lineinfile_with_create_are_not_traps(self):
        self.assertEqual(run(self.DIR_ROLE + """
        - name: Copy
          ansible.builtin.copy:
            dest: /usr/local/lib/x/a
            content: a
        - name: Line
          ansible.builtin.lineinfile:
            path: /usr/local/lib/x/b
            line: b
            create: true
        - name: Link
          ansible.builtin.file:
            src: /usr/local/lib/x/a
            dest: /usr/local/lib/x/c
            state: link
        """), [])

    def test_a_task_that_reads_or_sets_mode_on_a_file_the_role_writes_is_a_trap(self):
        found = run("""
            - name: Write
              ansible.builtin.command: make-key -o /etc/k/key
              args:
                creates: /etc/k/key
            - name: Restrict
              ansible.builtin.file:
                path: /etc/k/key
                mode: "0400"
            - name: Read
              ansible.builtin.slurp:
                src: /etc/k/key
            - name: Edit
              ansible.builtin.lineinfile:
                path: /etc/k/key
                line: x
        """)
        self.assertEqual(len(found), 3)

    def test_a_forgiven_read_or_a_file_with_state_directory_is_not_a_trap(self):
        self.assertEqual(run("""
            - name: Write
              ansible.builtin.copy:
                dest: /etc/k/key
                content: x
            - name: Read
              ansible.builtin.slurp:
                src: /etc/k/key
              failed_when: false
            - name: Edit
              ansible.builtin.lineinfile:
                path: /etc/k/key
                line: x
              failed_when: >-
                r.failed | default(false) and not (ansible_check_mode and 'does not exist' in r.msg)
            - name: Directory
              ansible.builtin.file:
                path: /etc/k/key
                state: directory
                mode: "0700"
        """), [])

    def test_a_command_in_a_directory_the_role_makes_is_a_trap(self):
        found = run(self.DIR_ROLE + """
        - name: Build
          ansible.builtin.command: make
          args:
            chdir: /usr/local/lib/x
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("chdir", found[0])

    def test_a_file_owner_the_role_creates_is_a_trap(self):
        found = run("""
            - name: Account
              ansible.builtin.user:
                name: svc
            - name: Own
              ansible.builtin.file:
                path: /var/lib/svc
                owner: svc
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("svc", found[0])

    STAT_ROLE = """
        - name: Stage
          ansible.builtin.get_url:
            url: https://example.invalid/x
            dest: /usr/local/sbin/.x.staged
        - name: Hash
          ansible.builtin.stat:
            path: /usr/local/sbin/.x.staged
          register: staged
    """

    def test_an_assert_on_a_stat_of_a_file_the_role_writes_is_a_trap(self):
        found = run(self.STAT_ROLE + """
        - name: Check
          ansible.builtin.assert:
            that: staged.stat.checksum == 'abc'
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("staged", found[0])

    def test_a_guard_that_names_check_mode_clears_a_stat_assert(self):
        self.assertEqual(run(self.STAT_ROLE + """
        - name: Check
          ansible.builtin.assert:
            that: staged.stat.checksum == 'abc'
          when: not ansible_check_mode or staged.stat.exists
        """), [])

    def test_a_stat_of_a_file_the_role_does_not_write_is_not_a_trap(self):
        self.assertEqual(run("""
            - name: Hash
              ansible.builtin.stat:
                path: /etc/other
              register: other
            - name: Check
              ansible.builtin.assert:
                that: other.stat.exists
        """), [])

    def test_a_remote_copy_of_a_file_the_role_writes_is_a_trap(self):
        found = run(self.STAT_ROLE + """
        - name: Install
          ansible.builtin.copy:
            src: /usr/local/sbin/.x.staged
            dest: /usr/local/sbin/x
            remote_src: true
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("remote_src", found[0])

    def test_the_web_flow_key_read_runs_in_a_dry_run_and_its_assert_waits_for_the_file(self):
        """The 2026-12-08 example failure: the key check read nothing in --check."""
        import yaml

        path = os.path.join(HERE, "..", "..", "ansible/roles/deploy-user/tasks/main.yml")
        with open(path, encoding="utf-8") as fh:
            data = yaml.load(fh, Loader=traps.Loader)
        flat = []
        traps.walk(data, path, None, [], flat)
        tasks = [t for _, t, _, _ in flat]
        read = next(t for t in tasks if t.get("register") == "webflow_fprs")
        self.assertIs(read.get("check_mode"), False)
        check = next(t for t in tasks if "ansible.builtin.assert" in t and "webflow_fprs" in str(t))
        self.assertIn("webflow_fprs.rc == 0", str(check["when"]))
        engine = next(t for t in tasks if t.get("name") == "The staged engine matches deployd/SHA256SUMS")
        self.assertIn("ansible_check_mode", str(engine["when"]))
        install = next(t for t in tasks if t.get("name") == "Install the engine")
        self.assertIn("ansible_check_mode", str(install["when"]))

    def test_the_scaffold_has_no_traps(self):
        self.assertEqual(traps.find_all(os.path.abspath(os.path.join(HERE, "..", ".."))), [])


def tree(files, baseline=None):
    """A scaffold root holding the given relative paths, and the baseline file when given."""
    root = tempfile.mkdtemp()
    for rel, body in files.items():
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(body))
    if baseline is not None:
        os.makedirs(os.path.join(root, "scripts"), exist_ok=True)
        with open(os.path.join(root, traps.BASELINE), "w", encoding="utf-8") as fh:
            fh.write(baseline)
    return root


def units(tasks_yaml, path="ansible/roles/r/tasks/main.yml"):
    return traps.find_unit_outside_shared_task(tree({path: tasks_yaml}))


def text(tasks_yaml, baseline=None):
    return traps.find_text_matches(tree({"ansible/roles/r/tasks/main.yml": tasks_yaml}, baseline))


class UnitOutsideSharedTask(unittest.TestCase):
    """Rule unit-outside-shared-task: a unit is enabled or started only by the shared task."""

    def refused(self, body):
        found = units(body)
        self.assertEqual(len(found), 1, found)
        self.assertIn("unit-outside-shared-task", found[0])

    def test_enabling_with_the_systemd_module_is_refused(self):
        self.refused("""
            - name: Enable
              ansible.builtin.systemd:
                name: x.timer
                enabled: true
        """)

    def test_starting_is_refused_in_each_spelling(self):
        for state in ("started", "restarted"):
            self.refused(f"""
                - name: Start
                  ansible.builtin.systemd:
                    name: x.service
                    state: {state}
            """)

    def test_the_other_service_modules_are_refused(self):
        for mod in ("ansible.builtin.systemd_service", "ansible.builtin.service", "systemd", "ansible.legacy.systemd"):
            self.refused(f"""
                - name: Start
                  {mod}:
                    name: x
                    state: started
            """)

    def test_a_templated_enabled_or_state_is_refused(self):
        self.refused("""
            - name: Maybe
              ansible.builtin.systemd:
                name: x.timer
                enabled: "{{ on | bool }}"
        """)
        self.refused("""
            - name: Maybe
              ansible.builtin.systemd:
                name: x.timer
                state: "{{ 'started' if on else 'stopped' }}"
        """)

    def test_a_free_form_argument_string_is_refused(self):
        self.refused("""
            - name: Old style
              ansible.builtin.service: name=x enabled=yes
        """)

    def test_a_looped_or_blocked_task_is_refused(self):
        self.refused("""
            - name: Block
              when: true
              block:
                - name: Start each
                  ansible.builtin.systemd:
                    name: "{{ item }}"
                    state: started
                  loop: [a, b]
        """)

    def test_a_handler_is_refused(self):
        found = units("""
            - name: Restart x
              ansible.builtin.systemd:
                name: x
                state: restarted
        """, "ansible/roles/r/handlers/main.yml")
        self.assertEqual(len(found), 1)

    def test_a_play_level_task_is_refused(self):
        found = units("""
            - hosts: all
              tasks:
                - name: Start
                  ansible.builtin.systemd:
                    name: x
                    state: started
        """, "ansible/site-x.yml")
        self.assertEqual(len(found), 1)

    def test_a_molecule_file_is_refused(self):
        found = units("""
            - name: Prepare
              hosts: all
              tasks:
                - name: Start
                  ansible.builtin.systemd:
                    name: x
                    enabled: true
        """, "molecule/default/prepare.yml")
        self.assertEqual(len(found), 1)

    def test_a_command_that_runs_systemctl_is_refused(self):
        for line in ("systemctl enable --now x.timer", "systemctl start x", "systemctl restart x && true"):
            self.refused(f"""
                - name: Shell out
                  ansible.builtin.shell: {line}
            """)
        self.refused("""
            - name: Command
              ansible.builtin.command:
                cmd: systemctl enable x.service
        """)

    def test_disabling_stopping_masking_and_reloading_are_allowed(self):
        self.assertEqual(units("""
            - name: Off
              ansible.builtin.systemd:
                name: x.timer
                enabled: false
                state: stopped
            - name: Mask
              ansible.builtin.systemd:
                name: y.service
                masked: true
            - name: Reload
              ansible.builtin.systemd_service:
                daemon_reload: true
            - name: Read
              ansible.builtin.command: systemctl is-active x
        """), [])

    def test_the_shared_task_call_is_allowed(self):
        self.assertEqual(units("""
            - name: Enable
              ansible.builtin.include_role:
                name: systemd-unit
              vars:
                systemd_unit_name: x.timer
                systemd_unit_enabled: true
                systemd_unit_state: started
        """), [])

    def test_the_shared_task_file_itself_is_allowed(self):
        self.assertEqual(units("""
            - name: Set the state
              ansible.builtin.systemd:
                name: "{{ systemd_unit_name }}"
                enabled: true
        """, traps.SHARED_TASK), [])

    def test_a_reason_in_the_escape_marker_waives_one_task(self):
        self.assertEqual(units("""
            - name: Waived
              vars:
                lint_escape_systemd_unit: The unit is started by the installer, outside the play.
              ansible.builtin.systemd:
                name: x
                state: started
        """), [])

    def test_an_empty_or_wrong_escape_marker_waives_nothing(self):
        for marker in ("lint_escape_systemd_unit: ''", "lint_escape_systemd_unit: true",
                       "lint_escape_text_match: A reason for the other rule."):
            self.refused(f"""
                - name: Not waived
                  vars:
                    {marker}
                  ansible.builtin.systemd:
                    name: x
                    state: started
            """)

    def test_a_block_marker_waives_the_tasks_inside(self):
        self.assertEqual(units("""
            - name: Waived block
              vars:
                lint_escape_systemd_unit: A fixture that sets the box up.
              block:
                - name: Start
                  ansible.builtin.systemd:
                    name: x
                    state: started
        """), [])


class TextMatchCondition(unittest.TestCase):
    """Rule text-match-condition: failed_when and changed_when do not read message text."""

    def refused(self, keyword, expression):
        found = text(f"""
            - name: Run
              ansible.builtin.command: x
              register: r
              {keyword}: {expression}
        """)
        self.assertEqual(len(found), 1, (expression, found))
        self.assertIn("text-match-condition", found[0])

    def test_msg_and_stderr_are_refused_in_either_keyword(self):
        for keyword in ("failed_when", "changed_when"):
            for expr in ("r.msg | default('') | length > 0", "r.stderr != ''", "r['stderr'] | length > 0",
                         "r.stderr_lines | length > 0", "r.exception is defined"):
                self.refused(keyword, expr)

    def test_a_quoted_string_tested_with_in_is_refused(self):
        for expr in ("\"'Could not find' in r.msg\"", "\"'already' not in r.stdout\"",
                     "\"'x' in (r.stdout | default(''))\"", "\"'x' in r.stdout or r.rc != 0\""):
            self.refused("failed_when", expr)

    def test_search_match_and_regex_are_refused(self):
        for expr in ("r.stdout is search('ok')", "r.stdout is not match('ok')", "r.stdout | regex_search('ok')",
                     "r.stdout | regex_findall('ok') | length == 0", "r.stdout_lines | select('search', 'ok') | list | length > 0",
                     "r.stdout.startswith('ok')"):
            self.refused("changed_when", expr)

    def test_a_list_of_conditions_is_read_whole(self):
        found = text("""
            - name: Run
              ansible.builtin.command: x
              register: r
              failed_when:
                - r.rc != 0
                - "'not a member' not in r.stderr"
        """)
        self.assertEqual(len(found), 1)

    def test_conditions_on_facts_are_allowed(self):
        self.assertEqual(text("""
            - name: Run
              ansible.builtin.command: x
              register: r
              failed_when: r.rc not in [0, 3]
              changed_when: r.rc == 3 or r.stdout != ''
            - name: Active
              ansible.builtin.command: y
              register: a
              failed_when: a.stdout != 'active'
            - name: Flags
              ansible.builtin.command: z
              changed_when: false
              failed_when: false
        """), [])

    def test_a_reason_in_the_escape_marker_waives_one_task(self):
        self.assertEqual(text("""
            - name: Waived
              ansible.builtin.command: x
              register: r
              vars:
                lint_escape_text_match: The tool prints this sentence and sets no return code for it.
              changed_when: "'removed' in r.stdout"
        """), [])

    def test_an_empty_escape_marker_waives_nothing(self):
        found = text("""
            - name: Not waived
              ansible.builtin.command: x
              register: r
              vars:
                lint_escape_text_match: ''
              changed_when: "'removed' in r.stdout"
        """)
        self.assertEqual(len(found), 1)

    def test_the_baseline_holds_an_older_condition_and_only_that_one(self):
        body = """
            - name: Old
              ansible.builtin.command: x
              register: r
              failed_when: "'gone' in r.msg"
            - name: New
              ansible.builtin.command: y
              register: q
              failed_when: "'gone' in q.msg"
        """
        found = text(body, "ansible/roles/r/tasks/main.yml :: Old :: failed_when\n")
        self.assertEqual(len(found), 1)
        self.assertIn("'New'", found[0])

    def test_a_baseline_line_for_a_condition_that_has_gone_fails(self):
        found = text("""
            - name: Fine
              ansible.builtin.command: x
        """, "# a comment\nansible/roles/r/tasks/main.yml :: Old :: failed_when\n")
        self.assertEqual(len(found), 1)
        self.assertIn("stale entry", found[0])

    def test_the_old_forgiving_failed_when_is_refused(self):
        found = text("""
            - name: Enable
              ansible.builtin.copy:
                dest: /etc/x
              register: e
              failed_when: >-
                e.failed | default(false) and not (ansible_check_mode and
                'Could not find the requested service' in (e.msg | default('')))
        """)
        self.assertEqual(len(found), 1)


class TagsWithoutApply(unittest.TestCase):
    def found(self, body):
        return traps.find_tags_without_apply(tree({"ansible/roles/r/tasks/main.yml": body}))

    def test_tags_on_a_dynamic_include_without_apply_are_refused(self):
        self.assertEqual(len(self.found("""
            - name: Include
              ansible.builtin.include_role:
                name: x
              tags: [docker]
        """)), 1)
        self.assertEqual(len(self.found("""
            - name: Include
              ansible.builtin.include_tasks: y.yml
              tags: [docker]
        """)), 1)

    def test_apply_tags_or_no_tags_are_allowed(self):
        self.assertEqual(self.found("""
            - name: Include
              ansible.builtin.include_role:
                name: x
                apply:
                  tags: [docker]
              tags: [docker]
            - name: Plain
              ansible.builtin.include_role:
                name: x
            - name: Static
              ansible.builtin.import_tasks: y.yml
              tags: [docker]
        """), [])

    def test_apply_without_tags_is_refused(self):
        self.assertEqual(len(self.found("""
            - name: Include
              ansible.builtin.include_role:
                name: x
                apply:
                  become: true
              tags: [docker]
        """)), 1)


if __name__ == "__main__":
    unittest.main()
