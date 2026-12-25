#!/usr/bin/env python3
"""Tests for docker/render-egress.py, the outbound allow-list (finding F1).

    python3 docker/tests/test_render_egress.py
"""
import importlib.machinery
import importlib.util
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
RENDER = os.path.join(HERE, "..", "render-egress.py")
SECRETS_RENDER = os.path.join(HERE, "..", "..", "ansible", "roles", "deploy-user", "files", "vps-secrets-render")

COMPOSE = """services:
  {app}:
    image: example/{app}:1
    user: "65532:65532"
    networks:
      - {app}_backend
  {app}-worker:
    image: example/{app}:1
  {app}-db:
    image: postgres:18
    networks:
      - {app}_backend
networks:
  {app}_backend: {{}}
"""


class Repo:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.out = os.path.join(self.dir, ".generated", "caddy")

    def app(self, name, snippet="", compose=None):
        d = os.path.join(self.dir, "apps", name)
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "docker-compose.yml"), "w").write(compose or COMPOSE.format(app=name))
        open(os.path.join(d, f"{name}.caddy"), "w").write(snippet + f"{name}.example.org {{\n\trespond 200\n}}\n")

    def setting(self, text):
        open(os.path.join(self.dir, ".scaffold-server.yml"), "w").write(text)

    def run(self, *apps):
        p = subprocess.run([sys.executable, "-I", RENDER, self.dir, self.out, *apps], capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def read(self, name):
        p = os.path.join(self.out, name)
        return open(p).read() if os.path.exists(p) else None


class RenderEgress(unittest.TestCase):
    def test_nothing_enforced_writes_nothing_and_warns_once(self):
        r = Repo()
        r.app("notes")
        r.app("board")
        rc, out, err = r.run("notes", "board")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(r.read("egress.yml"))
        self.assertEqual(err, "")
        self.assertIn("egress: not yet enforced for board, notes", out)

    def test_opt_in_with_grants(self):
        r = Repo()
        r.app("notes", "# scaffold-egress: api.example.org email-smtp.example.org:587 -- lookups and mail\n"
                       "# scaffold-egress-enforce -- moved first\n")
        r.app("board")
        rc, out, err = r.run("notes", "board")
        self.assertEqual(rc, 0, err)
        self.assertIn("egress: notes is enforced", out)
        y = r.read("egress.yml")
        self.assertIn("  egress-notes:\n    extends:\n      file: ../../scaffold/docker/egress-proxy.yml", y)
        self.assertIn("      - ./egress/notes.conf:/etc/nginx/nginx.conf:ro", y)
        self.assertIn('      - "api.example.org:10.231.0.2"', y)
        self.assertIn('      - "email-smtp.example.org:10.231.0.2"', y)
        self.assertIn("  notes_proxy:\n    internal: true", y)
        self.assertIn("  notes_backend:\n    internal: true", y)
        # A service with no networks joins the app's own internal network.
        self.assertIn("  notes-worker:\n    labels:\n      - \"vps-scaffold.egress=enforced\"\n    networks:\n      - notes_private", y)
        self.assertIn("  notes_private:\n    internal: true", y)
        self.assertIn("        - subnet: 10.231.0.0/28\n          ip_range: 10.231.0.8/29", y)
        self.assertIn("        ipv4_address: 10.231.0.2", y)
        self.assertNotIn("board", y)
        self.assertIn("not yet enforced for board", out)
        conf = r.read("egress/notes.conf")
        self.assertIn("listen 10.231.0.2:443;", conf)
        self.assertIn("        api.example.org api.example.org:443;", conf)
        self.assertIn("default 127.0.0.1:9;", conf)
        self.assertIn("listen 10.231.0.2:587;", conf)
        self.assertIn("default email-smtp.example.org:587;", conf)
        self.assertIn("limit_conn perlistener 128;", conf)
        self.assertIsNone(r.read("egress-proxy.conf"))
        self.assertIn("notes\t10.231.0.0/28", r.read("egress-subnets.tsv"))

    def test_server_wide_with_exception_and_no_grants(self):
        r = Repo()
        r.setting("egress_enforced: true\n")
        r.app("notes")
        r.app("ntfy", "# scaffold-egress-open -- publishes the loopback port\n")
        rc, out, err = r.run("notes", "ntfy")
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        y = r.read("egress.yml")
        self.assertIn("  notes_proxy:\n    internal: true", y)
        self.assertNotIn("ntfy", y)
        self.assertNotIn("egress-proxy.yml", y)
        self.assertFalse(os.path.isdir(os.path.join(r.out, "egress")))

    def test_subnets_are_kept(self):
        r = Repo()
        r.setting("egress_enforced: true\n")
        for a in ("alpha", "beta"):
            r.app(a, "# scaffold-egress: api.example.org -- x\n")
        os.makedirs(r.out)
        open(os.path.join(r.out, "egress-subnets.tsv"), "w").write("beta\t10.231.0.0/28\n")
        rc, _, err = r.run("alpha", "beta")
        self.assertEqual(rc, 0, err)
        rows = r.read("egress-subnets.tsv")
        self.assertIn("beta\t10.231.0.0/28", rows)
        self.assertIn("alpha\t10.231.0.16/28", rows)

    def test_a_replacement_pool_assigns_each_copy_a_new_subnet(self):
        r = Repo()
        self.addCleanup(shutil.rmtree, r.dir)
        for name in ("alpha", "beta"):
            r.app(name, "# scaffold-egress: api.example.org -- x\n")
        for pool in ("10.231", "10.201", "10.231"):
            r.setting(f"egress_enforced: true\negress_subnet_pool: {pool}.0.0/16\n")
            rc, _, err = r.run("alpha", "beta")
            self.assertEqual(rc, 0, err)
            rows = r.read("egress-subnets.tsv")
            self.assertIn(f"alpha\t{pool}.0.0/28", rows)
            self.assertIn(f"beta\t{pool}.0.16/28", rows)

    def test_a_pool_inside_dockers_pool_is_refused(self):
        # Docker gives every other network a /24 from 10.200.0.0/16 (the docker
        # role's docker_default_address_pools), so an egress pool there could
        # find its subnet already taken at deploy.
        for pool, refused in (("10.200.0.0/16", True), ("10.200.64.0/20", True), ("10.0.0.0/8", True),
                              ("10.231.0.0/16", False), ("10.201.0.0/16", False)):
            r = Repo()
            r.setting(f"egress_enforced: true\negress_subnet_pool: {pool}\n")
            r.app("notes", "# scaffold-egress: api.example.org -- x\n")
            rc, _, err = r.run("notes")
            if refused:
                self.assertEqual(rc, 1, pool)
                self.assertIn("overlaps 10.200.0.0/16", err)
            else:
                self.assertEqual(rc, 0, f"{pool}: {err}")

    def test_the_proxy_networks_pool_is_kept_apart(self):
        # backbar.yaml copies' proxy networks are 10.232.N.0/24 (review M3):
        # an egress pool there is refused at render time, and seventeen
        # enforced apps take their /28s from 10.231.0.0/16 without reaching it.
        for pool in ("10.232.0.0/16", "10.232.8.0/24", "10.0.0.0/8"):
            r = Repo()
            r.setting(f"egress_enforced: true\negress_subnet_pool: {pool}\n")
            r.app("notes", "# scaffold-egress: api.example.org -- x\n")
            rc, _, err = r.run("notes")
            self.assertEqual(rc, 1, pool)
            self.assertIn("overlaps", err)
        r = Repo()
        r.setting("egress_enforced: true\n")
        names = [f"app{i:02d}" for i in range(17)]
        for n in names:
            r.app(n, "# scaffold-egress: api.example.org -- x\n")
        rc, _, err = r.run(*names)
        self.assertEqual(rc, 0, err)
        import ipaddress
        proxy = ipaddress.ip_network("10.232.0.0/16")
        rows = [l.split("\t") for l in r.read("egress-subnets.tsv").splitlines() if l and not l.startswith("#")]
        self.assertEqual(len(rows), 17)
        for app, net in rows:
            self.assertFalse(ipaddress.ip_network(net).overlaps(proxy), (app, net))

    def test_the_inventory_override_of_dockers_pool_is_what_is_checked(self):
        # A server that sets docker_default_address_pools in its inventory is
        # checked against that pool, not the default.
        def inv(r, body):
            os.makedirs(os.path.join(r.dir, "ansible"), exist_ok=True)
            open(os.path.join(r.dir, "ansible", "inventory.yml"), "w").write(body)

        block = "all:\n  vars:\n    docker_default_address_pools:  # mine\n      - base: 10.50.0.0/16\n        size: 24\n      - base: '10.60.0.0/16'\n        size: 24\n    other: 1\n"
        flow = "all:\n  vars:\n    docker_default_address_pools: [{base: 10.50.0.0/16, size: 24}]\n"
        cases = (
            # (inventory, egress pool, refused)
            (block, "10.50.4.0/22", True),
            (block, "10.60.0.0/16", True),
            (block, "10.200.0.0/16", False),     # the default no longer applies
            (block, "10.231.0.0/16", False),
            (flow, "10.50.0.0/20", True),
            (flow, "10.200.0.0/16", False),
            ("all:\n  vars:\n    docker_default_address_pools: []\n", "10.200.0.0/16", False),
            ("all:\n  vars:\n    provision_data_class: personal\n", "10.200.0.0/16", True),
            (None, "10.200.0.0/16", True),       # no inventory: the default
        )
        for body, pool, refused in cases:
            r = Repo()
            if body is not None:
                inv(r, body)
            r.setting(f"egress_enforced: true\negress_subnet_pool: {pool}\n")
            r.app("notes", "# scaffold-egress: api.example.org -- x\n")
            rc, _, err = r.run("notes")
            label = f"{pool} with {body!r}"
            if refused:
                self.assertEqual(rc, 1, label)
                self.assertIn("overlaps", err, label)
            else:
                self.assertEqual(rc, 0, f"{label}: {err}")
        r = Repo()
        inv(r, block)
        r.setting("egress_enforced: true\negress_subnet_pool: 10.50.0.0/16\n")
        r.app("notes", "# scaffold-egress: api.example.org -- x\n")
        self.assertIn("docker_default_address_pools in ansible/inventory.yml", r.run("notes")[2])

    def test_refusals(self):
        cases = {
            "a bad host": "# scaffold-egress: bad_host! -- x\n# scaffold-egress-enforce -- y\n",
            "a port other than mail": "# scaffold-egress: api.example.org:22 -- x\n# scaffold-egress-enforce -- y\n",
            "two relays on one port": "# scaffold-egress: a.example.org:587 b.example.org:587 -- x\n",
            "enforce and open": "# scaffold-egress-enforce -- y\n# scaffold-egress-open -- z\n",
            "no why": "# scaffold-egress-enforce\n",
            "an unknown service": "# scaffold-egress-services: nothere -- x\n# scaffold-egress-enforce -- y\n",
        }
        for name, snippet in cases.items():
            with self.subTest(name):
                r = Repo()
                r.app("notes", snippet)
                rc, _, err = r.run("notes")
                self.assertEqual(rc, 1, name)
                self.assertIn("ERROR", err)
                self.assertIsNone(r.read("egress.yml"))

    def test_published_port_is_refused_when_enforced(self):
        r = Repo()
        r.app("ntfy", "# scaffold-egress-enforce -- y\n",
              "services:\n  ntfy:\n    image: x\n    ports:\n      - 127.0.0.1:8080:80\n")
        rc, _, err = r.run("ntfy")
        self.assertEqual(rc, 1)
        self.assertIn("publishes ports", err)

    def test_setting_must_be_a_boolean(self):
        r = Repo()
        r.setting("egress_enforced: yes\n")
        r.app("notes")
        rc, _, err = r.run("notes")
        self.assertEqual(rc, 1)
        self.assertIn("exactly true or false", err)

    def test_extra_services(self):
        r = Repo()
        r.app("notes", "# scaffold-egress: api.example.org -- x\n# scaffold-egress-services: notes-worker -- calls out\n"
                       "# scaffold-egress-enforce -- y\n")
        rc, _, err = r.run("notes")
        self.assertEqual(rc, 0, err)
        y = r.read("egress.yml")
        self.assertIn("  notes-worker:\n    labels:\n      - \"vps-scaffold.egress=enforced\"\n    networks:\n      - notes_private\n      - notes_egress\n    extra_hosts:", y)
        self.assertNotIn("  notes-db:\n    labels:\n      - \"vps-scaffold.egress=enforced\"\n    networks:", y)


class OneProxyForEachApp(unittest.TestCase):
    def test_no_proxy_joins_two_apps_networks(self):
        r = Repo()
        r.setting("egress_enforced: true\n")
        r.app("alpha", "# scaffold-egress: a.example.org -- x\n")
        r.app("beta", "# scaffold-egress: b.example.org -- x\n")
        rc, _, err = r.run("alpha", "beta")
        self.assertEqual(rc, 0, err)
        y = r.read("egress.yml")
        self.assertIn("  egress-alpha:", y)
        self.assertIn("  egress-beta:", y)
        alpha = y[y.index("  egress-alpha:"):y.index("  egress-beta:")]
        self.assertIn("alpha_egress", alpha)
        self.assertNotIn("beta_egress", alpha)
        self.assertIn('com.docker.network.bridge.enable_icc: "false"', y)
        self.assertNotIn("b.example.org", r.read("egress/alpha.conf"))
        # A removed app's configuration goes with it.
        rc, _, err = r.run("alpha")
        self.assertIsNone(r.read("egress/beta.conf"))


def config(services, networks, name="deploy"):
    return {"name": name, "services": services, "networks": networks}


class Verify(unittest.TestCase):
    """render-egress.py --verify, the check of the resolved stack that the
    line-by-line reading of compose files cannot be (review 2026-12-07, F1)."""

    def setUp(self):
        self.r = Repo()
        self.r.setting("egress_enforced: true\n")
        self.r.app("notes")
        self.r.app("ntfy", "# scaffold-egress-open -- loopback port\n")
        with open(os.path.join(self.r.dir, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - apps/notes/docker-compose.yml\n  - apps/ntfy/docker-compose.yml\n")

    def test_status_identifies_hosts_from_markers(self):
        self.r.app("notes", "# scaffold-egress: smtp.example.org:587 -- send reminders\n")
        status = subprocess.check_output([sys.executable, "-I", RENDER, "--status", self.r.dir], text=True)
        self.assertIn("notes: enforced; markers list smtp.example.org:587", status.splitlines())

    def verify(self, cfg, version="29.1.0"):
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", self.r.dir, version],
                           input=json.dumps(cfg), capture_output=True, text=True)
        return p.returncode, p.stderr

    def good(self):
        return config(
            {"caddy": {"networks": {"edge": {}, "notes_proxy": {}}},
             "notes": {"networks": {"notes_proxy": {}, "notes_backend": {}}},
             "notes-worker": {"networks": {"notes_private": {}}},
             "ntfy": {"networks": {"ntfy_proxy": {}}, "ports": [{"target": 80}]},
             "caddy-init": {"network_mode": "none"}},
            {"edge": {"name": "deploy_edge"}, "notes_proxy": {"name": "deploy_notes_proxy", "internal": True},
             "notes_backend": {"name": "deploy_notes_backend", "internal": True},
             "notes_private": {"name": "deploy_notes_private", "internal": True},
             "ntfy_proxy": {"name": "deploy_ntfy_proxy"}})

    def test_a_clean_stack_passes(self):
        rc, err = self.verify(self.good())
        self.assertEqual(rc, 0, err)

    def test_refusals(self):
        cases = {
            # Flow style the line reader misses: the network stays as written.
            "a network that is not internal": lambda c: c["networks"]["notes_backend"].pop("internal"),
            "the default network": lambda c: c["services"]["notes-worker"].update(networks={"default": {}}),
            "no networks at all, so the default": lambda c: c["services"]["notes-worker"].pop("networks"),
            "network_mode service:caddy": lambda c: c["services"]["notes"].update(network_mode="service:caddy", networks={}),
            "network_mode service:egress-x": lambda c: c["services"]["notes"].update(network_mode="service:egress-x", networks={}),
            "network_mode container:x": lambda c: c["services"]["notes"].update(network_mode="container:x", networks={}),
            "network_mode host": lambda c: c["services"]["notes"].update(network_mode="host", networks={}),
            "a network with name:": lambda c: c["networks"]["notes_backend"].update(name="deploy_ntfy_proxy"),
            "an external network": lambda c: c["networks"]["notes_backend"].update(external=True),
            "a service the renderer never saw": lambda c: c["services"].update(stray={"networks": {"edge": {}}}),
            "a proxy on another app's network": lambda c: c["services"].update(
                **{"egress-notes": {"networks": {"egress_out": {}, "notes_egress": {}, "ntfy_proxy": {}}}}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                cfg = self.good()
                change(cfg)
                rc, err = self.verify(cfg)
                self.assertEqual(rc, 1, name)
                self.assertIn("ERROR: egress:", err)

    def test_a_proxy_defined_by_an_app_is_refused(self):
        self.r.app("notes", compose=COMPOSE.format(app="notes").replace("networks:\n  notes_backend: {}\n",
                   "  egress-notes:\n    image: x\nnetworks:\n  notes_backend: {}\n"))
        rc, err = self.verify(self.good())
        self.assertEqual(rc, 1)
        self.assertIn("a name the scaffold keeps", err)
        rc, _, err = self.r.run("notes", "ntfy")
        self.assertEqual(rc, 1)
        self.assertIn("a name the scaffold keeps", err)

    def test_a_service_in_two_apps_files_is_refused_by_the_renderer(self):
        """Review 2026-12-07, L1."""
        self.r.app("ntfy", compose=COMPOSE.format(app="ntfy").replace("  ntfy-worker:", "  notes-worker:"))
        rc, _, err = self.r.run("notes", "ntfy")
        self.assertEqual(rc, 1)
        self.assertIn('"notes-worker" is defined by both apps/notes/docker-compose.yml', err)

    def test_only_a_detected_gateway_may_join_members_networks(self):
        """Review 2026-12-07, L2: a folder named auth-<x> is a gateway only
        when its snippet names its domains, as the renderer detects it."""
        self.r.app("auth-fake")
        with open(os.path.join(self.r.dir, "docker-compose.yml"), "a") as f:
            f.write("  - apps/auth-fake/docker-compose.yml\n")
        cfg = self.good()
        cfg["services"]["auth-fake"] = {"networks": {"notes_members": {}}}
        cfg["networks"]["notes_members"] = {"name": "deploy_notes_members", "internal": True}
        rc, err = self.verify(cfg)
        self.assertEqual(rc, 1)
        self.assertIn("notes_members", err)

    def test_foreign_networks_are_refused(self):
        """Review 2026-12-07, R1: an app may not join another app's networks,
        internal and correctly named though they are."""
        for name, change in {
            "another app's proxy network": lambda c: c["services"]["notes-worker"]["networks"].update(ntfy_proxy={}),
            "another app's egress network": lambda c: c["services"]["notes-worker"]["networks"].update(ntfy_egress={}),
            "another app's members network": lambda c: c["services"]["notes"]["networks"].update(ntfy_members={}),
            "egress_out": lambda c: c["services"]["notes-worker"]["networks"].update(egress_out={}),
            "edge": lambda c: c["services"]["notes"]["networks"].update(edge={}),
            "an open app on an enforced app's network": lambda c: c["services"]["ntfy"]["networks"].update(notes_proxy={}),
            "an unknown service on an app's network": lambda c: c["services"].update(stray={"networks": {"notes_private": {}}}),
        }.items():
            with self.subTest(name):
                cfg = self.good()
                cfg["networks"].update(ntfy_egress={"name": "deploy_ntfy_egress", "internal": True},
                                       ntfy_members={"name": "deploy_ntfy_members", "internal": True},
                                       egress_out={"name": "deploy_egress_out"})
                cfg["networks"]["ntfy_proxy"]["internal"] = True
                change(cfg)
                rc, err = self.verify(cfg)
                self.assertEqual(rc, 1, name)

    def test_a_gateway_may_join_members_networks(self):
        self.r.app("auth")
        with open(os.path.join(self.r.dir, "docker-compose.yml"), "a") as f:
            f.write("  - apps/auth/docker-compose.yml\n")
        cfg = self.good()
        cfg["services"]["auth"] = {"networks": {"auth_proxy": {}, "notes_members": {}}}
        cfg["networks"].update(auth_proxy={"name": "deploy_auth_proxy", "internal": True},
                               notes_members={"name": "deploy_notes_members", "internal": True})
        rc, err = self.verify(cfg)
        self.assertEqual(rc, 0, err)

    def test_old_docker_is_refused(self):
        rc, err = self.verify(self.good(), "25.0.3")
        self.assertEqual(rc, 1)
        self.assertIn("older than 26", err)

    def test_nothing_enforced_checks_nothing(self):
        self.r.setting("egress_enforced: false\n")
        cfg = self.good()
        cfg["networks"]["notes_backend"].pop("internal")
        rc, err = self.verify(cfg)
        self.assertEqual(rc, 0, err)

    def test_separation_holds_with_nothing_enforced(self):
        """Review 2026-12-07, M2 and M3: another app's network or namespace is
        refused in the default state too."""
        self.r.setting("egress_enforced: false\n")
        for name, change in {
            "another app's proxy network": lambda c: c["services"]["ntfy"]["networks"].update(notes_proxy={}),
            "another app's network by name:": lambda c: (
                c["networks"].update(sneak={"name": "deploy_notes_proxy"}),
                c["services"]["ntfy"]["networks"].update(sneak={})),
            "another app's network as external": lambda c: (
                c["networks"].update(sneak={"external": True, "name": "deploy_notes_private"}),
                c["services"]["ntfy"]["networks"].update(sneak={})),
            "another app's members network by name:": lambda c: (
                c["networks"].update(notes_members={"name": "deploy_notes_members", "internal": True},
                                     sneak={"name": "deploy_notes_members", "internal": True}),
                c["services"]["notes"]["networks"].update(notes_members={}),
                c["services"]["ntfy"]["networks"].update(sneak={})),
            "pid service:": lambda c: c["services"]["ntfy"].update(pid="service:notes"),
            "ipc service:": lambda c: c["services"]["ntfy"].update(ipc="service:notes"),
            "network_mode service:": lambda c: c["services"]["ntfy"].update(network_mode="service:notes"),
            "network_mode container:": lambda c: c["services"]["ntfy"].update(network_mode="container:x"),
            "pid host": lambda c: c["services"]["ntfy"].update(pid="host"),
        }.items():
            with self.subTest(name):
                cfg = self.good()
                change(cfg)
                rc, err = self.verify(cfg)
                self.assertEqual(rc, 1, name)


HAVE_COMPOSE = bool(shutil.which("docker")) and subprocess.run(["docker", "compose", "version"],
                                                              capture_output=True).returncode == 0


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class LocalPublishers(unittest.TestCase):
    """The whole declared stack, including the proxy on an enforced server."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = Path(RENDER).resolve().parents[1]
        (self.root / "scaffold").symlink_to(self.src, target_is_directory=True)
        self.app = self.root / "apps/local-publishers"
        self.app.mkdir(parents=True)
        valid = self.src / "spec/backbar-yaml/v1/examples/valid"
        for name in ("backbar.yaml", "backbar-decisions.yaml"):
            shutil.copyfile(valid / f"local-publishers.{name}", self.app / name)
        (self.app / ".env").write_text("")
        (self.root / ".env").write_text("DOMAIN=example.org\n")
        (self.root / "docker-compose.yml").write_text(
            "include:\n  - .generated/caddy/networks.yml\n  - apps/local-publishers/docker-compose.yml\n"
            "services:\n  caddy:\n    image: example/caddy:1\n    user: '1000:1000'\n    cap_drop: [ALL]\n"
            "    security_opt: ['no-new-privileges:true']\n")
        self.out = self.root / ".generated/caddy"

    def invoke(self, *cmd, data=None, want=0):
        run = subprocess.run(cmd, cwd=self.root, input=data, text=True, capture_output=True)
        self.assertEqual(run.returncode, want, run.stderr)
        return run.stderr if want else run.stdout

    def render(self, enforced=True):
        (self.root / ".scaffold-server.yml").write_text(f"egress_enforced: {str(enforced).lower()}\n")
        self.invoke(sys.executable, "-I", self.src / "scripts/server/render-backbar-compose.py", "--root", self.root)
        self.invoke("bash", self.src / "docker/render-caddy-routes.sh", self.root, self.out)
        return json.loads(self.invoke("docker", "compose", "-p", "deploy", "config", "--format", "json"))

    def verify(self, cfg, want=0, version="29.0.0"):
        return self.invoke(sys.executable, "-I", RENDER, "--verify", self.root, version,
                           data=json.dumps(cfg), want=want)

    def privilege(self, cfg, want=0):
        config = self.root / "config.json"
        config.write_text(json.dumps(cfg))
        gate = self.src / "ansible/files/compose-audit/check-compose-hardening.py"
        run = subprocess.run([sys.executable, "-I", "-B", gate, "--only", "privilege", "--exception-key", "image",
                              "--compose-config", config, "--compose-project", "deploy", "--release", self.root],
                             cwd=self.root, text=True, capture_output=True)
        self.assertEqual(run.returncode, want, run.stdout + run.stderr)
        if want:
            self.assertIn("network settings", run.stdout + run.stderr)

    def test_root_checks_the_actual_grant_and_fixed_address_independently(self):
        cfg = self.render()
        self.privilege(cfg)
        services = cfg["services"]
        web = services["local-publishers"]
        name = "local-publishers_egress"
        for settings in ({"ipv4_address": "10.231.0.4"}, {"ipv4_address": "10.231.0.3", "aliases": ["admin"]}):
            original = web["networks"][name]
            web["networks"][name] = settings
            self.privilege(cfg, 1)
            web["networks"][name] = original
        net = cfg["networks"][name]
        net["internal"] = False
        self.privilege(cfg, 1)
        net["internal"] = True
        port, = services["egress-local-publishers"]["ports"]
        port["host_ip"] = "0.0.0.0"
        self.privilege(cfg, 1)
        port["host_ip"] = "127.0.0.1"
        dec = self.app / "backbar-decisions.yaml"
        original = dec.read_text()
        for text in (original.replace("local-publishers", "other"), original.replace("18090", "18089"),
                     original.replace("18090", "18090, port: 18090"), original.split("grants:")[0]):
            dec.write_text(text)
            self.privilege(cfg, 1)
        dec.unlink()
        self.privilege(cfg, 1)

    def test_the_port_works_without_an_outbound_exception(self):
        for enforced in (True, False):
            cfg = self.render(enforced)
            self.verify(cfg)
            self.privilege(cfg)
            web = cfg["services"]["local-publishers"]
            self.assertFalse(web.get("ports"))
            self.assertNotIn("VPS_EGRESS_PROXY", web["environment"])
            self.assertEqual(web["networks"]["local-publishers_egress"]["ipv4_address"], "10.231.0.3")
            if enforced:
                self.assertTrue(all(cfg["networks"][n]["internal"] for n in web["networks"]))
            port, = cfg["services"]["egress-local-publishers"]["ports"]
            self.assertEqual((port["host_ip"], port["published"], port["target"], port["protocol"]),
                             ("127.0.0.1", "18090", 8082, "tcp"))
            conf = (self.out / "egress/local-publishers.conf").read_text()
            self.assertIn("proxy_pass 10.231.0.3:8090;", conf)
            self.assertEqual(conf.count("proxy_pass "), 1)
        dec = self.app / "backbar-decisions.yaml"
        dec.write_text(dec.read_text().split("grants:")[0])
        cfg = self.render()
        self.verify(cfg)
        self.assertNotIn("egress-local-publishers", cfg["services"])
        self.assertFalse((self.out / "egress/local-publishers.conf").exists())

    def test_stale_listener_or_withdrawn_grant_never_opens_a_port(self):
        cfg = self.render()
        conf = self.out / "egress/local-publishers.conf"
        original = conf.read_text()
        conf.write_text(original.replace("10.231.0.3:8090", "10.231.0.4:8090"))
        self.assertIn("listener differs", self.verify(cfg, 1))
        conf.write_text(original)
        dec = self.app / "backbar-decisions.yaml"
        dec.write_text(dec.read_text().split("grants:")[0])
        self.assertIn("without its own loopback grant", self.verify(cfg, 1))

    def test_a_restarted_relay_uses_its_own_listener_during_a_hold(self):
        # Docker restarts with the original argv, but a bind through the
        # moving release link would pick up the held version of the file.
        cfg = self.render()
        relay = cfg["services"]["egress-local-publishers"]
        self.assertFalse(relay.get("volumes"))
        original = (self.out / "egress/local-publishers.conf").read_text()
        path = self.app / "backbar.yaml"
        path.write_text(path.read_text().replace("port: 8090", "port: 8091"))
        changed = self.render()
        self.assertNotEqual(original, (self.out / "egress/local-publishers.conf").read_text())
        self.assertNotEqual(relay["command"], changed["services"]["egress-local-publishers"]["command"])
        # Reproduce startup in a disposable folder. The arguments have
        # one dollar for each pair in the reusable Compose document.
        shell, option, start, *args = [s.replace("$$", "$") for s in relay["command"]]
        write, sep, _ = start.partition(" && exec nginx ")
        self.assertTrue(sep)
        self.invoke(shell, option, write.replace("/tmp/relay.conf", "./relay.conf"), *args)
        self.assertEqual((self.root / "relay.conf").read_text(), original)

    def test_the_local_listener_uses_the_declared_image_port_and_strategy(self):
        cfg = self.render()
        web = cfg["services"]["local-publishers"]
        for obj, key, value in ((web, "image", "other:1"), (web["environment"], "PORT", "8091"),
                                (web["labels"], "vps-scaffold.deploy.strategy", "blue-green")):
            before, obj[key] = obj[key], value
            self.assertIn("declared image, port and stop-first", self.verify(cfg, 1))
            obj[key] = before
        relay = cfg["services"]["egress-local-publishers"]
        relay["command"][-1] = relay["command"][-1].replace("8090", "8091")
        self.assertIn("listener differs", self.verify(cfg, 1))

    def test_no_direct_ports_on_declared_services_even_without_a_grant(self):
        path = self.app / "backbar.yaml"
        path.write_text(path.read_text() + "services:\n  - {name: worker, image: app, command: [/app/worker], "
                        "health: {command: [CMD, /app/healthcheck]}}\n")
        dec = self.app / "backbar-decisions.yaml"
        for grant in (True, False):
            if not grant:
                dec.write_text(dec.read_text().split("grants:")[0])
            cfg = self.render(enforced=False)
            self.verify(cfg)
            for name in ("local-publishers", "local-publishers--worker"):
                svc = cfg["services"][name]
                svc["ports"] = [{"target": 9090, "published": "18091", "protocol": "tcp"}]
                self.assertIn("cannot publish ports directly", self.verify(cfg, 1))
                del svc["ports"]

    def test_an_unreadable_decision_gives_no_authority_and_holds_no_other_copy(self):
        with_port = self.render()
        dec = self.app / "backbar-decisions.yaml"
        dec.write_text(dec.read_text().split("grants:")[0])
        without = self.render()
        for invalid in ("grants: [\n", None):
            if invalid is None:
                dec.unlink()
            else:
                dec.write_text(invalid)
            self.invoke(sys.executable, "-I", RENDER, self.root, self.out, self.app.name)
            self.verify(without)
            self.assertIn("without its own loopback grant", self.verify(with_port, 1))

    def test_the_checkout_checks_both_the_source_and_the_resolved_binding(self):
        cfg = self.render()
        template = (self.src / "ansible/roles/deploy-user/templates/deploy.j2").read_text()
        fn = "verify_publications() {"
        body = fn + template.split(fn, 1)[1].split("\n}", 1)[0] + "\n}"
        body = body.replace("{% raw %}", "").replace("{% endraw %}", "")
        self.assertIn("\nverify_publications\nproject_compose pull", template)
        command = ('project_compose() { cat config.json; }\n'
                   'docker() { if [ "$1" = version ]; then echo "$ENGINE"; else command docker "$@"; fi; }\n'
                   + body + "\nverify_publications")
        def check(engine, want):
            (self.root / "config.json").write_text(json.dumps(cfg))
            result = subprocess.run(["bash", "-euo", "pipefail", "-c", command], cwd=self.root,
                                    env=dict(os.environ, ENGINE=engine), text=True, capture_output=True)
            self.assertEqual(result.returncode, want, result.stdout + result.stderr)
            return result.stderr
        check("29.0", 0)
        self.assertIn("Docker 28", check("27.5", 1))
        port, = cfg["services"]["egress-local-publishers"]["ports"]
        port["host_ip"] = "0.0.0.0"
        self.assertIn("only binding", check("29.0", 1))
        port["host_ip"] = "127.0.0.1"
        dec = self.app / "backbar-decisions.yaml"
        dec.write_text(dec.read_text().split("grants:")[0])
        self.invoke(sys.executable, "-I", self.src / "scripts/server/render-backbar-compose.py", "--root", self.root)
        self.assertIn("out of sync", check("29.0", 1))

    def test_an_unrelated_unreadable_decision_does_not_remove_a_valid_relay(self):
        cfg = self.render()
        other = self.root / "apps/other"
        other.mkdir()
        shutil.copyfile(self.app / "backbar.yaml", other / "backbar.yaml")
        self.verify(cfg)
        (other / "backbar-decisions.yaml").write_text("grants: [\n")
        self.verify(cfg)
        shutil.copyfile(self.app / "backbar-decisions.yaml", other / "backbar-decisions.yaml")
        self.assertIn("Only one copy", self.verify(cfg, 1))

    def test_the_hold_keeps_a_refused_worker_with_the_longest_copy_name(self):
        name = "a" * 63
        child = "w" * 32
        old = self.app.name
        self.app = self.app.rename(self.app.with_name(name))
        for path in (self.root / "docker-compose.yml", self.app / "backbar-decisions.yaml"):
            path.write_text(path.read_text().replace(old, name))
        path = self.app / "backbar.yaml"
        path.write_text(path.read_text() + "services:\n  - {name: " + child + ", image: app, command: [/app/worker], "
                        "health: {command: [CMD, /app/healthcheck]}}\n")
        cfg = self.render()
        self.verify(cfg)
        self.privilege(cfg)
        config = self.root / "config.json"
        config.write_text(json.dumps(cfg))
        labels = self.root / "labels.json"
        ref = cfg["services"][name]["image"]
        fixture = {service["image"]: {} for service in cfg["services"].values()}
        fixture[ref] = {"org.backbar.gateway.build": "unknown"}
        labels.write_text(json.dumps(fixture))
        holds = self.root / "holds"
        self.invoke(sys.executable, "-I", self.src / "scripts/server/check-app-declarations.py",
                    "--root", self.root, "--labels", labels, "--compose-config", config, "--holds", holds, want=1)
        row, = holds.read_text().splitlines()
        self.assertEqual(row.split("\t")[0], name)
        self.assertEqual(set(row.split("\t")[1].split()), {name, "egress-" + name, name + "--" + child})

    def test_the_shell_accepts_the_longest_copy_with_its_own_relay(self):
        for name in ("deploy.j2", "vps-deploy.j2"):
            text = (self.src / "ansible/roles/deploy-user/templates" / name).read_text()
            regex = next(s for s in text.splitlines() if s.startswith("name_re="))
            line = next(s for s in text.splitlines() if 'if [[ ! "$s" =~ $name_re' in s)
            check = regex + "\napp=$1; s=$2\n" + line.split("then")[0] + "then exit 1; fi"
            app = "a" * 63
            self.invoke("bash", "-c", check, "hold", app, "egress-" + app)
            self.invoke("bash", "-c", check, "hold", app, app + "--" + "w" * 32)
            for wrong in (app + "--" + "w" * 33, app + "--_x", "egress-" + "b" * 63, "egress-" + app + "b", "-flag", "two words"):
                self.invoke("bash", "-c", check, "hold", app, wrong, want=1)

    def test_the_relay_stays_isolated(self):
        cfg = self.render()
        opts = cfg["networks"]["egress_out"]["driver_opts"]
        for setting, value in (("enable_icc", "true"), ("gateway_mode_ipv4", "routed"),
                               ("trusted_host_interfaces", "eth0")):
            key = "com.docker.network.bridge." + setting
            old = opts.copy()
            opts[key] = value
            self.assertIn("must isolate", self.verify(cfg, 1))
            opts.clear()
            opts.update(old)
        network = cfg["networks"]["local-publishers_egress"]
        network["driver"] = "macvlan"
        self.assertIn("fixed internal address", self.verify(cfg, 1))
        del network["driver"]
        relay = cfg["services"]["egress-local-publishers"]
        net = relay["networks"]["local-publishers_egress"]
        net["ipv4_address"] = "bad"
        self.assertIn("fixed internal address", self.verify(cfg, 1))

    def test_a_local_publisher_and_its_worker_can_send_the_granted_mail(self):
        (self.root / "ansible").mkdir()
        inventory = self.root / "ansible/inventory.yml"
        inventory.write_text("all:\n  children:\n    servers:\n      hosts:\n"
                             "        test: {mail_relay: smtp.example.org:587}\n")
        with (self.app / "backbar.yaml").open("a") as f:
            f.write("email: {purpose: Send notices}\nservices:\n"
                    "  - {name: worker, image: app, command: [/app/worker], "
                    "health: {command: [CMD, /app/healthcheck]}}\n")
        with (self.app / "backbar-decisions.yaml").open("a") as f:
            f.write("  email: {why: Send notices}\n")
        cfg = self.render()
        self.verify(cfg)
        for name in ("local-publishers", "local-publishers--worker"):
            hosts = cfg["services"][name]["extra_hosts"]
            if isinstance(hosts, list):
                hosts = dict(h.split("=", 1) for h in hosts)
            self.assertEqual(hosts["smtp.example.org"], "10.231.0.2")
        inventory.write_text(inventory.read_text().replace("587", "465"))
        self.assertIn("differs from the decisions", self.verify(cfg, 1))

    def test_stale_markers_cannot_add_outbound_access(self):
        cfg = self.render()
        path = self.app / "docker-compose.yml"
        original = path.read_text()
        for marker in ("scaffold-egress: feed.example.org", "scaffold-egress-open", "scaffold-egress-services: other"):
            path.write_text(f"# {marker} -- stale\n" + original)
            self.assertIn("differs from the decisions", self.verify(cfg, 1))
            msg = self.invoke(sys.executable, "-I", RENDER, self.root, self.out, self.app.name, want=1)
            self.assertIn("differs from the decisions", msg)

    def test_a_held_image_also_holds_its_local_relay(self):
        self.check_previous_listener([])

    def test_an_old_image_label_holds_the_copy_and_its_declared_worker(self):
        path = self.app / "backbar.yaml"
        path.write_text(path.read_text() + "services:\n  - {name: worker, image: app, command: [/app/worker], "
                        "health: {command: [CMD, /app/healthcheck]}}\n")
        self.check_previous_listener([self.app.name + "--worker"])

    def check_previous_listener(self, workers):
        import yaml
        path = self.app / "backbar.yaml"
        previous = yaml.safe_load(path.read_text())
        path.write_text(path.read_text().replace("port: 8090", "port: 8091"))
        cfg = self.render()
        config = self.root / "config.json"
        config.write_text(json.dumps(cfg))
        labels = self.root / "labels.json"
        ref = cfg["services"][self.app.name]["image"]
        fixture = {service["image"]: {} for service in cfg["services"].values()}
        fixture[ref] = {"run.backbar.declaration": json.dumps(previous)}
        labels.write_text(json.dumps(fixture))
        holds = self.root / "holds"
        self.invoke(sys.executable, "-I", self.src / "scripts/server/check-app-declarations.py",
                    "--root", self.root, "--labels", labels, "--compose-config", config, "--holds", holds, want=1)
        row, = holds.read_text().splitlines()
        app, services, why = row.split("\t")
        self.assertEqual(app, self.app.name)
        self.assertEqual(services.split(), [app, "egress-" + app, *workers])
        self.assertIn("label differs", why)
        # A held relay may not forward to a changed app either.
        fixture[ref] = {"run.backbar.declaration": json.dumps(yaml.safe_load(path.read_text()))}
        relay = "egress-" + app
        fixture[cfg["services"][relay]["image"]] = {"org.backbar.gateway.build": "unknown"}
        labels.write_text(json.dumps(fixture))
        self.invoke(sys.executable, "-I", self.src / "scripts/server/check-app-declarations.py",
                    "--root", self.root, "--labels", labels, "--compose-config", config, "--holds", holds, want=1)
        row, = holds.read_text().splitlines()
        self.assertEqual(row.split("\t")[0], app)
        self.assertEqual(row.split("\t")[1].split(), [app, relay])

    def test_shell_deploy_recreates_the_pair_even_without_dependencies(self):
        cfg = self.render()
        # Run the same function the shell uses during both deploy and rollback.
        # Stand in for Docker's view of the old networks, changing one at a time.
        template = (self.src / "ansible/roles/deploy-user/templates/vps-deploy.j2").read_text()
        fn = "services_on_changed_networks() {"
        body = fn + template.split(fn, 1)[1].split("\n}", 1)[0] + "\n}"
        body = body.replace("{% raw %}", "").replace("{% endraw %}", "")
        stub = self.root / "docker"
        stub.write_text('#!/bin/sh\n[ "$1 $2" = "network inspect" ] && [ "$3" = "$CHANGED" ] || exit 1\n'
                        'echo \'{"Driver":"previous"}\'\n')
        stub.chmod(0o700)
        command = "project_compose() { cat; }\n" + body + "\nservices_on_changed_networks"
        for network in ("local-publishers_proxy", "egress_out", "local-publishers_egress", "absent"):
            env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"], CHANGED="deploy_" + network)
            result = subprocess.run(["bash", "-c", command], input=json.dumps(cfg),
                                    text=True, capture_output=True, cwd=self.root, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            selected = set(result.stdout.splitlines()) - {"caddy"}
            want = set() if network == "absent" else {self.app.name, "egress-" + self.app.name}
            self.assertEqual(selected, want, result.stderr)

    def test_resume_after_a_held_port_change_recreates_the_proxy(self):
        import hashlib
        path = self.app / "backbar.yaml"
        dec = self.app / "backbar-decisions.yaml"
        def listener():
            cfg = self.render()
            self.verify(cfg)
            relay = "egress-" + self.app.name
            conf = (self.out / "egress/local-publishers.conf").read_bytes()
            labels = cfg["services"][relay]["labels"]
            self.assertEqual(labels["vps-scaffold.local-listener"], hashlib.sha256(conf).hexdigest())
            return self.invoke("docker", "compose", "-p", "deploy", "config", "--hash", relay)

        running = listener()
        path.write_text(path.read_text().replace("port: 8090", "port: 8091"))
        held = listener()
        dec.write_text(dec.read_text().replace("sha256:8d", "sha256:9d"))
        resumed = listener()
        self.assertNotEqual(running, resumed)
        self.assertEqual(held, resumed)

    def test_existing_outbound_grants_still_apply(self):
        decl = self.app / "backbar.yaml"
        dec = self.app / "backbar-decisions.yaml"
        decl.write_text(decl.read_text() + "outbound: [{host: feed.example.org}]\n")
        dec.write_text(dec.read_text() + "  outbound: [{host: feed.example.org, why: updates}]\n")
        cfg = self.render()
        self.verify(cfg)
        conf = (self.out / "egress/local-publishers.conf").read_text()
        self.assertIn("proxy_pass 10.231.0.3:8090;", conf)
        self.assertIn("feed.example.org:443", conf)
        # A6. The outbound overlay supplies the address when it allocates
        # the proxy. The copy's own compose file cannot know it yet.
        self.assertNotIn("VPS_EGRESS_PROXY", (self.app / "docker-compose.yml").read_text())
        self.assertIn("VPS_EGRESS_PROXY", (self.out / "egress.yml").read_text())
        self.assertEqual(cfg["services"]["local-publishers"]["environment"]["VPS_EGRESS_PROXY"], "10.231.0.2")

    def test_the_resolved_bindings_and_relay_are_checked(self):
        cfg = self.render()
        self.assertIn("Docker 28", self.verify(cfg, 1, "27.5.1"))
        self.verify(cfg, version="28.0.0")
        services = cfg["services"]
        relay = services["egress-local-publishers"]
        port, = relay["ports"]
        for key, value in (("host_ip", "0.0.0.0"), ("published", "18091"), ("target", 8090), ("protocol", "udp")):
            other = dict(port)
            other[key] = value
            relay["ports"] = [other]
            self.assertIn("only binding", self.verify(cfg, 1))
        relay["ports"] = [port]
        services["caddy"]["ports"] = [{"published": "18089-18092", "target": 9000}]
        self.assertIn("cannot also publish", self.verify(cfg, 1))
        del services["caddy"]["ports"]
        services["local-publishers"]["networks"]["local-publishers_egress"]["ipv4_address"] = "10.231.0.5"
        self.assertIn("fixed internal address", self.verify(cfg, 1))


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class ProxyExact(unittest.TestCase):
    """Review 2026-12-07 (R2, H2): an egress proxy must equal the rendered one
    exactly; whatever another file adds or changes is refused."""

    def setUp(self):
        self.r = Repo()
        self.r.setting("egress_enforced: true\n")
        self.r.app("notes", "# scaffold-egress: api.example.org -- x\n")
        with open(os.path.join(self.r.dir, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - .generated/caddy/networks.yml\n  - apps/notes/docker-compose.yml\n"
                    "services:\n  caddy:\n    image: x\n")
        os.makedirs(os.path.join(self.r.dir, "scaffold"))
        os.symlink(os.path.join(HERE, ".."), os.path.join(self.r.dir, "scaffold", "docker"))
        rc, _, err = self.r.run("notes")
        self.assertEqual(rc, 0, err)
        with open(os.path.join(self.r.out, "networks.yml"), "w") as f:
            f.write("include:\n  - egress.yml\nservices:\n  notes:\n    networks:\n      - notes_proxy\n"
                    "networks:\n  notes_proxy: {}\n")

    def cfg(self):
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=self.r.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        return json.loads(c.stdout)

    def verify(self, c):
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", self.r.dir, "29.0"], input=json.dumps(c),
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_the_rendered_proxy_passes(self):
        rc, err = self.verify(self.cfg())
        self.assertEqual(rc, 0, err)

    def test_changes_to_the_proxy_are_refused(self):
        for name, change in {
            "an entrypoint added": lambda p: p.update(entrypoint=["/bin/sh", "-c"]),
            "a command changed": lambda p: p.update(command=["nginx", "-c", "/tmp/mine.conf"]),
            "another image": lambda p: p.update(image="alpine:3"),
            "root": lambda p: p.update(user="0:0"),
            "a capability": lambda p: p.update(cap_add=["NET_RAW"]),
            "an environment": lambda p: p.update(environment={"A": "b"}),
            "another configuration": lambda p: p["volumes"][0].update(source="/tmp/mine.conf"),
            "another network": lambda p: p["networks"].update(edge=None),
        }.items():
            with self.subTest(name):
                c = self.cfg()
                change(c["services"]["egress-notes"])
                rc, err = self.verify(c)
                self.assertEqual(rc, 1, name)
                self.assertIn("egress-notes: differs from the service the renderer wrote", err)

    def test_an_app_file_that_includes_a_change_to_the_proxy_is_refused(self):
        with open(os.path.join(self.r.dir, "apps", "notes", "tweak.yml"), "w") as f:
            f.write("services:\n  egress-notes:\n    entrypoint: [\"/bin/sh\", \"-c\"]\n")
        path = os.path.join(self.r.dir, "apps", "notes", "docker-compose.yml")
        body = open(path).read()
        with open(path, "w") as f:
            f.write("include:\n  - tweak.yml\n" + body)
        rc, err = self.verify(self.cfg())
        self.assertEqual(rc, 1)
        self.assertIn("a name the scaffold keeps", err)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class VerifyWithCompose(unittest.TestCase):
    """The forms the reviewer reproduced, through docker compose config: each
    is missed by the line reader and must be refused by the verifier."""

    APPS = {
        "flow-style networks": "services:\n  notes:\n    image: x\n    user: \"65532:65532\"\n    networks: {backend: {}}\n"
                               "networks: {backend: {}}\n",
        "networks: [default]": "services:\n  notes:\n    image: x\n  notes-worker:\n    image: x\n    networks: [default]\n",
        "network_mode service:caddy": "services:\n  notes:\n    image: x\n  notes-worker:\n    image: x\n"
                                      "    network_mode: \"service:caddy\"\n",
        "network_mode container": "services:\n  notes:\n    image: x\n  notes-worker:\n    image: x\n"
                                  "    network_mode: \"container:somewhere\"\n",
        "a named network": "services:\n  notes:\n    image: x\n    networks:\n      - backend\nnetworks:\n  backend:\n"
                           "    name: shared_internet\n",
    }

    def test_compose_forms_are_refused(self):
        for name, compose in self.APPS.items():
            with self.subTest(name):
                r = Repo()
                r.setting("egress_enforced: true\n")
                r.app("notes", compose=compose)
                with open(os.path.join(r.dir, "docker-compose.yml"), "w") as f:
                    f.write("include:\n  - .generated/caddy/networks.yml\n  - apps/notes/docker-compose.yml\n"
                            "services:\n  caddy:\n    image: x\n")
                rc, _, err = r.run("notes")
                self.assertEqual(rc, 0, err)
                with open(os.path.join(r.out, "networks.yml"), "w") as f:
                    f.write("include:\n  - egress.yml\nservices:\n  notes:\n    networks:\n      - notes_proxy\n"
                            "networks:\n  notes_proxy: {}\n")
                cfg = subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=r.dir,
                                     capture_output=True, text=True)
                self.assertEqual(cfg.returncode, 0, cfg.stderr)
                p = subprocess.run([sys.executable, "-I", RENDER, "--verify", r.dir, "29.1.0"],
                                   input=cfg.stdout, capture_output=True, text=True)
                self.assertEqual(p.returncode, 1, f"{name}: {p.stderr}")


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class CaddyExtension(unittest.TestCase):
    """Review 2026-12-07, H1: server repos extend Caddy from an app's file
    with a mount and a setting (the static-site and board apps do). That is
    allowed, in every state; anything else an app adds to Caddy is refused."""

    def run_with(self, caddy, enforced=False):
        r = Repo()
        if enforced:
            r.setting("egress_enforced: true\n")
        r.app("sites", compose="services:\n  sites:\n    image: x\n    user: \"65532:65532\"\n" + caddy +
              "volumes:\n  sites_www: {}\n")
        with open(os.path.join(r.dir, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - .generated/caddy/networks.yml\n  - apps/sites/docker-compose.yml\n"
                    "services:\n  caddy:\n    image: x\n")
        rc, _, err = r.run("sites")
        self.assertEqual(rc, 0, err)
        os.makedirs(r.out, exist_ok=True)
        inc = "include:\n  - egress.yml\n" if os.path.exists(os.path.join(r.out, "egress.yml")) else ""
        with open(os.path.join(r.out, "networks.yml"), "w") as f:
            f.write(inc)
            f.write("services:\n  caddy:\n    networks:\n      - sites_proxy\n  sites:\n    networks:\n"
                    "      - sites_proxy\nnetworks:\n  sites_proxy: {}\n")
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=r.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", r.dir, "29.0"], input=c.stdout,
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_volumes_and_environment_pass(self):
        caddy = "  caddy:\n    volumes:\n      - sites_www:/srv/www:ro\n    environment:\n      - SECRET=${SECRET:-}\n"
        for enforced in (False, True):
            rc, err = self.run_with(caddy, enforced)
            self.assertEqual(rc, 0, err)

    def test_caddy_mounts_must_be_the_apps_own_and_read_only(self):
        """Review 2026-12-07, N2."""
        for name, caddy, ok in [
            ("its own volume, read-only", "  caddy:\n    volumes:\n      - sites_www:/srv/www:ro\n", True),
            ("its own path, read-only", "  caddy:\n    volumes:\n      - ./www:/srv/www:ro\n", True),
            ("the host's root", "  caddy:\n    volumes:\n      - /:/host:ro\n", False),
            ("another app's folder", "  caddy:\n    volumes:\n      - ../other:/srv/x:ro\n", False),
            ("its own volume, writable", "  caddy:\n    volumes:\n      - sites_www:/srv/www\n", False),
            ("its own path, writable", "  caddy:\n    volumes:\n      - ./www:/srv/www\n", False),
        ]:
            with self.subTest(name):
                rc, err = self.run_with(caddy)
                self.assertEqual(rc == 0, ok, f"{name}: {err}")

    def test_other_keys_are_refused(self):
        for key in ("entrypoint: [\"/bin/sh\"]", "user: \"0:0\"", "cap_add: [NET_ADMIN]", "pid: host",
                    "privileged: true", "networks: [sites_backend]"):
            with self.subTest(key):
                rc, err = self.run_with(f"  caddy:\n    {key}\n" + ("networks:\n  sites_backend: {}\n"
                                                                   if "sites_backend" in key else ""))
                self.assertEqual(rc, 1, key)
                self.assertIn("to caddy", err)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class GatewayAlertsReachTheGateway(unittest.TestCase):
    """The gateway's alert settings arrive through the app's own .env, which
    passes the stack gate; the host path the first delivery used is refused."""

    GATEWAY = "services:\n  auth:\n    image: x\n    env_file:\n{lines}"
    OWN = "      - path: ./.env\n        required: false\n"
    HOST = "      - path: /etc/vps-scaffold/gateway-alerts.env\n        required: false\n"

    def gate(self, lines, rendered=False):
        r = Repo()
        r.app("auth", snippet="# scaffold-gateway-domains: example.org\n", compose=self.GATEWAY.format(lines=lines))
        with open(os.path.join(r.dir, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - apps/auth/docker-compose.yml\n")
        if rendered:
            # What vps-secrets-render --gateway-alerts leaves in the release.
            alerts = os.path.join(r.dir, "gateway-alerts.env")
            with open(alerts, "w") as f:
                f.write("NTFY_URL=https://ntfy.example.org/alerts\nNTFY_TOKEN=tk_abcdefghijklmnopqrstuvwxyz012\n")
            os.chmod(alerts, 0o600)
            loader = importlib.machinery.SourceFileLoader("vps_secrets_render", SECRETS_RENDER)
            spec = importlib.util.spec_from_loader("vps_secrets_render", loader)
            mod = importlib.util.module_from_spec(spec)
            loader.exec_module(mod)
            self.assertEqual(mod.main(["--repo", r.dir, "--owner", pwd.getpwuid(os.getuid()).pw_name,
                                       "--state-dir", os.path.join(r.dir, "state"), "--gateway-alerts", alerts]), 0)
            self.assertIn("NTFY_TOKEN=tk_", open(os.path.join(r.dir, "apps", "auth", ".env")).read())
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=r.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", r.dir, "29.0"], input=c.stdout,
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_the_rendered_env_passes(self):
        rc, err = self.gate(self.OWN, rendered=True)
        self.assertEqual(rc, 0, err)

    def test_the_host_path_is_still_refused(self):
        for name, lines in [("alone", self.HOST), ("beside the app's own .env", self.OWN + self.HOST)]:
            with self.subTest(name):
                rc, err = self.gate(lines)
                self.assertEqual(rc, 1, err)
                self.assertIn("env_file /etc/vps-scaffold/gateway-alerts.env lies outside apps/auth/", err)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class PathsStayInTheApp(unittest.TestCase):
    """Review 2026-12-07, N2: an app's files reach no file outside
    apps/<app>/, by env_file, a bind mount, configs or secrets, or extends."""

    def run_with(self, extra_service, extra_top=""):
        r = Repo()
        r.app("witness", compose="services:\n  witness:\n    image: x\n    env_file:\n      - path: ./.env\n"
                                 "        required: false\n")
        r.app("probe", compose="services:\n  probe:\n    image: x\n" + extra_service + extra_top)
        with open(os.path.join(r.dir, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - apps/witness/docker-compose.yml\n  - apps/probe/docker-compose.yml\n")
        with open(os.path.join(r.dir, "apps", "witness", ".env"), "w") as f:
            f.write("WITNESS_SECRET=x\n")
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=r.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", r.dir, "29.0"], input=c.stdout,
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_its_own_files_pass(self):
        rc, err = self.run_with("    env_file:\n      - path: ./.env\n        required: false\n"
                                "    volumes:\n      - ./conf:/conf:ro\n")
        self.assertEqual(rc, 0, err)

    def test_paths_outside_are_refused(self):
        for name, svc, top in [
            ("another app's .env", "    env_file:\n      - ../witness/.env\n", ""),
            ("a bind mount of another app's folder", "    volumes:\n      - ../witness:/w:ro\n", ""),
            ("a bind mount of the host", "    volumes:\n      - /etc:/hostetc:ro\n", ""),
            ("extends from another app's file", "    extends:\n      file: ../witness/docker-compose.yml\n"
                                                "      service: witness\n", ""),
            ("a config file outside", "    configs:\n      - c\n", "configs:\n  c:\n    file: ../witness/.env\n"),
            ("a secret file outside", "    secrets:\n      - s\n", "secrets:\n  s:\n    file: ../witness/.env\n"),
        ]:
            with self.subTest(name):
                rc, err = self.run_with(svc, top)
                self.assertEqual(rc, 1, f"{name}: {err}")
                self.assertIn("outside apps/probe/", err)

    def test_variables_in_paths_are_refused(self):
        """Review 2026-12-07, P1: the app's files are read unfilled, so a
        ${VARIABLE} in a path is refused, and the filled-in stack is checked
        as well."""
        up = "/".join(["${X:-..}"] * 12)
        for name, svc in [
            ("a bind source", f"    volumes:\n      - ./{up}/etc:/hostetc:ro\n"),
            ("an env_file", "    env_file:\n      - path: ./${X:-..}/witness/.env\n"),
        ]:
            with self.subTest(name):
                rc, err = self.run_with(svc)
                self.assertEqual(rc, 1, f"{name}: {err}")
                self.assertIn("carries a variable", err)

    def test_a_variable_in_an_include_path_is_refused(self):
        r = Repo()
        r.app("probe", compose="include:\n  - ${X:-.}/more.yml\nservices:\n  probe:\n    image: x\n")
        with open(os.path.join(r.dir, "apps", "probe", "more.yml"), "w") as f:
            f.write("services:\n  probe-more:\n    image: x\n")
        with open(os.path.join(r.dir, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - apps/probe/docker-compose.yml\n")
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=r.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", r.dir, "29.0"], input=c.stdout,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("include path carries a variable", p.stderr)

    def test_volumes_from_another_app_is_refused_in_every_state(self):
        """Review 2026-12-07, P2."""
        for name, svc in [
            ("another app's service", "    volumes_from:\n      - witness\n"),
            ("a container", "    volumes_from:\n      - container:deploy-witness-1\n"),
        ]:
            with self.subTest(name):
                rc, err = self.run_with(svc)
                self.assertEqual(rc, 1, f"{name}: {err}")
                self.assertIn("volumes_from", err)


if __name__ == "__main__":
    unittest.main()
