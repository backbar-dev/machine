#!/usr/bin/env python3
"""Tests for three holds in scripts/server/check-app-declarations.py, written
from the design rather than the implementation:

  Check 1  an app that says GATEWAY_SENDS_TEAM=true must also say
           GATEWAY_ASSERTION=enforce, read from each service's environment in
           the resolved stack;
  Check 2  Interlock's build label (org.backbar.gateway.build: demo or
           standard) must agree with the server's demo marker in
           ansible/inventory.yml.

The check runs as a subprocess against throwaway server repos, with a label
fixture (--labels FILE) or with a stub docker on PATH (--labels local and
registry), and its exit code (0 clean, 1 held, 2 cannot run), holds file and
output are read. The marker name is taken from the script's DEMO_MARKER, so a
rename touches one line there.

    python3 -I scripts/tests/test_gateway_settings_and_build.py

The production-shape case needs docker compose and is skipped without it.
"""
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CHECK = REPO / "scripts" / "server" / "check-app-declarations.py"
SHAPES = REPO / "docker" / "tests" / "fixtures" / "server-shapes"

_spec = importlib.util.spec_from_file_location("check_app_declarations", CHECK)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
DEMO_MARKER = getattr(_mod, "DEMO_MARKER", None)

DECL = "org.vps-app-kit.declaration"
BUILD = "org.backbar.gateway.build"
NOTES = "ghcr.io/example-org/notes:main@sha256:" + "a" * 64
NOTES2 = "ghcr.io/example-org/notes-jobs:main@sha256:" + "e" * 64
BOARD = "ghcr.io/example-org/board:main@sha256:" + "b" * 64
AUTH = "ghcr.io/example-org/interlock:main@sha256:" + "d" * 64
THIRD = "docker.io/library/thirdparty:1@sha256:" + "f" * 64
PG = "postgres:17@sha256:" + "c" * 64
CANARY = "canary-7Qx9-must-never-be-printed"

HAVE_COMPOSE = bool(shutil.which("docker")) and subprocess.run(
    ["docker", "compose", "version"], capture_output=True).returncode == 0


def declaration(**over):
    d = {"card_pages": [], "card_roles": [], "data_class": "personal", "hard_unconfirmed": [], "members": [],
         "name": "notes", "network": [], "outbound": [], "public": [], "roles": [], "schema": 1, "smtp": "",
         "webhooks": []}
    d.update(over)
    return json.dumps(d, separators=(",", ":"))


CADDY = """# scaffold-lint: public -- a test site
{app}.{{$DOMAIN}} {{
\treverse_proxy {app}:8080
}}
"""

# A stub docker: answers `compose config`, `image inspect` and `buildx
# imagetools inspect` from state.json, where each image maps to a list of
# per-platform label maps (null for an image with no labels).
STUB = r'''#!{python}
import json, sys
state = json.load(open({state!r}))
args = sys.argv[1:]
open({log!r}, "a").write(json.dumps(args) + "\n")
if args[:2] == ["compose", "config"]:
    print(json.dumps(state["compose"])); sys.exit(0)
def by_digest(ref):
    name, at, digest = ref.partition("@")
    if at and ":" in name.rsplit("/", 1)[-1]:
        name = name.rsplit(":", 1)[0]
    return name + at + digest
ref = args[-1]
if args[:2] == ["image", "inspect"]:
    found = [v for k, v in state["labels"].items() if by_digest(k) == ref or k == ref]
    if not found: sys.exit(1)
    print(json.dumps(found[0][0])); sys.exit(0)
if args[:3] == ["buildx", "imagetools", "inspect"]:
    if ref not in state["labels"]: sys.exit(1)
    plats = state["labels"][ref]
    if len(plats) == 1:
        print(json.dumps({{"config": {{"Labels": plats[0]}}}}))
    else:
        print(json.dumps({{f"linux/p{{i}}": {{"config": {{"Labels": p}}}} for i, p in enumerate(plats)}}))
    sys.exit(0)
sys.exit(1)
'''


