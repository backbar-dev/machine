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
