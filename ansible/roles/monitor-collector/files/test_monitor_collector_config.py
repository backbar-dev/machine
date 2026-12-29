#!/usr/bin/env python3
"""The collector's configuration, rendered by the role from real and hostile
inventories.

One ansible-playbook run renders collector.json.j2 for every inventory below
(one localhost host each), after the role's own tasks/validate.yml, through a
copy of the role so the template sees the role's defaults at their real
precedence. Each good inventory must give JSON that the collector's Load
accepts (the mirror in monitor_collector_testlib.py), that matches the
inventory exactly, that publishes release IDs and backup age only when asked,
and that carries nothing else from the inventory. Each hostile inventory must
be refused by validate.yml, so no file is written for it. The role's
tasks/main.yml must run the validation before it writes anything.

Set MONITOR_COLLECTOR_SRC to a checkout of backbar-dev/monitor-collector to
also check the mirror of its config rules against internal/config/config.go.

Run: python3 test_monitor_collector_config.py
"""

import copy
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_collector_testlib as lib  # noqa: E402

CANARY = "CANARYc0ffee5ecret"


def app(name, title, services, hosts=()):
    return {"name": name, "title": title, "services": list(services), "hosts": list(hosts)}


# Real shapes: one production server with a gateway and apps with workers, an
# a second, and backbar.run's demonstration host.
SERVER_A_APPS = [
    app("website", "Website", ["orchestrator"], ["server-a.example.org", "handbook.server-a.example.org"]),
    app("gateway", "Sign-in gateway", ["auth"], ["auth.server-a.example.org"]),
    app("planka", "Planka", ["planka", "planka-db"], ["planka.server-a.example.org"]),
    app("sample-app", "sample-app", ["sample-app", "sample-app-worker", "sample-app-beat", "sample-app-db",
                                     "sample-app-redis"], ["sample.server-a.example.org"]),
    app("roster", "Roster", ["roster", "roster-worker", "roster-db"], ["roster.server-a.example.org"]),
    app("sample-mail", "sample-mail", ["sample-mail"], ["sample-mail.server-a.example.org"]),
    app("cms-auth", "CMS sign-in", ["cms-auth"], ["cms.server-a.example.org"]),
    app("fellows", "Fellows (education)", ["fellows", "fellows-db"], ["fellows.server-a.example.org"]),
    app("monitor", "Monitor", ["monitor"], ["monitor.server-a.example.org"]),
]
SERVER_B_APPS = [
    app("website", "Website", ["orchestrator"], ["server-b.example.org"]),
    app("gateway", "Sign-in gateway", ["auth"], ["auth.server-b.example.org"]),
    app("planka", "Planka", ["planka", "planka-db"], ["planka.server-b.example.org"]),
]
DEMO_APPS = [
    app("website", "Website", ["orchestrator"], ["backbar.run", "www.backbar.run"]),
    app("gateway", "Sign-in gateway", ["auth"], ["auth.backbar.run"]),
    app("monitor", "Monitor", ["monitor"], ["monitor.backbar.run"]),
    app("regatta", "Regatta entries", ["regatta", "regatta-worker"], ["regatta.backbar.run"]),
    app("no-hosts", "Background jobs", ["jobs"]),
]

# Values a real inventory carries that must never reach the config.
NOISE = {
    "ansible_host": "203.0.113.9",
    "ansible_user": "admin",
    "notify_ntfy_token": "tk_" + CANARY,
    "notify_ntfy_url": "https://ntfy.example.org/" + CANARY,
    "deploy_repo_url": "git@github.com:someone/" + CANARY + ".git",
    "backup_restic_password": CANARY,
    "fellows_admin_email": CANARY + "@example.org",
}