class Server:
    """A server repo with three apps: notes (a web service, a worker and a
    database), board, and auth (Interlock). self.config is the resolved stack
    handed over with --compose-config; self.labels the label fixture."""

    def __init__(self, tmp, marker=None, inventory=True, data_class="personal"):
        self.tmp = Path(tmp)
        self.root = self.tmp / "server"
        self.root.mkdir(parents=True)
        if inventory:
            text = "all:\n  hosts:\n    prod:\n      ansible_host: 192.0.2.1\n"
            if data_class:
                text += f"      provision_data_class: {data_class}\n"
            self.write("ansible/inventory.yml", text + (marker or ""))
        self.write(".scaffold-server.yml", "first_party_owners: example-org\n")
        self.write("apps/notes/docker-compose.yml",
                   f"services:\n  notes:\n    image: {NOTES}\n  notes-worker:\n    image: {NOTES}\n"
                   f"  notes-db:\n    image: {PG}\n")
        self.write("apps/board/docker-compose.yml", f"services:\n  board:\n    image: {BOARD}\n")
        self.write("apps/auth/docker-compose.yml", f"services:\n  auth:\n    image: {AUTH}\n")
        for a in ("notes", "board", "auth"):
            self.write(f"apps/{a}/{a}.caddy", CADDY.format(app=a))
        self.config = {"name": "deploy", "services": {
            "notes": {"image": NOTES, "environment": {"APP_NAME": "notes"}},
            "notes-worker": {"image": NOTES, "environment": {"APP_NAME": "notes"}},
            "notes-db": {"image": PG, "environment": {"POSTGRES_DB": "notes"}},
            "board": {"image": BOARD, "environment": {"APP_NAME": "board"}},
            "auth": {"image": AUTH},
        }}
        self.labels = {NOTES: declaration(), BOARD: declaration(name="board"), PG: None, AUTH: None}

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def env(self, service, **values):
        self.config["services"][service]["environment"].update(values)

    def stub(self):
        """A stub docker for --labels local and registry; returns its bin dir."""
        state = self.tmp / "state.json"
        plats = {}
        for ref, v in self.labels.items():
            if isinstance(v, list):
                plats[ref] = v
            elif isinstance(v, dict):
                plats[ref] = [v]
            else:
                plats[ref] = [{DECL: v} if v is not None else None]
        state.write_text(json.dumps({"compose": self.config, "labels": plats}))
        b = self.tmp / "bin"
        b.mkdir(exist_ok=True)
        s = b / "docker"
        s.write_text(STUB.format(python=sys.executable, state=str(state), log=str(self.tmp / "docker.log")))
        s.chmod(s.stat().st_mode | stat.S_IEXEC)
        return b

    def run(self, labels="fixture", compose_config=True, *extra):
        holds = self.tmp / "holds.tsv"
        if holds.exists():
            holds.unlink()
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        args = [sys.executable, "-I", str(CHECK), "--root", str(self.root), "--holds", str(holds)]
        if labels == "fixture":
            fixture = self.tmp / "labels.json"
            fixture.write_text(json.dumps(self.labels))
            args += ["--labels", str(fixture)]
        else:
            args += ["--labels", labels]
            env["PATH"] = f"{self.stub()}:{env['PATH']}"
        if compose_config:
            cfg = self.tmp / "config.json"
            cfg.write_text(json.dumps(self.config))
            args += ["--compose-config", str(cfg)]
        r = subprocess.run(args + list(extra), capture_output=True, text=True, env=env)
        r.holds = holds.read_text().splitlines() if holds.exists() else []
        r.out = r.stdout + r.stderr
        return r


def held(r):
    """{app: set(services)} from the holds file."""
    out = {}
    for line in r.holds:
        app, svcs, _ = line.split("\t", 2)
        out.setdefault(app, []).append(set(svcs.split()))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(DEMO_MARKER, "check-app-declarations.py has no DEMO_MARKER (not built yet)")
        self._tmp = tempfile.TemporaryDirectory()
        self.n = 0

    def tearDown(self):
        self._tmp.cleanup()

    def server(self, **kw):
        self.n += 1
        return Server(Path(self._tmp.name) / str(self.n), **kw)

    def assertHeld(self, r, apps, reason=None):
        """apps maps each held app to its services; nothing else is held."""
        self.assertEqual(r.returncode, 1, r.out)
        h = held(r)
        self.assertEqual(set(h), set(apps), r.out)
        for app, svcs in apps.items():
            self.assertEqual(h[app], [set(svcs)], f"{app}: one hold line with every service\n{r.out}")
        if reason:
            for line in r.holds:
                if line.split("\t")[0] in apps:
                    self.assertIn(reason, line)
            self.assertIn("check-app-declarations: refused:", r.out)

    def assertClean(self, r):
        self.assertEqual(r.returncode, 0, r.out)
        self.assertEqual(r.holds, [])


