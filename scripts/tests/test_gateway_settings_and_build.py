#!/usr/bin/env python3
"""Tests for the gateway-build hold in scripts/server/check-app-declarations.py,
written from the design rather than the implementation: Interlock's build
label (org.backbar.gateway.build: demo or standard) must agree with the
server's demo marker in ansible/inventory.yml.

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
BOARD = "ghcr.io/example-org/board:main@sha256:" + "b" * 64
AUTH = "ghcr.io/example-org/interlock:main@sha256:" + "d" * 64
THIRD = "docker.io/library/thirdparty:1@sha256:" + "f" * 64
PG = "postgres:17@sha256:" + "c" * 64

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


# An image refusal holds the services that run the image.
IMAGE_SERVICES = {"notes", "notes-worker"}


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
    """The gateway's build against the demo marker."""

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