GOOD = {
    "server-a": dict(NOISE, monitor_collector_apps=SERVER_A_APPS, ansible_architecture="x86_64",
                notify_cis_scan_enabled=True,
                monitor_collector_backups=[{"service": "roster", "limit_hours": 5},
                                           {"service": "sample-app", "limit_hours": 5},
                                           {"service": "planka", "limit_hours": 26}]),
    "server-b": dict(NOISE, monitor_collector_apps=SERVER_B_APPS, ansible_architecture="x86_64"),
    "demo": dict(monitor_collector_apps=DEMO_APPS, ansible_architecture="aarch64",
                 monitor_collector_target_class="live demo host",
                 monitor_collector_publish_backup_age=True, monitor_collector_publish_release_ids=True,
                 monitor_collector_low_volume_threshold=20, notify_cis_scan_enabled="true",
                 monitor_collector_backups=[{"service": "monitor", "limit_hours": 26}]),
    # An INI inventory gives strings; "false" must stay false.
    "strings-false": dict(monitor_collector_apps=SERVER_B_APPS, ansible_architecture="x86_64",
                          monitor_collector_publish_backup_age="false",
                          monitor_collector_publish_release_ids="no", notify_cis_scan_enabled="false"),
    "strings-true": dict(monitor_collector_apps=SERVER_B_APPS, ansible_architecture="x86_64",
                         monitor_collector_publish_backup_age="yes",
                         monitor_collector_publish_release_ids="True"),
    # Detailed publishing needs a collector that knows it.
    "details": dict(monitor_collector_apps=SERVER_B_APPS, ansible_architecture="x86_64",
                    monitor_collector_publish_details="true", monitor_collector_version="0.6.1",
                    monitor_collector_checksums={"0.6.1": {"amd64": "sha256:" + "a" * 64}}),
    "explained": dict(monitor_collector_apps=[dict(app("web", "Web", ["web"]), purpose="People book a room here.",
                                                   backup={"applies": False, "note": "It holds no data."}, identity={"applies": True})],
                      ansible_architecture="x86_64", monitor_collector_publish_details=True, monitor_collector_version="0.7.0",
                      monitor_collector_checksums={"0.7.0": {"amd64": "sha256:" + "a" * 64}}),
    # An older collector would refuse what explains an app, so it is not written.
    "audit-rules": dict(monitor_collector_apps=SERVER_B_APPS, ansible_architecture="x86_64",
                        monitor_collector_publish_details=True, monitor_collector_version="0.7.0", baseline_cis_l2_audit_rules=True,
                        monitor_collector_checksums={"0.7.0": {"amd64": "sha256:" + "a" * 64}}),
    "audit-rules-no-auditd": dict(monitor_collector_apps=SERVER_B_APPS, ansible_architecture="x86_64",
                                  monitor_collector_publish_details=True, monitor_collector_version="0.7.0", baseline_cis_l2_audit_rules=True,
                                  os_auditd_enabled=False, monitor_collector_checksums={"0.7.0": {"amd64": "sha256:" + "a" * 64}}),
    "explained-old-collector": dict(monitor_collector_apps=[dict(app("web", "Web", ["web"]), purpose="People book a room here.")],
                                    ansible_architecture="x86_64", monitor_collector_publish_details=True, monitor_collector_version="0.6.1",
                                    monitor_collector_checksums={"0.6.1": {"amd64": "sha256:" + "a" * 64}}),
    # An INI inventory gives the hours as a string; the config holds a number.
    "string-hours": dict(monitor_collector_apps=SERVER_B_APPS, ansible_architecture="x86_64",
                         monitor_collector_backups=[{"service": "planka", "limit_hours": "26"}]),
    "one-app": dict(monitor_collector_apps=[app("monitor", "Monitor", ["monitor"])], ansible_architecture="x86_64"),
    "fifty-apps": dict(ansible_architecture="x86_64", monitor_collector_apps=[
        app(f"app{i}", f"App {i}", [f"app{i}"], [f"app{i}.example.org"]) for i in range(50)]),
    "ten-hosts": dict(ansible_architecture="x86_64", monitor_collector_apps=[
        app("website", "Website", ["web"], [f"h{i}.example.org" for i in range(10)])]),
    "max-name": dict(ansible_architecture="x86_64", monitor_collector_apps=[
        app("a" + "b" * 39, "A" + "b" * 59, ["s" + "t" * 39], ["x" * 63 + ".example.org"])]),
}


def with_app(**over):
    a = dict(app("website", "Website", ["web"], ["example.org"]), **over)
    return {"monitor_collector_apps": [a], "ansible_architecture": "x86_64"}