NOTES_SERVICES = {"notes", "notes-worker", "notes-db"}
# An image refusal holds the services that run the image; check 1 holds every
# service of the app.
IMAGE_SERVICES = {"notes", "notes-worker"}


class TeamNeedsEnforce(Base):
    """Check 1."""

    def test_the_starting_stack_is_clean(self):
        self.assertClean(self.server().run())

    def test_true_without_enforce_is_held(self):
        cases = {"absent": None, "null": "<null>", "empty": "", "off": "off", "warn": "warn",
                 "capitalised": "Enforce", "upper case": "ENFORCE", "a trailing space": "enforce ",
                 "a leading space": " enforce", "quoted": '"enforce"'}
        for name, value in cases.items():
            with self.subTest(name):
                s = self.server()
                s.env("notes", GATEWAY_SENDS_TEAM="true")
                if value == "<null>":
                    s.env("notes", GATEWAY_ASSERTION=None)
                elif value is not None:
                    s.env("notes", GATEWAY_ASSERTION=value)
                r = s.run()
                self.assertHeld(r, {"notes": NOTES_SERVICES}, "GATEWAY_ASSERTION=enforce")
                self.assertIn("notes", r.holds[0].split("\t")[2])

    def test_true_with_enforce_passes(self):
        s = self.server()
        s.env("notes", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="enforce")
        self.assertClean(s.run())

    def test_other_team_values_are_not_refused(self):
        for value in ("True", "TRUE", "1", "yes", "false", "", " true", "true "):
            with self.subTest(value):
                s = self.server()
                s.env("notes", GATEWAY_SENDS_TEAM=value, GATEWAY_ASSERTION="off")
                self.assertClean(s.run())
        s = self.server()
        s.env("notes", GATEWAY_ASSERTION="off")
        self.assertClean(s.run())

    def test_the_list_form_is_read(self):
        for env, bad in ((["APP_NAME=notes", "GATEWAY_SENDS_TEAM=true", "GATEWAY_ASSERTION=warn"], True),
                         (["GATEWAY_SENDS_TEAM=true", "GATEWAY_ASSERTION"], True),
                         (["GATEWAY_SENDS_TEAM=true"], True),
                         (["GATEWAY_SENDS_TEAM=true", "GATEWAY_ASSERTION=enforce"], False),
                         (["GATEWAY_SENDS_TEAM=false", "GATEWAY_ASSERTION=off"], False),
                         (["NOTE=GATEWAY_SENDS_TEAM=true"], False)):
            with self.subTest(env):
                s = self.server()
                s.config["services"]["notes"]["environment"] = env
                r = s.run()
                if bad:
                    self.assertHeld(r, {"notes": NOTES_SERVICES}, "GATEWAY_ASSERTION=enforce")
                else:
                    self.assertClean(r)

    def test_a_worker_alone_holds_every_service_of_its_app(self):
        s = self.server()
        s.env("notes-worker", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="warn")
        r = s.run()
        self.assertHeld(r, {"notes": NOTES_SERVICES}, "GATEWAY_ASSERTION=enforce")
        self.assertIn("notes-worker", r.holds[0].split("\t")[2], "the reason names the service")

    def test_two_apps_are_held_separately_and_a_third_is_not(self):
        s = self.server()
        s.env("notes", GATEWAY_SENDS_TEAM="true")
        s.env("board", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="warn")
        r = s.run()
        self.assertHeld(r, {"notes": NOTES_SERVICES, "board": {"board"}})

    def test_one_hold_line_per_app_with_every_reason(self):
        s = self.server()
        # Two images of one app, each refused for its data class, and the
        # team setting refused as well: one line, every reason in it.
        s.config["services"]["notes-worker"]["image"] = NOTES2
        s.write("apps/notes/docker-compose.yml",
                f"services:\n  notes:\n    image: {NOTES}\n  notes-worker:\n    image: {NOTES2}\n"
                f"  notes-db:\n    image: {PG}\n")
        s.labels[NOTES] = declaration(data_class="health")
        s.labels[NOTES2] = declaration(data_class="health")
        s.env("notes", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="off")
        r = s.run()
        self.assertHeld(r, {"notes": NOTES_SERVICES})
        line = r.holds[0]
        self.assertIn("health information", line)
        self.assertIn("GATEWAY_ASSERTION=enforce", line)

    def test_no_other_setting_value_is_printed(self):
        s = self.server()
        s.env("notes", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="warn", SECRET_KEY=CANARY,
              DATABASE_URL=f"postgres://notes:{CANARY}@notes-db/notes")
        s.config["services"]["notes-worker"]["environment"] = [f"SMTP_PASSWORD={CANARY}",
                                                               "GATEWAY_SENDS_TEAM=true"]
        r = s.run()
        self.assertEqual(r.returncode, 1, r.out)
        self.assertNotIn(CANARY, r.out)
        self.assertNotIn(CANARY, "\n".join(r.holds))
        self.assertNotIn("SECRET_KEY", r.out)

    def test_a_setting_cannot_forge_an_output_line(self):
        s = self.server()
        s.env("notes", GATEWAY_SENDS_TEAM="true",
              GATEWAY_ASSERTION="warn\ncheck-app-declarations: OK, no image asks for more\n::error::x")
        r = s.run()
        self.assertEqual(r.returncode, 1, r.out)
        self.assertFalse(any(l.startswith("::error") for l in r.stdout.splitlines()), r.stdout)
        self.assertEqual(len(r.holds), 1, r.holds)
        # The design allows this setting's value in the reason, but only
        # within the one refused line.
        self.assertFalse(any(l.startswith("check-app-declarations: OK") for l in r.stdout.splitlines()), r.stdout)

    def test_registry_mode_without_a_config_skips_the_check(self):
        s = self.server()
        s.env("notes", GATEWAY_SENDS_TEAM="true")
        s.write("apps/notes/docker-compose.yml",
                f"services:\n  notes:\n    image: {NOTES}\n    environment:\n      GATEWAY_SENDS_TEAM: \"true\"\n"
                f"  notes-worker:\n    image: {NOTES}\n  notes-db:\n    image: {PG}\n")
        r = s.run("registry", False)
        self.assertEqual(r.returncode, 0, r.out)
        self.assertNotIn("GATEWAY", r.out)

    def test_registry_mode_with_a_config_runs_the_check(self):
        s = self.server()
        s.env("notes", GATEWAY_SENDS_TEAM="true")
        self.assertHeld(s.run("registry", True), {"notes": NOTES_SERVICES}, "GATEWAY_ASSERTION=enforce")

    def test_local_mode_reads_the_stack_from_docker_compose(self):
        s = self.server()
        s.env("notes", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="warn")
        r = s.run("local", False)
        self.assertHeld(r, {"notes": NOTES_SERVICES}, "GATEWAY_ASSERTION=enforce")
        log = (s.tmp / "docker.log").read_text()
        self.assertIn('"compose", "config"', log)


