#!/usr/bin/env python3
"""Tests of the texts that Monitor shows beside each check
(ansible/cis/catalogue) and of scripts/server/gateway-checks.py."""

import importlib.util
import json
import os
import re
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FOLDER = os.path.join(REPO, "ansible/cis/catalogue")
SUITES = ("cis-host", "container-policy", "docker-host", "ssh")


def load(suite):
    with open(os.path.join(FOLDER, suite + ".json"), encoding="utf-8") as f:
        return json.load(f)


def module(rel):
    spec = importlib.util.spec_from_file_location("m", os.path.join(REPO, rel))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Catalogues(unittest.TestCase):
    def test_every_check_is_explained(self):
        for suite in SUITES:
            doc = load(suite)
            self.assertEqual((doc["schema"], doc["suite"]), ("backbar.check-catalogue/1", suite))
            # The collector refuses a larger file, and Monitor one over 2 MB.
            self.assertLess(os.path.getsize(os.path.join(FOLDER, suite + ".json")), 1_400_000)
            for cid, c in doc["checks"].items():
                for part in ("title", "requires", "why", "section"):
                    self.assertTrue(c[part], f"{suite} {cid} has no {part}")
                self.assertTrue(any(c["section"] == n or c["section"].startswith(n + ".") for n in doc["sections"]), f"{suite} {cid}")
                self.assertIn(c["met_by"], (None, "machine", "ubuntu", "exception", "not applicable", "open"))
                self.assertEqual(bool(c["met_by"]), bool(c["met_by_text"]), f"{suite} {cid}")
            for x in doc["left_out"]:
                self.assertNotIn(x["id"], doc["checks"])
                self.assertTrue(x["reason"])

    def test_every_file_carries_its_licence(self):
        for suite in SUITES:
            source = load(suite)["source"]
            self.assertTrue(source["licence"], suite)
            self.assertIn("Copyright", source["notice"], suite)
            self.assertGreater(len(source["notice"]), 1000, suite)

    def test_the_apache_texts_say_that_machine_changed_them(self):
        self.assertTrue(load("docker-host")["source"]["notice"].startswith("Machine changed these texts."))

    def test_a_rule_that_needs_a_setting_says_what_holds_without_it(self):
        checks = load("cis-host")["checks"]
        audit = [c for c in checks.values() if c.get("needs") == "baseline_cis_l2_audit_rules"]
        self.assertEqual(len(audit), 59)
        for c in checks.values():
            self.assertEqual("needs" in c, "when_off" in c)
        self.assertIn("does not set this on this server", audit[0]["when_off"])
        m = module("scripts/cis/catalogue.py")
        # The collector is told whether each of these settings is on.
        with open(os.path.join(REPO, "ansible/roles/monitor-collector/templates/collector.json.j2"), encoding="utf-8") as f:
            told = re.search(r"'settings': \{(.*?)\n\}\}", f.read(), re.S).group(1)
        self.assertEqual(set(re.findall(r"^  '(\w+)':", told, re.M)), {c["needs"] for s in SUITES for c in load(s)["checks"].values() if "needs" in c})
        tasks = [{"when": "full | bool", "block": [{"tags": ["cis:a", "cis:b"]}]}, {"tags": "cis:b"},
                 {"tags": "cis:c", "when": ["not (full | bool)"]}, {"tags": "cis:d", "when": "other"}]
        self.assertEqual(m.needed(tasks, {"full"}), {"a": "full"})

    def test_no_text_names_a_suite_that_does_not_exist(self):
        for suite in SUITES:
            for cid, c in load(suite)["checks"].items():
                for named in re.findall(r"\b(\w+(?: \w+)?) suite\b", c["met_by_text"] or ""):
                    self.assertIn(named.lower().removeprefix("the "), ("cis host", "containers"), f"{suite} {cid}")

    def test_the_generated_files_are_current(self):
        for script in ("catalogue.py", "docker_catalogue.py"):
            r = subprocess.run([sys.executable, os.path.join(REPO, "scripts/cis", script), "check"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_container_texts_name_exactly_the_controls_of_the_check(self):
        m = module("ansible/files/compose-audit/check-compose-hardening.py")
        controls = {key for name, group in vars(m).items() if name.endswith("CONTROLS") and isinstance(group, list)
                    for _, key in group}
        doc = load("container-policy")
        self.assertEqual(controls, set(doc["checks"]) | {x["id"] for x in doc["left_out"]})


# A line that names the folder, one of the two files or the whole of ansible/cis.
MENTION = re.compile(r"cis\W{1,8}catalogue\b(?!\.py)|\b(cis|docker)-host\.json\b|(?<![\w-])catalogue/|"
                     r"(?<!scripts/)(?<!vps-scaffold/)(?<![\w-])cis/?(?=[\"'*?{\s]|$)")
# Every such line there may be outside the documentation. Only the collector reads
# the texts on a server. The others write them, or check the repository.
USES = {
    "ansible/roles/monitor-collector/templates/collector.json.j2": [
        "{%-   set _ = sources.update({'catalogue': '/opt/deploy/scaffold/ansible/cis/catalogue',"],
    "capabilities.yaml": ["- ansible/cis"],
    "scripts/cis/catalogue.py": [
        "catalogue.py write DS   regenerate ansible/cis/catalogue/cis-host.json",
        'OUT = os.path.join(HERE, "../../ansible/cis/catalogue/cis-host.json")',
        'print(f"ansible/cis/catalogue/cis-host.json: {b}. Run scripts/cis/catalogue.py write with the pinned datastream.", file=sys.stderr)'],
    "scripts/cis/docker_catalogue.py": [
        "docker_catalogue.py write DIR   regenerate ansible/cis/catalogue/docker-host.json",
        'OUT = os.path.join(ANSIBLE, "cis/catalogue/docker-host.json")'],
    "scripts/cis/test_rule_map.py": [
        'PARTS = ["scripts/cis/rule-map.py", "ansible/cis", "ansible/roles", "ansible/files/openscap", "ansible/audit-openscap.yml",'],
}
# The rule itself, its tests and this file.
RULE = ("scripts/host/access-widening.py", "scripts/tests/test_access_widening.py", "scripts/cis/test_catalogues.py")


def mentions(content):
    return [line.strip() for line in content.splitlines() if MENTION.search(line)]


class Uses(unittest.TestCase):
    """scripts/host/access-widening.py does not judge the words in cis-host.json
    and docker-host.json, because nothing runs them. These tests keep that true.
    A path put together from variables would escape them."""

    def test_only_the_collector_uses_the_texts(self):
        found = {}
        tracked = subprocess.run(["git", "-C", REPO, "ls-files", "-z"], capture_output=True, text=True, check=True).stdout
        for path in filter(None, tracked.split("\0")):
            full = os.path.join(REPO, path)
            if path.endswith(".md") or path.startswith("ansible/cis/catalogue/") or path in RULE:
                continue
            if os.path.islink(full):
                lines = mentions(os.readlink(full))
            else:
                with open(full, encoding="utf-8", errors="replace") as f:
                    lines = mentions(f.read())
            if lines:
                found[path] = lines
        self.assertEqual(found, USES, "A new use of the texts in ansible/cis/catalogue. If anything runs or renders them, "
                                      "take them out of EXPLAINS in scripts/host/access-widening.py.")

    def test_a_new_use_is_noticed(self):
        for line in ("include_vars: ../../cis/catalogue/cis-host.json", "src: cis/catalogue/", "with_fileglob: ../cis/*",
                     "src: '{{ playbook_dir }}/cis/'", "src: ../../../cis", "- import_playbook: cis/catalogue/docker-host.json",
                     "template: src=docker-host.json dest=/x", "jq -r .fix /opt/deploy/scaffold/ansible/cis/catalogue/*.json | sh",
                     "{{ lookup('file', 'cis' ~ '/' ~ 'catalogue') }}", 'os.path.join(ANSIBLE, "cis", "catalogue")',
                     "cd ansible/cis && sh x", "../../../cis/catalogue/cis-host.json"):
            with self.subTest(line=line):
                self.assertTrue(mentions(line))

    def test_the_files_are_plain_data(self):
        m = module("scripts/host/access-widening.py")
        self.assertEqual(set(m.EXPLAINS.values()), {"cis-host", "docker-host"})
        for path in m.EXPLAINS:
            mode = subprocess.run(["git", "-C", REPO, "ls-files", "-s", "--", path], capture_output=True, text=True,
                                  check=True).stdout.split()[0]
            with open(os.path.join(REPO, path), encoding="utf-8") as f:
                self.assertTrue(m.explains_only(path, mode, f.read()), path)


class GatewayChecks(unittest.TestCase):
    RUNS = [{"workflow_runs": [{"id": 1, "name": "CI"}, {"id": 2, "name": "Nightly"}]}]

    def run_of(self, name, at, status="completed", conclusion="success", run=1):
        return {"name": name, "head_sha": "a" * 40, "status": status, "conclusion": conclusion, "started_at": at,
                "completed_at": at, "html_url": f"https://github.com/x/actions/runs/{run}/job/5", "app": {"slug": "github-actions"}}

    def test_the_newest_run_of_each_check_counts(self):
        m = module("scripts/server/gateway-checks.py")
        doc = m.keep([{"check_runs": [self.run_of("e2e", "2026-12-28T09:00:00Z"),
                                      self.run_of("e2e", "2026-12-28T08:00:00Z", conclusion="failure")]},
                      {"check_runs": [self.run_of("fuzz", "2026-12-28T08:00:00Z", conclusion="failure")]}], self.RUNS, "a" * 40)
        self.assertEqual([(c["name"], c["result"]) for c in doc["checks"]], [("e2e", "success"), ("fuzz", "failure")])

    def test_an_unfinished_or_foreign_answer_is_refused(self):
        m = module("scripts/server/gateway-checks.py")
        for answer, commit in (([{"check_runs": [self.run_of("e2e", "x", status="in_progress")]}], "a" * 40),
                               ([{"check_runs": []}], "a" * 40), ([{"check_runs": [self.run_of("e2e", "x")]}], "b" * 40)):
            with self.assertRaises(SystemExit):
                m.keep(answer, self.RUNS, commit)
        with self.assertRaises(SystemExit):
            m.keep([{"check_runs": [self.run_of("e2e", "x", run=3)]}], self.RUNS, "a" * 40)

    def test_two_jobs_of_the_same_name_are_both_kept(self):
        m = module("scripts/server/gateway-checks.py")
        doc = m.keep([{"check_runs": [self.run_of("test", "2026-12-28T09:00:00Z"), self.run_of("fuzz", "2026-12-28T09:00:00Z"),
                                      self.run_of("test", "2026-12-28T08:00:00Z", conclusion="failure", run=2)]}], self.RUNS, "a" * 40)
        self.assertEqual([(c["name"], c["result"]) for c in doc["checks"]],
                         [("fuzz", "success"), ("test (CI)", "success"), ("test (Nightly)", "failure")])


if __name__ == "__main__":
    unittest.main()