BAD = {
    "details-old-collector": {"monitor_collector_apps": [app("web", "Web", ["web"])], "ansible_architecture": "x86_64",
                              "monitor_collector_publish_details": True, "monitor_collector_version": "0.4.1"},
    "apps-empty": {"monitor_collector_apps": [], "ansible_architecture": "x86_64"},
    "apps-missing": {"ansible_architecture": "x86_64"},
    "apps-string": {"monitor_collector_apps": "website", "ansible_architecture": "x86_64"},
    "apps-mapping": {"monitor_collector_apps": {"website": {"services": ["web"]}}, "ansible_architecture": "x86_64"},
    "apps-51": {"ansible_architecture": "x86_64", "monitor_collector_apps": [
        app(f"app{i}", f"App {i}", [f"app{i}"]) for i in range(51)]},
    "apps-duplicate": {"ansible_architecture": "x86_64", "monitor_collector_apps": [
        app("web", "Web", ["web"]), app("web", "Web two", ["web2"])]},
    "name-slash": with_app(name="roster/db"),
    "name-dotdot": with_app(name="../etc"),
    "name-upper": with_app(name="Roster"),
    "name-space": with_app(name="my app"),
    "name-leading-digit": with_app(name="1app"),
    "name-long": with_app(name="a" * 41),
    "name-empty": with_app(name=""),
    "name-number": with_app(name=123),
    "name-missing": {"monitor_collector_apps": [{"title": "Web", "services": ["web"]}], "ansible_architecture": "x86_64"},
    "title-script": with_app(title="<script>alert(1)</script>"),
    "title-quote": with_app(title='Web", "x": "y'),
    "title-newline": with_app(title="Web\nsite"),
    "title-long": with_app(title="A" * 61),
    "service-slash": with_app(services=["roster/db"]),
    "service-upper": with_app(services=["Web"]),
    "services-string": with_app(services="web"),
    "services-empty": with_app(services=[]),
    "purpose-fragment": with_app(purpose="rooms"),
    "purpose-markup": with_app(purpose="People <b>book</b>."),
    "backup-no-reason": with_app(backup={"applies": False}),
    "backup-word": with_app(backup={"applies": "sometimes"}),
    "identity-extra": with_app(identity={"applies": True, "mode": "x"}),
    "host-ipv4": with_app(hosts=["203.0.113.7"]),
    "host-private-ip": with_app(hosts=["10.0.0.5"]),
    "host-ipv6": with_app(hosts=["::1"]),
    "host-ipv6-bracket": with_app(hosts=["[2001:db8::1]"]),
    "host-upper": with_app(hosts=["Roster.Example.org"]),
    "host-port": with_app(hosts=["example.org:8443"]),
    "host-path": with_app(hosts=["example.org/admin"]),
    "host-scheme": with_app(hosts=["https://example.org"]),
    "host-wildcard": with_app(hosts=["*.example.org"]),
    "host-trailing-dot": with_app(hosts=["example.org."]),
    "host-underscore": with_app(hosts=["my_app.example.org"]),
    "host-space": with_app(hosts=["example .org"]),
    "host-empty": with_app(hosts=[""]),
    "host-label-64": with_app(hosts=["x" * 64 + ".example.org"]),
    # A string where a list belongs: a Jinja loop would walk its letters,
    # and every letter is a valid host name.
    "hosts-string": with_app(hosts="example.org"),
    "hosts-string-one-label": with_app(hosts="monitor"),
    "services-string-one-letter": with_app(services="w"),
    "hosts-11": with_app(hosts=[f"h{i}.example.org" for i in range(11)]),
    "backup-slash": dict(with_app(), monitor_collector_backups=[{"service": "a/b", "limit_hours": 26}]),
    "backup-zero": dict(with_app(), monitor_collector_backups=[{"service": "web", "limit_hours": 0}]),
    "backup-text-hours": dict(with_app(), monitor_collector_backups=[{"service": "web", "limit_hours": "daily"}]),
    "backups-string": dict(with_app(), monitor_collector_backups="web"),
    "backup-extra-key": dict(with_app(), monitor_collector_backups=[{"service": "web", "limit_hours": 26, "path": "/srv"}]),
    "target-unknown": dict(with_app(), monitor_collector_target_class="production"),
    "threshold-low": dict(with_app(), monitor_collector_low_volume_threshold=3),
    "threshold-text": dict(with_app(), monitor_collector_low_volume_threshold="many"),
}

PLAY = """
- hosts: all
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: monitor-collector
        tasks_from: validate.yml
    - ansible.builtin.include_role:
        name: monitor-collector
        tasks_from: test-render.yml
"""

# Rendering without validation, to prove the template's own escaping.
PLAY_RAW = """
- hosts: all
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: monitor-collector
        tasks_from: test-render.yml
"""

RENDER_TASK = """
- name: Render the collector's configuration for the test
  ansible.builtin.template:
    src: collector.json.j2
    dest: "{{ mc_test_out }}/{{ inventory_hostname }}.json"
    mode: "0600"
"""