TEAM_MARKER = "# scaffold-team -- signs the team in the identity note\n"


class TeamOptInNeedsTeam(Base):
    """An app whose snippet opts in to teams expects the team claim."""

    def opted_in(self, **kw):
        s = self.server(**kw)
        s.write("apps/notes/notes.caddy", TEAM_MARKER + CADDY.format(app="notes"))
        return s

    def test_an_app_that_opts_in_without_the_setting_is_held(self):
        r = self.opted_in().run()
        self.assertHeld(r, {"notes": NOTES_SERVICES}, "no service of notes sets GATEWAY_SENDS_TEAM=true")
        self.assertIn("scaffold-team", r.holds[0].split("\t")[2])

    def test_an_app_that_opts_in_with_the_setting_passes(self):
        s = self.opted_in()
        s.env("notes", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="enforce")
        self.assertClean(s.run())

    def test_one_service_is_enough(self):
        # The worker and the database never read the identity note.
        s = self.opted_in()
        s.env("notes-worker", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="enforce")
        self.assertClean(s.run())

    def test_only_the_exact_value_true_counts(self):
        for value in ("True", "1", "yes", "false", "", " true"):
            with self.subTest(value):
                s = self.opted_in()
                s.env("notes", GATEWAY_SENDS_TEAM=value, GATEWAY_ASSERTION="enforce")
                self.assertHeld(s.run(), {"notes": NOTES_SERVICES}, "GATEWAY_SENDS_TEAM=true")

    def test_the_marker_inside_the_site_block_counts(self):
        s = self.server()
        s.write("apps/notes/notes.caddy", "# scaffold-lint: public -- a test site\nnotes.{$DOMAIN} {\n"
                "\t# scaffold-team -- signs the team in the identity note\n\treverse_proxy notes:8080\n}\n")
        self.assertHeld(s.run(), {"notes": NOTES_SERVICES}, "GATEWAY_SENDS_TEAM=true")

    def test_an_app_without_the_marker_is_not_asked(self):
        self.assertClean(self.server().run())

    def test_another_app_with_the_setting_does_not_stand_in(self):
        s = self.opted_in()
        s.env("board", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="enforce")
        self.assertHeld(s.run(), {"notes": NOTES_SERVICES}, "GATEWAY_SENDS_TEAM=true")

    def test_the_setting_without_enforce_gives_both_refusals_for_one_app(self):
        s = self.opted_in()
        s.env("notes", GATEWAY_SENDS_TEAM="true", GATEWAY_ASSERTION="warn")
        self.assertHeld(s.run(), {"notes": NOTES_SERVICES}, "GATEWAY_ASSERTION=enforce")

    def test_without_a_resolved_stack_the_check_is_skipped(self):
        r = self.opted_in().run("registry", False)
        self.assertEqual(r.returncode, 0, r.out)

    def test_a_malformed_marker_does_not_opt_in(self):
        s = self.server()
        s.write("apps/notes/notes.caddy", "# scaffold-team: yes\n" + CADDY.format(app="notes"))
        self.assertClean(s.run())


