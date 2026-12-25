#!/usr/bin/env python3
"""Tests for declared links between two apps (docker/render-app-links.py).

An app that listens declares who may reach it with

    # scaffold-link-from: <caller> <port> <purpose> -- <why>

and the renderer gives the pair one internal network, link_<a>_<b>, joined by
the two web services alone. These tests were written from the design, not
the implementation: each builds a small server repo, renders it with
render-caddy-routes.sh, resolves it with `docker compose config`, and holds
the deploy check (render-app-links.py --verify, and render-egress.py --verify,
which calls it) and the runtime audit (check-compose-hardening.py
--app-links) to the guarantee: exactly two apps on the network, never Caddy,
never a third service, never the internet, never a link nobody declared.

    python3 -I docker/tests/test_render_app_links.py

Cases that need `docker compose` are skipped when it is missing.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCAFFOLD = os.path.abspath(os.path.join(HERE, "..", ".."))
LINKS = os.path.join(SCAFFOLD, "docker", "render-app-links.py")
EGRESS = os.path.join(SCAFFOLD, "docker", "render-egress.py")
ROUTES = os.path.join(SCAFFOLD, "docker", "render-caddy-routes.sh")
SYNC = os.path.join(SCAFFOLD, "scripts", "server", "check-generated-sync.sh")
AUDIT = os.path.join(SCAFFOLD, "ansible", "files", "compose-audit", "check-compose-hardening.py")
SHAPES = os.path.join(HERE, "fixtures", "server-shapes")
PROJECT = "deploy"
NET = "link_frontdesk_harbour"

HAVE_COMPOSE = bool(shutil.which("docker")) and subprocess.run(
    ["docker", "compose", "version"], capture_output=True).returncode == 0

# Each app has a web service, a worker and a database, so that "only the web
# service joins" is tested against real neighbours. The web service and the
# worker each share a network with the database alone, so that the existing
# internal_network_isolated control passes the app as it stands.
def compose(app, marker="", join=None, extra="", extra_networks=""):
    """An app's compose file. join maps a service of the app to further
    networks it joins; extra adds services, extra_networks adds networks."""
    join = join or {}

    own = {app: [f"{app}_backend"], f"{app}-worker": [f"{app}_jobs"], f"{app}-db": [f"{app}_backend", f"{app}_jobs"]}

    def nets(svc):
        return "    networks:\n" + "".join(f"      - {n}\n" for n in own[svc] + join.get(svc, []))
    return (f"{marker}services:\n"
            f"  {app}:\n    image: example/{app}:1\n    user: \"65532:65532\"\n{nets(app)}"
            f"  {app}-worker:\n    image: example/{app}:1\n    user: \"65532:65532\"\n{nets(app + '-worker')}"
            f"  {app}-db:\n    image: postgres:18\n{nets(app + '-db')}"
            f"{extra}networks:\n  {app}_backend: {{}}\n  {app}_jobs: {{}}\n{extra_networks}")


SNIPPET = """{marker}# scaffold-lint: public -- the test app
{app}.example.org {{
\timport strip_client_identity
\treverse_proxy {app}:8080 {{
\t\timport strip_auth_cookie
\t}}
}}
"""

LIFECYCLE = "# scaffold-link-from: frontdesk 8081 lifecycle -- the Front desk calls the lifecycle listener\n"
MAIL = "# scaffold-link-from: harbour 2525 mail -- harbour sends mail to the capture listener\n"
ROWS = [f"{NET}\tfrontdesk\tharbour\t8081\tlifecycle", f"{NET}\tharbour\tfrontdesk\t2525\tmail"]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def slurp(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


class Server:
    """A temporary server repo with the scaffold symlinked in."""

    def __init__(self, scaffold=SCAFFOLD, enforced=False):
        self.dir = tempfile.mkdtemp(prefix="links-")
        self.out = os.path.join(self.dir, ".generated", "caddy")
        os.symlink(scaffold, os.path.join(self.dir, "scaffold"))
        with open(os.path.join(self.dir, ".env"), "w") as f:
            f.write("DOMAIN=example.org\n")
        if enforced:
            self.write(".scaffold-server.yml", "egress_enforced: true\n")
        self.included = []

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, rel, text):
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def read(self, rel):
        p = os.path.join(self.dir, rel)
        return slurp(p) if os.path.exists(p) else None

    def gen(self, name):
        return self.read(os.path.join(".generated", "caddy", name))

    def app(self, name, compose_marker="", caddy_marker="", extra="", extra_networks="", include=True, join=None):
        self.write(f"apps/{name}/docker-compose.yml",
                   compose(name, compose_marker, join, extra, extra_networks))
        self.write(f"apps/{name}/{name}.caddy", SNIPPET.format(app=name, marker=caddy_marker))
        if include and name not in self.included:
            self.included.append(name)
        self.root()

    def root(self):
        body = "include:\n  - scaffold/docker/caddy.base.yml\n  - .generated/caddy/networks.yml\n"
        body += "".join(f"  - apps/{a}/docker-compose.yml\n" for a in self.included)
        self.write("docker-compose.yml", body)

    def render(self, out=None):
        args = ["bash", os.path.join(self.dir, "scaffold", "docker", "render-caddy-routes.sh"), self.dir]
        if out:
            args.append(out)
        p = run(args)
        return p.returncode, p.stdout, p.stderr

    def render_links(self, out, *apps):
        p = run([sys.executable, "-I", LINKS, self.dir, out, *apps])
        return p.returncode, p.stdout, p.stderr

    def snapshot(self):
        snap = {}
        for root, _, files in os.walk(self.out):
            for f in files:
                p = os.path.join(root, f)
                snap[os.path.relpath(p, self.out)] = slurp(p, "rb")
        return snap

    def config(self):
        c = run(["docker", "compose", "-p", PROJECT, "config", "--format", "json"], cwd=self.dir)
        if c.returncode != 0:
            raise AssertionError("docker compose config failed: " + c.stderr)
        return json.loads(c.stdout)

    def verify_links(self, cfg):
        p = run([sys.executable, "-I", LINKS, "--verify", self.dir], input=json.dumps(cfg))
        return p.returncode, p.stderr

    def verify_egress(self, cfg):
        p = run([sys.executable, "-I", EGRESS, "--verify", self.dir, "29.0"], input=json.dumps(cfg))
        return p.returncode, p.stderr

    def audit(self, cfg, links=True):
        """The runtime audit in --compose-config mode; returns its per-container
        report. The test services are not hardened, so only the network
        controls are read from it."""
        cfg_path = os.path.join(self.dir, "audit-config.json")
        out = os.path.join(self.dir, "audit.json")
        with open(cfg_path, "w") as f:
            json.dump(cfg, f)
        args = [sys.executable, "-I", AUDIT, "--compose-config", cfg_path, "--compose-project", PROJECT,
                "--json", out]
        if links:
            tsv = os.path.join(self.out, "app-links.tsv")
            if not os.path.exists(tsv):
                # A server with no links has no file; give the audit an empty one.
                tsv = os.path.join(self.dir, "no-links.tsv")
                with open(tsv, "w") as f:
                    f.write("# no links\n")
            args += ["--app-links", tsv]
        p = run(args)
        if not os.path.exists(out):
            raise AssertionError(f"the audit wrote no report (rc {p.returncode}): {p.stderr[-500:]}")
        return json.loads(slurp(out))["containers"]

    def sync(self):
        p = run(["bash", SYNC], env=dict(os.environ, SERVER_ROOT=self.dir))
        return p.returncode, p.stdout + p.stderr


def on_network(cfg, net):
    return {s for s, v in (cfg.get("services") or {}).items() if net in ((v or {}).get("networks") or {})}


def rows(tsv):
    return [line for line in (tsv or "").splitlines() if line and not line.startswith("#")]


def overlay(pairs, extra_members=(), internal=True, extra_net_keys=""):
    """A hand-written app-links.yml: {network: [services]}."""
    services = {}
    for net, members in pairs.items():
        for m in list(members) + [m for n, m in extra_members if n == net]:
            services.setdefault(m, []).append(net)
    body = "services:\n"
    for svc, nets in services.items():
        body += f"  {svc}:\n    networks:\n" + "".join(f"      - {n}\n" for n in nets)
    body += "networks:\n"
    for net in pairs:
        body += f"  {net}:\n" + ("    internal: true\n" if internal else "    driver: bridge\n") + extra_net_keys
    return body


class Base(unittest.TestCase):
    def setUp(self):
        self.assertTrue(os.path.isfile(LINKS), "docker/render-app-links.py is missing (the feature is not built yet)")
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.cleanup()

    def server(self, **kw):
        s = Server(**kw)
        self.servers.append(s)
        return s

    def pair(self, enforced=False, marina=True):
        """frontdesk and harbour with both declarations, and marina, a third
        app with no link, rendered."""
        s = self.server(enforced=enforced)
        s.app("frontdesk", compose_marker=MAIL)
        s.app("harbour", compose_marker=LIFECYCLE)
        if marina:
            s.app("marina")
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        return s

    def assertRenderRefused(self, s, change, needle=None):
        """Render a good state, apply change, render again: the render must be
        refused with ERROR: lines and leave the committed bundle as it was."""
        rc, _, err = s.render()
        self.assertEqual(rc, 0, f"the starting state must render: {err}")
        before = s.snapshot()
        change(s)
        rc, _, err = s.render()
        self.assertEqual(rc, 1, f"render was not refused; stderr: {err}")
        self.assertIn("ERROR:", err)
        if needle:
            self.assertIn(needle, err)
        self.assertEqual(s.snapshot(), before, "a refused render changed the committed bundle")

    def assertDeployRefused(self, s, cfg):
        rc, err = s.verify_links(cfg)
        self.assertEqual(rc, 1, f"render-app-links.py --verify passed: {err}")
        self.assertIn("ERROR: links:", err)
        rc, err = s.verify_egress(cfg)
        self.assertEqual(rc, 1, f"render-egress.py --verify (the deploy check) passed: {err}")

    def assertAuditFails(self, s, cfg, service, key="link_network_declared"):
        report = s.audit(cfg)
        name = f"{PROJECT}-{service}-1"
        self.assertIn(name, report)
        self.assertEqual(report[name].get(key), "WARN", f"{name}: {report[name]}")


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class HappyPath(Base):
    def test_two_declarations_render_one_internal_network_for_the_two_web_services(self):
        s = self.pair()
        self.assertEqual(rows(s.gen("app-links.tsv")), ROWS)
        self.assertTrue(s.gen("app-links.tsv").startswith("#"), "the tsv starts with a # header")
        self.assertIsNotNone(s.gen("app-links.yml"))
        self.assertIn("app-links.yml", s.gen("networks.yml"))
        cfg = s.config()
        links = [k for k in cfg["networks"] if k.startswith("link_")]
        self.assertEqual(links, [NET], "one network for the pair, whatever the number of declarations")
        net = cfg["networks"][NET]
        self.assertIs(net.get("internal"), True)
        self.assertFalse(net.get("external"))
        self.assertEqual(net.get("name"), f"{PROJECT}_{NET}")
        self.assertEqual(on_network(cfg, NET), {"frontdesk", "harbour"})
        for svc in ("frontdesk", "harbour"):
            self.assertIsNone((cfg["services"][svc]["networks"][NET] or {}).get("aliases"))
        rc, err = s.verify_links(cfg)
        self.assertEqual(rc, 0, err)
        rc, err = s.verify_egress(cfg)
        self.assertEqual(rc, 0, err)
        report = s.audit(cfg)
        for svc in ("frontdesk", "harbour"):
            name = f"{PROJECT}-{svc}-1"
            self.assertEqual(report[name].get("link_network_declared"), "PASS", report[name])
            self.assertEqual(report[name].get("internal_network_isolated"), "PASS", report[name])
            self.assertEqual(report[name].get("proxy_network_exclusive"), "PASS", report[name])

    def test_the_renderer_called_directly_writes_the_same_files(self):
        s = self.pair()
        out = os.path.join(s.dir, "direct")
        rc, _, err = s.render_links(out, "frontdesk", "harbour", "marina")
        self.assertEqual(rc, 0, err)
        for f in ("app-links.yml", "app-links.tsv"):
            self.assertEqual(slurp(os.path.join(out, f)), s.gen(f), f)

    def test_a_marker_in_a_caddy_snippet_counts(self):
        s = self.server()
        s.app("frontdesk", caddy_marker=MAIL)
        s.app("harbour", caddy_marker=LIFECYCLE)
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rows(s.gen("app-links.tsv")), ROWS)

    def test_one_declaration_renders_the_same_network(self):
        s = self.server()
        s.app("frontdesk")
        s.app("harbour", compose_marker=LIFECYCLE)
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rows(s.gen("app-links.tsv")), ROWS[:1])
        cfg = s.config()
        self.assertEqual(on_network(cfg, NET), {"frontdesk", "harbour"})
        self.assertEqual(s.verify_links(cfg)[0], 0)

    def test_marker_boundaries_are_accepted(self):
        s = self.server()
        s.app("frontdesk", compose_marker="# scaffold-link-from: harbour 1 a -- lowest port\n"
                                          "# scaffold-link-from: harbour 65535 " + "a" * 32 + " -- highest\n")
        s.app("harbour")
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(rows(s.gen("app-links.tsv"))), 2)


class NoMarkers(Base):
    def base_scaffold(self):
        """The scaffold as it was where this branch left main, extracted from
        git, so the comparison is with a render without the feature."""
        base = run(["git", "-C", SCAFFOLD, "merge-base", "HEAD", "main"]).stdout.strip()
        if not base:
            self.skipTest("cannot find where this branch left main")
        d = tempfile.mkdtemp(prefix="links-base-")
        self.addCleanup(shutil.rmtree, d, True)
        arch = subprocess.run(["git", "-C", SCAFFOLD, "archive", "--format=tar", base], capture_output=True)
        self.assertEqual(arch.returncode, 0)
        subprocess.run(["tar", "-xf", "-", "-C", d], input=arch.stdout, check=True)
        return d

    def build(self, scaffold):
        s = self.server(scaffold=scaffold)
        s.app("frontdesk")
        s.app("harbour")
        # A marker in an app that is not enabled is ignored.
        s.app("marina", compose_marker="# scaffold-link-from: frontdesk 8081 lifecycle -- not enabled\n",
              include=False)
        return s

    def test_no_markers_write_nothing_and_change_nothing(self):
        new = self.build(SCAFFOLD)
        old = self.build(self.base_scaffold())
        rc, _, err = new.render()
        self.assertEqual(rc, 0, err)
        rc, _, err = old.render()
        self.assertEqual(rc, 0, err)
        self.assertIsNone(new.gen("app-links.yml"))
        self.assertIsNone(new.gen("app-links.tsv"))
        self.assertEqual(new.gen("networks.yml"), old.gen("networks.yml"))
        self.assertEqual(new.snapshot(), old.snapshot(), "the whole bundle must be what it was")

    def test_stale_files_are_removed_when_no_link_is_declared(self):
        s = self.build(SCAFFOLD)
        s.write(".generated/caddy/app-links.tsv", "# stale\n" + ROWS[0] + "\n")
        s.write(".generated/caddy/app-links.yml", "services: {}\n")
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        self.assertIsNone(s.gen("app-links.tsv"))
        self.assertIsNone(s.gen("app-links.yml"))
        self.assertNotIn("app-links", s.gen("networks.yml"))

    def test_the_direct_renderer_writes_nothing(self):
        s = self.build(SCAFFOLD)
        out = os.path.join(s.dir, "direct")
        os.makedirs(out)
        rc, _, err = s.render_links(out, "frontdesk", "harbour")
        self.assertEqual(rc, 0, err)
        self.assertEqual(os.listdir(out), [])


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class CaddyMayNotJoin(Base):
    def test_an_app_file_that_adds_caddy_to_the_link_is_refused(self):
        s = self.pair()
        s.app("frontdesk", compose_marker=MAIL, extra=f"  caddy:\n    networks:\n      - {NET}\n")
        cfg = s.config()
        self.assertIn("caddy", on_network(cfg, NET), "the harness must actually put caddy on the network")
        self.assertDeployRefused(s, cfg)
        self.assertAuditFails(s, cfg, "frontdesk")
        self.assertAuditFails(s, cfg, "harbour")

    def test_a_hand_edited_overlay_that_adds_caddy_is_refused(self):
        s = self.pair()
        s.write(".generated/caddy/app-links.yml", overlay({NET: ["frontdesk", "harbour"]},
                                                         extra_members=[(NET, "caddy")]))
        cfg = s.config()
        self.assertIn("caddy", on_network(cfg, NET))
        self.assertDeployRefused(s, cfg)
        self.assertAuditFails(s, cfg, "frontdesk")
        self.assertNotEqual(s.sync()[0], 0, "the drift check must see the hand edit too")


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class OnlyTwoMembers(Base):
    def test_a_third_member_is_refused(self):
        markers = {"harbour": LIFECYCLE, "frontdesk": MAIL, "marina": ""}
        for name, app, svc in (
            ("another app", "marina", "marina"),
            ("a worker of one of the two", "harbour", "harbour-worker"),
            ("a database of one of the two", "harbour", "harbour-db"),
            ("a worker of the other", "frontdesk", "frontdesk-worker"),
        ):
            with self.subTest(name):
                s = self.pair()
                s.app(app, compose_marker=markers[app], join={svc: [NET]})
                cfg = s.config()
                self.assertIn(svc, on_network(cfg, NET), "the harness must actually put the service on the network")
                self.assertDeployRefused(s, cfg)
                self.assertAuditFails(s, cfg, "harbour")
                self.assertAuditFails(s, cfg, svc)

    def test_a_hand_edited_overlay_with_a_third_member_is_refused(self):
        s = self.pair()
        s.write(".generated/caddy/app-links.yml", overlay({NET: ["frontdesk", "harbour"]},
                                                         extra_members=[(NET, "marina")]))
        cfg = s.config()
        self.assertDeployRefused(s, cfg)
        self.assertAuditFails(s, cfg, "marina")

    def test_half_a_link_is_refused(self):
        s = self.pair()
        s.write(".generated/caddy/app-links.yml", overlay({NET: ["frontdesk"]}))
        cfg = s.config()
        self.assertEqual(on_network(cfg, NET), {"frontdesk"})
        self.assertDeployRefused(s, cfg)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class MustBeInternal(Base):
    def test_a_hand_edited_overlay_that_is_not_internal_is_refused(self):
        s = self.pair()
        s.write(".generated/caddy/app-links.yml", overlay({NET: ["frontdesk", "harbour"]}, internal=False))
        cfg = s.config()
        self.assertFalse(cfg["networks"][NET].get("internal"))
        self.assertDeployRefused(s, cfg)
        self.assertAuditFails(s, cfg, "frontdesk")
        self.assertAuditFails(s, cfg, "harbour")

    def test_an_app_file_that_renames_or_externalises_the_link_is_refused(self):
        # Compose merges these silently over the rendered definition.
        for name, body in (("name:", "    name: shared_elsewhere\n"),
                           ("external", "    external: true\n"),
                           ("name: with the project", f"    name: other_{NET}\n")):
            with self.subTest(name):
                s = self.pair()
                s.app("harbour", compose_marker=LIFECYCLE, extra_networks=f"  {NET}:\n{body}")
                cfg = s.config()
                self.assertDeployRefused(s, cfg)
                # The renderer refuses it too: an app defines the link's key.
                rc, _, err = s.render()
                self.assertEqual(rc, 1, err)

    def test_a_hand_edited_overlay_with_a_name_is_refused(self):
        s = self.pair()
        s.write(".generated/caddy/app-links.yml", overlay({NET: ["frontdesk", "harbour"]},
                                                         extra_net_keys="    name: plain_bridge\n"))
        cfg = s.config()
        self.assertEqual(cfg["networks"][NET].get("name"), "plain_bridge")
        self.assertDeployRefused(s, cfg)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class NobodyDeclared(Base):
    def test_a_link_network_defined_by_an_app_without_a_marker_is_refused(self):
        s = self.server()
        s.app("frontdesk", join={"frontdesk": ["link_frontdesk_marina"]},
              extra_networks="  link_frontdesk_marina:\n    internal: true\n")
        s.app("marina", join={"marina": ["link_frontdesk_marina"]})
        s.render()  # Whether or not the renderer notices, the deploy check must.
        cfg = s.config()
        self.assertEqual(on_network(cfg, "link_frontdesk_marina"), {"frontdesk", "marina"})
        self.assertDeployRefused(s, cfg)
        self.assertAuditFails(s, cfg, "frontdesk")
        self.assertAuditFails(s, cfg, "marina")

    def test_a_network_named_like_a_link_is_refused(self):
        s = self.server()
        s.app("frontdesk", join={"frontdesk": ["sneak"]},
              extra_networks=f"  sneak:\n    internal: true\n    name: {PROJECT}_link_frontdesk_marina\n")
        s.app("marina", join={"marina": ["sneak"]})
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        cfg = s.config()
        self.assertDeployRefused(s, cfg)

    def test_a_hand_edited_overlay_that_adds_a_pair_is_refused(self):
        s = self.pair()
        s.write(".generated/caddy/app-links.yml", overlay({NET: ["frontdesk", "harbour"],
                                                          "link_frontdesk_marina": ["frontdesk", "marina"]}))
        cfg = s.config()
        self.assertEqual(on_network(cfg, "link_frontdesk_marina"), {"frontdesk", "marina"})
        self.assertDeployRefused(s, cfg)
        self.assertAuditFails(s, cfg, "marina")
        self.assertNotEqual(s.sync()[0], 0)

    def test_a_hand_edited_tsv_that_adds_a_pair_is_refused(self):
        s = self.pair()
        s.write(".generated/caddy/app-links.tsv",
                s.gen("app-links.tsv") + "link_frontdesk_marina\tmarina\tfrontdesk\t2525\tmail\n")
        cfg = s.config()
        self.assertDeployRefused(s, cfg)

    def test_a_stale_tsv_with_no_markers_is_refused(self):
        s = self.server()
        s.app("frontdesk")
        s.app("harbour")
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        s.write(".generated/caddy/app-links.tsv", "# stale\n" + "\n".join(ROWS) + "\n")
        self.assertDeployRefused(s, s.config())

    def test_a_missing_tsv_with_markers_is_refused(self):
        s = self.pair()
        os.remove(os.path.join(s.out, "app-links.tsv"))
        self.assertDeployRefused(s, s.config())


class RenderRefusals(Base):
    def test_a_link_to_an_app_that_cannot_take_part_is_refused(self):
        cases = {
            "a missing app": "# scaffold-link-from: nowhere 8081 lifecycle -- x\n",
            "an app that is not included": "# scaffold-link-from: marina 8081 lifecycle -- x\n",
            "itself": "# scaffold-link-from: harbour 8081 lifecycle -- x\n",
            "caddy": "# scaffold-link-from: caddy 80 web -- x\n",
            "the gateway": "# scaffold-link-from: auth 8081 lifecycle -- x\n",
            "a second gateway": "# scaffold-link-from: auth-x 8081 lifecycle -- x\n",
        }
        for name, marker in cases.items():
            with self.subTest(name):
                s = self.gateways()
                self.assertRenderRefused(s, lambda s: s.app("harbour", compose_marker=marker))

    def test_a_link_declared_by_a_gateway_is_refused(self):
        for gw in ("auth", "auth-x"):
            with self.subTest(gw):
                s = self.gateways()
                path = f"apps/{gw}/docker-compose.yml"

                def change(s, path=path):
                    s.write(path, "# scaffold-link-from: harbour 8081 lifecycle -- x\n" + s.read(path))
                self.assertRenderRefused(s, change)

    def gateways(self):
        s = self.server()
        s.app("frontdesk")
        s.app("harbour")
        s.app("marina", include=False)
        shutil.copytree(os.path.join(SHAPES, "server1", "apps", "auth"), os.path.join(s.dir, "apps", "auth"))
        s.included.append("auth")
        s.app("auth-x")
        s.write("apps/auth-x/auth-x.caddy", "# scaffold-gateway-domains: x.example.net\n" + s.read("apps/auth-x/auth-x.caddy"))
        s.root()
        return s

    def test_malformed_markers_are_refused(self):
        bad = {
            "port 0": "frontdesk 0 lifecycle -- x",
            "port 65536": "frontdesk 65536 lifecycle -- x",
            "port 70000": "frontdesk 70000 lifecycle -- x",
            "a port that is not a number": "frontdesk http lifecycle -- x",
            "a hexadecimal port": "frontdesk 0x1f91 lifecycle -- x",
            "a fractional port": "frontdesk 8081.0 lifecycle -- x",
            "a negative port": "frontdesk -8081 lifecycle -- x",
            "no port": "frontdesk lifecycle -- x",
            "no caller": "8081 lifecycle -- x",
            "a purpose in capitals": "frontdesk 8081 Lifecycle -- x",
            "a purpose starting with a digit": "frontdesk 8081 1life -- x",
            "a purpose with an underscore": "frontdesk 8081 life_cycle -- x",
            "a purpose of 33 characters": "frontdesk 8081 " + "a" * 33 + " -- x",
            "no purpose": "frontdesk 8081 -- x",
            "no why": "frontdesk 8081 lifecycle",
            "an empty why": "frontdesk 8081 lifecycle --",
            "a blank why": "frontdesk 8081 lifecycle --   ",
            "an extra word": "frontdesk 8081 lifecycle extra -- x",
        }
        for name, text in bad.items():
            for where in ("compose", "caddy"):
                with self.subTest(f"{name} in the {where} file"):
                    s = self.server()
                    s.app("frontdesk")
                    s.app("harbour")
                    marker = f"# scaffold-link-from: {text}\n"
                    kw = {"compose_marker": marker} if where == "compose" else {"caddy_marker": marker}
                    self.assertRenderRefused(s, lambda s: s.app("harbour", **kw))
                    rc, _, _ = s.render_links(os.path.join(s.dir, "direct"), "frontdesk", "harbour")
                    self.assertEqual(rc, 1, "the renderer called directly must refuse it too")

    def test_a_duplicate_declaration_is_refused(self):
        s = self.server()
        s.app("frontdesk")
        s.app("harbour")
        self.assertRenderRefused(s, lambda s: s.app(
            "harbour", compose_marker=LIFECYCLE,
            caddy_marker="# scaffold-link-from: frontdesk 8081 lifecycle -- declared twice\n"))


class NetworkNames(unittest.TestCase):
    def test_per_app_networks_are_distinct_from_links(self):
        import runpy
        links = runpy.run_path(LINKS)
        is_link = links["is_link_name"]
        # The host audit ships separately and must agree with the renderer.
        audit = runpy.run_path(AUDIT)
        suffixes = links["stacklib"].lib.NETWORK_SUFFIXES
        self.assertCountEqual(suffixes, ["_" + s for s in audit["LINK_APP_SUFFIXES"]])
        self.assertTrue(is_link("link_a_b"))
        self.assertTrue(is_link("deploy_link_a_b", "deploy"))
        for suffix in suffixes:
            with self.subTest(suffix=suffix):
                self.assertFalse(is_link("link_a_b" + suffix))
                self.assertFalse(is_link("deploy_link_a_b" + suffix, "deploy"))


class Collisions(Base):
    # A link key can equal a network the scaffold renders for an app
    # (link_a_b_proxy, say) only when an app folder starts with link_, and
    # such a folder is refused at render (LinkFolders below).

    def test_two_pairs_that_render_one_key_are_refused(self):
        s = self.server()
        for a in ("a_b", "c", "a", "b_c"):
            s.app(a)

        def change(s):
            s.app("c", compose_marker="# scaffold-link-from: a_b 8081 lifecycle -- x\n")
            s.app("b_c", compose_marker="# scaffold-link-from: a 8081 lifecycle -- x\n")
        self.assertRenderRefused(s, change)

    def test_an_app_network_keyed_like_the_link_is_refused(self):
        s = self.server()
        s.app("frontdesk", compose_marker=MAIL)
        s.app("harbour")
        self.assertRenderRefused(s, lambda s: s.app(
            "harbour", compose_marker=LIFECYCLE, extra_networks=f"  {NET}:\n    internal: true\n"))

    def test_an_app_network_named_like_the_link_is_refused_at_deploy(self):
        if not HAVE_COMPOSE:
            self.skipTest("needs docker compose")
        s = self.pair()
        s.app("marina", join={"marina": ["sneak"]},
              extra_networks=f"  sneak:\n    internal: true\n    name: {PROJECT}_{NET}\n")
        cfg = s.config()
        self.assertDeployRefused(s, cfg)


class LinkFolders(Base):
    """An app folder named link_*: its own networks would be shaped like link
    networks and refused at every deploy, so the renderer refuses it."""

    def test_an_enabled_link_folder_is_refused_at_render(self):
        for name in ("link_x", "link_frontdesk_harbour", "link_"):
            with self.subTest(name):
                s = self.server()
                s.app("frontdesk")
                s.app("harbour")
                self.assertRenderRefused(s, lambda s, n=name: s.app(n), needle=name)
                rc, _, _ = s.render_links(os.path.join(s.dir, "direct"), "frontdesk", "harbour", name)
                self.assertEqual(rc, 1, "the renderer called directly refuses it too")

    def test_a_link_folder_is_refused_even_alongside_declared_links(self):
        s = self.pair()
        self.assertRenderRefused(s, lambda s: s.app("link_x"), needle="link_x")

    def test_a_disabled_link_folder_is_ignored(self):
        s = self.server()
        s.app("frontdesk")
        s.app("harbour")
        s.app("link_x", include=False)
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        s2 = self.pair()
        s2.app("link_x", compose_marker="# scaffold-link-from: frontdesk 8081 lifecycle -- not enabled\n",
               include=False)
        rc, _, err = s2.render()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rows(s2.gen("app-links.tsv")), ROWS)

    def test_folders_that_only_look_alike_are_accepted(self):
        for name in ("linkx", "links", "my_link_x", "link-x"):
            with self.subTest(name):
                s = self.server()
                s.app("frontdesk")
                s.app(name)
                rc, _, err = s.render()
                self.assertEqual(rc, 0, err)

    @unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
    def test_an_enabled_link_folder_is_refused_at_deploy(self):
        """A stack whose bundle predates the folder (render refused, bundle
        kept) is refused by the deploy check too."""
        s = self.server()
        s.app("frontdesk")
        rc, _, err = s.render()
        self.assertEqual(rc, 0, err)
        s.app("link_x")
        self.assertEqual(s.render()[0], 1)
        cfg = s.config()
        self.assertDeployRefused(s, cfg)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class DriftCheck(Base):
    def test_a_fresh_render_passes(self):
        s = self.pair()
        rc, out = s.sync()
        self.assertEqual(rc, 0, out)

    def test_marker_changes_without_a_render_fail(self):
        changes = {
            "a marker added": lambda s: s.app(
                "harbour", compose_marker=LIFECYCLE + "# scaffold-link-from: frontdesk 8082 admin -- x\n"),
            "a marker removed": lambda s: s.app("frontdesk"),
            "a port changed": lambda s: s.app("harbour", compose_marker=LIFECYCLE.replace("8081", "8082")),
            "a purpose changed": lambda s: s.app("harbour", compose_marker=LIFECYCLE.replace("lifecycle", "life")),
            "every marker removed": lambda s: (s.app("frontdesk"), s.app("harbour")),
            "a new pair": lambda s: s.app("marina", compose_marker="# scaffold-link-from: frontdesk 8081 x -- y\n"),
        }
        for name, change in changes.items():
            with self.subTest(name):
                s = self.pair()
                change(s)
                rc, out = s.sync()
                self.assertNotEqual(rc, 0, f"{name}: the drift check passed\n{out}")

    def test_hand_edits_fail(self):
        for name, f, edit in (
            ("tsv row changed", "app-links.tsv", lambda t: t.replace("8081", "8082")),
            ("tsv row added", "app-links.tsv", lambda t: t + "link_frontdesk_marina\tmarina\tfrontdesk\t1\tx\n"),
            ("yml changed", "app-links.yml", lambda t: t + "# edited\n"),
        ):
            with self.subTest(name):
                s = self.pair()
                s.write(f".generated/caddy/{f}", edit(s.gen(f)))
                self.assertNotEqual(s.sync()[0], 0, name)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class ProductionShape(Base):
    """server1 has apps that extend the caddy service (app09, app10) and an
    app with a database (app10-db) and an init container (app09-init)."""

    def test_a_link_on_a_real_shape(self):
        d = tempfile.mkdtemp(prefix="links-shape-")
        self.addCleanup(shutil.rmtree, d, True)
        shutil.copytree(os.path.join(SHAPES, "server1"), d, dirs_exist_ok=True)
        os.symlink(SCAFFOLD, os.path.join(d, "scaffold"))
        names = set()
        for f in ["docker-compose.yml"] + [os.path.join("apps", a, "docker-compose.yml")
                                           for a in os.listdir(os.path.join(d, "apps"))]:
            p = os.path.join(d, f)
            if os.path.exists(p):
                names |= set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", slurp(p)))
        with open(os.path.join(d, ".env"), "w") as fh:
            fh.write("".join(f"{n}=cidummy0\n" for n in sorted(names)) + "DOMAIN=example.org\n")
        for a in os.listdir(os.path.join(d, "apps")):
            ex = os.path.join(d, "apps", a, ".env.example")
            if os.path.exists(ex):
                shutil.copy(ex, ex[:-len(".example")])
        p10 = os.path.join(d, "apps", "app10", "docker-compose.yml")
        body = slurp(p10)
        with open(p10, "w") as fh:
            fh.write("# scaffold-link-from: app09 8081 lifecycle -- the test link\n" + body)
        p09 = os.path.join(d, "apps", "app09", "app09.caddy")
        body = slurp(p09)
        with open(p09, "w") as fh:
            fh.write("# scaffold-link-from: app10 2525 mail -- the test link\n" + body)
        r = run(["bash", os.path.join(d, "scaffold", "docker", "render-caddy-routes.sh")], cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        c = run(["docker", "compose", "config", "--format", "json"], cwd=d)
        self.assertEqual(c.returncode, 0, c.stderr)
        cfg = json.loads(c.stdout)
        self.assertEqual(on_network(cfg, "link_app09_app10"), {"app09", "app10"})
        self.assertIs(cfg["networks"]["link_app09_app10"].get("internal"), True)
        self.assertNotIn("link_app09_app10", (cfg["services"]["caddy"].get("networks") or {}))
        v = run([sys.executable, "-I", EGRESS, "--verify", d, "29.0"], input=c.stdout)
        self.assertEqual(v.returncode, 0, v.stderr)
        v = run([sys.executable, "-I", LINKS, "--verify", d], input=c.stdout)
        self.assertEqual(v.returncode, 0, v.stderr)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class EgressInterplay(Base):
    def test_a_linked_pair_passes_with_egress_enforced(self):
        s = self.pair(enforced=True)
        self.assertIsNotNone(s.gen("egress.yml"))
        cfg = s.config()
        self.assertEqual(on_network(cfg, NET), {"frontdesk", "harbour"})
        self.assertIs(cfg["networks"][NET].get("internal"), True)
        rc, err = s.verify_egress(cfg)
        self.assertEqual(rc, 0, err)
        rc, err = s.verify_links(cfg)
        self.assertEqual(rc, 0, err)


if __name__ == "__main__":
    unittest.main()