def render(play, cases):
    tmp = tempfile.mkdtemp(prefix="mc-config-")
    roles = os.path.join(tmp, "roles")
    shutil.copytree(lib.ROLE, os.path.join(roles, "monitor-collector"))
    with open(os.path.join(roles, "monitor-collector", "tasks", "test-render.yml"), "w") as f:
        f.write(RENDER_TASK)
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    hosts = {name: lib.local_host(monitor_collector_enabled=True, mc_test_out=out, **copy.deepcopy(v))
             for name, v in cases.items()}
    rc, rows, log, _ = lib.run_playbook(play, {"all": {"hosts": hosts}}, roles_path=roles)
    files = {}
    for name in cases:
        p = os.path.join(out, name + ".json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                files[name] = f.read()
    return rc, rows, log, files


class Rendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.isfile(os.path.join(lib.ROLE, "tasks", "validate.yml")):
            raise AssertionError("the role keeps its inventory checks in tasks/validate.yml, "
                                 "imported first by tasks/main.yml (the tests run it alone)")
        cls.rc, cls.rows, cls.log, cls.files = render(PLAY, dict(GOOD, **BAD))
        cls.parsed = {}
        for name in GOOD:
            if name in cls.files:
                try:
                    cls.parsed[name] = json.loads(cls.files[name])
                except ValueError:
                    pass

    def cfg(self, name):
        self.assertTrue(name in self.files, f"{name}: no configuration was rendered\n{self.failure(name)}")
        self.assertTrue(name in self.parsed, f"{name}: not valid JSON:\n{self.files[name][:2000]}")
        return self.parsed[name]

    def failure(self, name):
        return "\n".join(f"{r['task']}: {r['msg']}" for r in self.rows if r["host"] == name and r["status"] == "failed")

    # ---- good inventories

    def test_good_inventories_are_accepted_by_the_collector(self):
        for name in GOOD:
            with self.subTest(name):
                self.assertEqual(lib.collector_errors(self.cfg(name)), [])

    def test_fixed_values(self):
        for name in GOOD:
            with self.subTest(name):
                c = self.cfg(name)
                self.assertEqual(c["schema"], lib.SCHEMA)
                self.assertEqual(c["out_dir"], lib.PUBLIC)
                self.assertEqual(c["state_dir"], lib.STATE)
                self.assertEqual(c["sample_interval_seconds"], 30)
                self.assertEqual(c["keep_snapshots"], 5)
                self.assertEqual(c["compose_project"], "deploy")
                self.assertEqual(c["disks"], [{"label": "data volume", "path": "/"}])
                self.assertEqual(c["generic_accounts"], ["deploy", "admin", "ubuntu"])

    def test_apps_are_the_inventory_exactly(self):
        for name, inv in GOOD.items():
            with self.subTest(name):
                got = self.cfg(name)["apps"]
                want = inv["monitor_collector_apps"]
                self.assertEqual([a["name"] for a in got], [a["name"] for a in want], "no app added or dropped")
                for g, w in zip(got, want):
                    self.assertEqual(g["title"], w["title"])
                    self.assertEqual(g["services"], w["services"])
                    self.assertEqual(g.get("hosts") or [], w.get("hosts") or [])

    def test_backups_are_the_inventory_exactly(self):
        for name, inv in GOOD.items():
            with self.subTest(name):
                want = [{"service": b["service"], "limit_hours": int(b["limit_hours"])}
                        for b in inv.get("monitor_collector_backups", [])]
                self.assertEqual(self.cfg(name).get("backups") or [], want)

    def test_target_class(self):
        self.assertEqual(self.cfg("server-a")["target_class"], "live host")
        self.assertEqual(self.cfg("demo")["target_class"], "live demo host")

    def test_publishing_only_when_asked(self):
        off = {"backup_age": False, "release_ids": False}
        for name in ("server-a", "server-b", "one-app", "strings-false"):
            with self.subTest(name):
                self.assertEqual(self.cfg(name)["publish"], off)
        self.assertEqual(self.cfg("demo")["publish"], {"backup_age": True, "release_ids": True})
        self.assertEqual(self.cfg("strings-true")["publish"], {"backup_age": True, "release_ids": True})
        # Written only when it is on: a collector before 0.6.0 refuses the field.
        self.assertEqual(self.cfg("details")["publish"], dict(off, details=True))

    def test_the_settings_that_texts_depend_on(self):
        for name, on in (("explained", False), ("audit-rules", True), ("audit-rules-no-auditd", False)):
            self.assertEqual(self.cfg(name)["settings"], {"baseline_cis_l2_audit_rules": on}, name)
        self.assertNotIn("settings", self.cfg("explained-old-collector"))

    def test_low_volume_threshold(self):
        self.assertEqual(self.cfg("server-a")["traffic"]["low_volume_threshold"], 10)
        self.assertEqual(self.cfg("demo")["traffic"]["low_volume_threshold"], 20)

    def test_sources(self):
        want = {
            "proc_root": "/proc", "cgroup_root": "/sys/fs/cgroup", "docker_root": "/var/lib/docker",
            "conformance": "/var/lib/vps-conformance/last.json",
            "deploy_history": "/var/lib/vps-deploy/history",
            "deploy_journal": lib.RUNDIR + "/deploy-journal.json",
            "site_applied": "/var/lib/vps-site-applied",
            "backup_stamps": "/var/lib/vps-backup/success",
            "passwd_file": "/etc/passwd", "machine_id": "/etc/machine-id",
            "records_dir": "/opt/deploy/evidence/records",
            "job_results": "/var/lib/vps-notify/job-results",
            "interventions": "/var/lib/vps-notify/interventions.jsonl",
            "caddy_access_log": "/var/lib/docker/volumes/deploy_caddy_logs/_data/access.log",
        }
        for name in GOOD:
            with self.subTest(name):
                s = self.cfg(name)["sources"]
                for k, v in want.items():
                    self.assertEqual(s.get(k), v, k)

    def test_no_source_is_read_from_the_published_folder(self):
        # A raw input under out_dir would be served by Monitor as it is.
        for name in GOOD:
            with self.subTest(name):
                c = self.cfg(name)
                paths = [v for k, v in c["sources"].items() if isinstance(v, str) and v.startswith("/")]
                for x in c["sources"].get("xccdf") or []:
                    paths += [v for v in x.values() if isinstance(v, str) and v.startswith("/")]
                paths.append(c["state_dir"])
                for p in paths:
                    self.assertNotIn("..", p.split("/"), p)
                    self.assertFalse(os.path.normpath(p).startswith(lib.PUBLIC.rstrip("/") + "/")
                                     or os.path.normpath(p) == lib.PUBLIC, f"{p} is inside {lib.PUBLIC}")

    def test_cis_scan_source_follows_the_scan_switch(self):
        server_a = self.cfg("server-a")["sources"].get("xccdf") or []
        self.assertEqual(len(server_a), 1)
        x = server_a[0]
        self.assertEqual(x["dir"], "/var/lib/vps-notify/cis-scan")
        self.assertEqual(x["target_class"], "live host")
        self.assertEqual(x["arch"], "x86_64")
        demo = self.cfg("demo")["sources"].get("xccdf") or []
        self.assertEqual(len(demo), 1)
        self.assertEqual(demo[0]["arch"], "aarch64")
        self.assertEqual(demo[0]["target_class"], "live demo host")
        for name in ("server-b", "strings-false", "one-app"):
            with self.subTest(name):
                self.assertEqual(self.cfg(name)["sources"].get("xccdf") or [], [])

    def test_nothing_else_from_the_inventory(self):
        for name in GOOD:
            with self.subTest(name):
                text = self.files[name]
                self.assertNotIn(CANARY, text)
                self.assertNotIn("203.0.113.9", text)
                self.assertNotRegex(text, r"\b\d{1,3}(\.\d{1,3}){3}\b", "an IP address in the configuration")

    # ---- hostile inventories

    def test_hostile_inventories_are_refused_before_writing(self):
        for name in BAD:
            with self.subTest(name):
                self.assertFalse(name in self.files, f"{name} was written:\n{self.files.get(name, '')[:600]}")
                failed = [r for r in self.rows if r["host"] == name and r["status"] == "failed"]
                self.assertTrue(failed, f"{name} did not fail")
                self.assertIn(lib.short(failed[0]["action"]), ("assert", "fail"),
                              f"{name} failed by accident in {failed[0]['task']}, not by a check: {failed[0]['msg']}")


class Escaping(unittest.TestCase):
    """The template writes JSON with a JSON encoder, so even values that the
    validation would refuse cannot break out of their strings."""

    def test_template_uses_a_json_encoder(self):
        with open(os.path.join(lib.ROLE, "templates", "collector.json.j2"), encoding="utf-8") as f:
            text = f.read()
        self.assertRegex(text, r"\|\s*to_(nice_)?json\b")

    def test_awkward_strings_stay_inside_their_strings(self):
        title = 'a"b\\c\n},{"name":"x'
        rc, rows, log, files = render(PLAY_RAW, {"raw": {
            "ansible_architecture": "x86_64",
            "monitor_collector_apps": [app("web", title, ["web"], ['h"ost'])]}})
        self.assertIn("raw", files, log[-3000:])
        c = json.loads(files["raw"])
        self.assertEqual(len(c["apps"]), 1)
        self.assertEqual(c["apps"][0]["title"], title)
        self.assertEqual(c["apps"][0]["hosts"], ['h"ost'])


class Order(unittest.TestCase):
    def test_validation_comes_before_every_write(self):
        rows = lib.flatten()
        val = [i for i, r in enumerate(rows) if r["module"] in ("import_tasks", "include_tasks")
               and "validate.yml" in str(r["args"])]
        self.assertTrue(val, "tasks/main.yml must import validate.yml")
        before, after = lib.tasks_with_end_role()
        on = after + [r for r in before if lib.guarded_on(r["when"])]
        early = [r["task"].get("name", r["module"]) for r in on
                 if r["module"] in lib.WRITERS and rows.index(r) < val[0]]
        self.assertEqual(early, [], "these writes come before the validation")

    def test_template_task(self):
        t = [r for r in lib.flatten() if r["module"] == "template"
             and str(r["args"].get("src", "")).endswith("collector.json.j2")]
        self.assertEqual(len(t), 1)
        a = t[0]["args"]
        self.assertEqual(a.get("dest"), lib.CONFIG)
        self.assertEqual(a.get("owner"), "root")
        self.assertEqual(a.get("group"), "root")
        self.assertEqual(lib.mode_value(a.get("mode")), 0o600)
        self.assertNotIn("validate", a, "the collector has no check-only mode; validate.yml is the check")


@unittest.skipUnless(os.environ.get("MONITOR_COLLECTOR_SRC"), "set MONITOR_COLLECTOR_SRC to the collector checkout")
class MirrorMatchesTheCollector(unittest.TestCase):
    """The Python mirror of the config rules matches config.go."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.environ["MONITOR_COLLECTOR_SRC"], "internal", "config", "config.go")) as f:
            cls.go = f.read()

    def test_regexes(self):
        for var, mine in (("nameRe", lib.NAME_RE), ("labelRe", lib.LABEL_RE),
                          ("suiteRe", lib.SUITE_RE), ("hostRe", lib.HOST_RE)):
            m = re.search(var + r"\s*=\s*regexp\.MustCompile\(`([^`]*)`\)", self.go)
            self.assertTrue(m, var)
            self.assertEqual(m.group(1), mine, var)

    def test_fields(self):
        for struct, keys in lib.KEYS.items():
            m = re.search(r"type " + struct + r" struct \{(.*?)\n\}", self.go, re.S)
            self.assertTrue(m, struct)
            tags = re.findall(r'json:"([a-z_]+)(,omitempty)?"', m.group(1))
            # The mirror may leave out a field that the collector does not need.
            self.assertLessEqual({t for t, optional in tags if not optional}, set(keys), struct)
            self.assertLessEqual(set(keys), {t for t, _ in tags}, struct)

    def test_target_classes(self):
        m = re.search(r"TargetClasses = map\[string\]bool\{(.*?)\}", self.go, re.S)
        self.assertEqual(set(re.findall(r'"([^"]+)":', m.group(1))), lib.TARGET_CLASSES)


class CaddyLogPath(unittest.TestCase):
    """Caddy's access log is read on the HOST, in the caddy_logs volume of the
    Compose project the collector names, never at Caddy's own in-container
    path (/var/log/caddy/access.log)."""

    def test_host_volume_path_of_the_compose_project(self):
        with open(os.path.join(lib.ROLE, "templates", "collector.json.j2")) as f:
            tpl = f.read()
        self.assertNotIn("/var/log/caddy", tpl)
        # The deploy wrapper's project name, which names the volume.
        with open(os.path.join(lib.ROOT, "ansible", "roles", "deploy-user", "templates", "vps-deploy.j2")) as f:
            self.assertIn("export COMPOSE_PROJECT_NAME=deploy", f.read())
        self.assertIn("'caddy_access_log': '/var/lib/docker/volumes/' ~ project ~ '_caddy_logs/_data/access.log'", tpl)
        self.assertIn("'compose_project': project,", tpl)


if __name__ == "__main__":
    unittest.main(verbosity=2)