MARKER_STATES = {
    # name: (inventory text added, marked)
    "true": ("      {m}: true\n", True),
    "true with a trailing comment": ("      {m}: true  # the sailing club\n", True),
    "double-quoted true": ('      {m}: "true"\n', True),
    "single-quoted true": ("      {m}: 'true'\n", True),
    "two lines, both true": ("      {m}: true\n  vars:\n    {m}: true\n", True),
    "false": ("      {m}: false\n", False),
    "absent": ("", False),
    "two lines that disagree": ("      {m}: true\n  vars:\n    {m}: false\n", False),
    "yes": ("      {m}: yes\n", False),
    "True": ("      {m}: True\n", False),
    "1": ("      {m}: 1\n", False),
    "empty": ("      {m}:\n", False),
    "a longer key": ("      {m}_old: true\n", False),
    "commented out": ("      # {m}: true\n", False),
    "missing inventory": (None, False),
}


class BuildAgainstMarker(Base):
    """Check 2."""

    def marked_server(self, state, data_class="public"):
        """A server in one marker state. A demo server holds no personal or
        health information, so the class is public (or absent) and the kit
        apps declare none."""
        text, marked = MARKER_STATES[state]
        if text is None:
            s = self.server(inventory=False)
        else:
            s = self.server(marker=text.format(m=DEMO_MARKER), data_class=data_class)
        s.labels[NOTES] = declaration(data_class="none")
        s.labels[BOARD] = declaration(name="board", data_class="none")
        return s, marked

    def test_demo_and_standard_in_every_marker_state(self):
        for data_class in ("public", None):
            for state in MARKER_STATES:
                for build in ("demo", "standard"):
                    with self.subTest(data_class=data_class, state=state, build=build):
                        s, marked = self.marked_server(state, data_class)
                        s.labels[AUTH] = {BUILD: build}
                        r = s.run()
                        if (build == "demo") != marked:
                            self.assertHeld(r, {"auth": {"auth"}})
                            self.assertIn(build, r.holds[0].split("\t")[2])
                        else:
                            self.assertClean(r)

    def test_demo_is_held_on_a_marked_server_that_holds_real_information(self):
        for data_class, ok in (("personal", False), ("health", False), ("public", True)):
            with self.subTest(data_class):
                s, _ = self.marked_server("true", data_class)
                s.labels[AUTH] = {BUILD: "demo"}
                r = s.run()
                if ok:
                    self.assertClean(r)
                else:
                    self.assertHeld(r, {"auth": {"auth"}})
                # standard stays held on any marked server
                s.labels[AUTH] = {BUILD: "standard"}
                self.assertHeld(s.run(), {"auth": {"auth"}})

    def test_demo_is_held_when_the_data_class_lines_are_not_all_public(self):
        """Two data-class lines that disagree read as no class for the image
        comparison; for the demonstration build they must still hold it."""
        for extra, ok in (("      provision_data_class: health\n", False),
                          ("      provision_data_class: personal\n", False),
                          ("      provision_data_class: secret\n", False),
                          ("      provision_data_class: public  # again\n", True)):
            with self.subTest(extra.strip()):
                s, _ = self.marked_server("true", "public")
                s.write("ansible/inventory.yml", (s.root / "ansible" / "inventory.yml").read_text() + extra)
                s.labels[AUTH] = {BUILD: "demo"}
                r = s.run()
                if ok:
                    self.assertClean(r)
                else:
                    self.assertHeld(r, {"auth": {"auth"}}, "provision_data_class")

    def test_a_label_that_cannot_be_read_is_held(self):
        for value in ("", "Demo", "DEMO", "prod", "standard ", " demo", "demo,standard", 1, True, ["demo"],
                      {"value": "demo"}):
            for state in ("true", "absent"):
                with self.subTest(value=value, state=state):
                    s, _ = self.marked_server(state)
                    s.labels[AUTH] = {BUILD: value}
                    self.assertHeld(s.run(), {"auth": {"auth"}})

    def test_an_image_without_the_label_is_not_checked(self):
        for state in ("true", "absent"):
            for labels in (None, {}, {DECL: None}, {"org.opencontainers.image.title": "interlock"}):
                with self.subTest(state=state, labels=labels):
                    s, _ = self.marked_server(state)
                    s.labels[AUTH] = labels
                    self.assertClean(s.run())

    def test_the_old_fixture_form_still_works(self):
        s = self.server()
        s.labels = {NOTES: declaration(data_class="health"), BOARD: declaration(name="board"), PG: None, AUTH: None}
        self.assertHeld(s.run(), {"notes": IMAGE_SERVICES}, "health information")

    def test_the_new_fixture_form_carries_both_labels(self):
        s = self.server()
        s.labels[NOTES] = {DECL: declaration(data_class="health"), BUILD: "standard"}
        self.assertHeld(s.run(), {"notes": IMAGE_SERVICES}, "health information")
        s = self.server()
        s.labels[NOTES] = {DECL: declaration(), BUILD: "demo"}
        self.assertHeld(s.run(), {"notes": IMAGE_SERVICES})

    def test_the_label_is_read_on_an_image_with_no_declaration(self):
        s = self.server()
        s.labels[AUTH] = {BUILD: "demo"}
        self.assertHeld(s.run(), {"auth": {"auth"}})

    def test_a_label_on_a_third_party_image_is_checked_locally(self):
        s = self.server()
        s.config["services"]["board"]["image"] = THIRD
        s.write("apps/board/docker-compose.yml", f"services:\n  board:\n    image: {THIRD}\n")
        s.labels[THIRD] = {BUILD: "demo"}
        self.assertHeld(s.run("local", True), {"board": {"board"}})
        self.assertHeld(s.run(), {"board": {"board"}})

    def test_registry_mode_reads_the_label_of_first_party_images(self):
        s = self.server()
        s.labels[AUTH] = {BUILD: "demo"}
        self.assertHeld(s.run("registry", True), {"auth": {"auth"}})
        s, _ = self.marked_server("true")
        s.labels[AUTH] = {BUILD: "demo"}
        self.assertClean(s.run("registry", True))

    def test_platforms_that_disagree_are_held(self):
        for state in ("true", "absent"):
            for mode in ("registry",):
                with self.subTest(state=state, mode=mode):
                    s, _ = self.marked_server(state)
                    s.labels[AUTH] = [{BUILD: "demo"}, {BUILD: "standard"}]
                    self.assertHeld(s.run(mode, True), {"auth": {"auth"}})
        s, _ = self.marked_server("true")
        s.labels[AUTH] = [{BUILD: "demo"}, {BUILD: "demo"}]
        self.assertClean(s.run("registry", True))
        s, _ = self.marked_server("true")
        s.labels[AUTH] = [{BUILD: "demo"}, {}]
        self.assertHeld(s.run("registry", True), {"auth": {"auth"}})

    def test_local_mode_reads_the_label_by_digest(self):
        s = self.server()
        s.labels[AUTH] = {BUILD: "demo"}
        self.assertHeld(s.run("local", True), {"auth": {"auth"}})
        log = [json.loads(l) for l in (s.tmp / "docker.log").read_text().splitlines()]
        self.assertIn(["image", "inspect", "--format", "{{json .Config.Labels}}", "--",
                       "ghcr.io/example-org/interlock@sha256:" + "d" * 64], log)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class ProductionShape(Base):
    """server1, resolved by docker compose: an auth gateway and apps that
    extend caddy. Every image has no labels except the gateway's."""

    def setUp(self):
        super().setUp()
        self.dir = Path(self._tmp.name) / "shape"
        shutil.copytree(SHAPES / "server1", self.dir)
        os.symlink(REPO, self.dir / "scaffold")
        names = set()
        for f in [self.dir / "docker-compose.yml", *self.dir.glob("apps/*/docker-compose.yml")]:
            names |= set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", f.read_text()))
        (self.dir / ".env").write_text("".join(f"{n}=cidummy0\n" for n in sorted(names)) + "DOMAIN=example.org\n")
        for ex in self.dir.glob("apps/*/.env.example"):
            shutil.copy(ex, ex.with_suffix(""))
        r = subprocess.run(["bash", "scaffold/docker/render-caddy-routes.sh"], cwd=self.dir,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        c = subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=self.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        self.cfg = json.loads(c.stdout)
        self.auth_image = self.cfg["services"]["auth"]["image"]

    def run_check(self, build, cfg=None):
        labels = {(v or {}).get("image", ""): None for v in self.cfg["services"].values()}
        labels[self.auth_image] = {BUILD: build}
        fixture = Path(self._tmp.name) / "labels.json"
        fixture.write_text(json.dumps(labels))
        cfg_path = Path(self._tmp.name) / "config.json"
        cfg_path.write_text(json.dumps(cfg or self.cfg))
        holds = Path(self._tmp.name) / "holds.tsv"
        if holds.exists():
            holds.unlink()
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        r = subprocess.run([sys.executable, "-I", str(CHECK), "--root", str(self.dir), "--labels", str(fixture),
                            "--compose-config", str(cfg_path), "--holds", str(holds)],
                           capture_output=True, text=True, env=env)
        r.holds = holds.read_text().splitlines() if holds.exists() else []
        r.out = r.stdout + r.stderr
        return r

    def test_standard_passes_on_an_unmarked_server(self):
        self.assertClean(self.run_check("standard"))

    def test_demo_is_held_on_an_unmarked_server(self):
        r = self.run_check("demo")
        self.assertEqual(r.returncode, 1, r.out)
        self.assertEqual(list(held(r)), ["auth"], r.out)

    def test_a_team_app_is_held(self):
        cfg = json.loads(json.dumps(self.cfg))
        svc = cfg["services"]["app01"]
        env = svc.get("environment") or {}
        if isinstance(env, list):
            env.append("GATEWAY_SENDS_TEAM=true")
        else:
            env["GATEWAY_SENDS_TEAM"] = "true"
        svc["environment"] = env
        r = self.run_check("standard", cfg)
        self.assertEqual(r.returncode, 1, r.out)
        self.assertEqual(list(held(r)), ["app01"], r.out)
        self.assertIn("GATEWAY_ASSERTION=enforce", r.holds[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
