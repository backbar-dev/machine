#!/usr/bin/env python3
"""The stack gate (docker/stacklib.py) allows exactly one mount from outside
apps/<app>/: Monitor's public evidence folder, read-only, into the service
monitor of the app monitor. The cases are those of
ansible/files/compose-audit/test_evidence_mount_bypasses.py, and a test fails
if the compose audit's definition and the gate's differ.

    python3 docker/tests/test_stack_gate_evidence.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
RENDER = os.path.join(HERE, "..", "render-egress.py")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


stacklib = load("stacklib", os.path.join(HERE, "..", "stacklib.py"))
audit = load("cch", os.path.join(ROOT, "ansible", "files", "compose-audit", "check-compose-hardening.py"))
PUB = "/var/lib/backbar-monitor/public"

# (name, source, read_only, service, app, allowed)
CASES = [
    ("public, read-only, monitor", PUB, True, "monitor", "monitor", True),
    ("read-write", PUB, False, "monitor", "monitor", False),
    ("read-only unset", PUB, None, "monitor", "monitor", False),
    ("another service", PUB, True, "app", "monitor", False),
    ("another app", PUB, True, "monitor", "other", False),
    ("a worker of monitor", PUB, True, "monitor-worker", "monitor", False),
    ("parent /var/lib", "/var/lib", True, "monitor", "monitor", False),
    ("parent /var", "/var", True, "monitor", "monitor", False),
    ("root", "/", True, "monitor", "monitor", False),
    ("the tree", "/var/lib/backbar-monitor", True, "monitor", "monitor", False),
    ("child of public", PUB + "/sub", True, "monitor", "monitor", False),
    ("private state", "/var/lib/backbar-monitor/state", True, "monitor", "monitor", False),
    ("/etc/backbar-monitor", "/etc/backbar-monitor", True, "monitor", "monitor", False),
    ("sibling path", "/var/lib/backbar-monitor/public2", True, "monitor", "monitor", False),
    ("sibling tree", "/var/lib/backbar-monitor-x/public", True, "monitor", "monitor", False),
    ("dot-dot", "/var/lib/backbar-monitor/public/../state", True, "monitor", "monitor", False),
    ("dot-dot to public", "/var/lib/backbar-monitor/x/../public", True, "monitor", "monitor", False),
    ("trailing slash", PUB + "/", True, "monitor", "monitor", False),
    ("double leading slash", "/" + PUB, True, "monitor", "monitor", False),
    ("repeated slash", "/var/lib//backbar-monitor/public", True, "monitor", "monitor", False),
    ("dot component", "/var/lib/./backbar-monitor/public", True, "monitor", "monitor", False),
    ("relative", "var/lib/backbar-monitor/public", True, "monitor", "monitor", False),
]


class Definition(unittest.TestCase):
    def test_cases(self):
        for name, src, ro, svc, app, want in CASES:
            with self.subTest(name):
                self.assertEqual(stacklib.evidence_mount_ok(src, ro, svc, app), want)

    def test_the_audit_agrees(self):
        self.assertEqual(stacklib.EVIDENCE_PUBLIC, audit.EVIDENCE_PUBLIC)
        self.assertEqual(stacklib.EVIDENCE_SERVICE, audit.EVIDENCE_SERVICE)
        # Only the stack gate sees the owning app. The live audit sees
        # the service, so it cannot supply the expected app name.
        self.assertEqual(stacklib.EVIDENCE_APP, "monitor")
        # The audit refuses the public folder read-write, or into another service.
        self.assertTrue(audit._evidence_bind_refused(PUB, False, "monitor"))
        self.assertTrue(audit._evidence_bind_refused(PUB, True, "app"))
        for name, src, ro, svc, app, want in CASES:
            if want:
                # What the gate allows, the audit allows.
                self.assertFalse(audit._evidence_bind_refused(src, ro is True, svc), name)
            if (app == "monitor" and svc == "monitor" and ro is True and not want and src.startswith("/")
                    and name != "sibling tree"):  # not under the collector's tree, so the audit has no say
                # Where only the path differs, the audit refuses unless it
                # reads the path as the public folder itself (it may normalise).
                if audit._clean_path(src).rstrip("/") != PUB:
                    self.assertTrue(audit._evidence_bind_refused(src, True, svc), name)


class NetworkNames(unittest.TestCase):
    def test_audit_and_gate_resolve_the_same_network(self):
        # The host runs the audit without the renderer. A second key
        # borrowing the resolved name must be refused by the audit.
        for project in ("deploy", "another_stack"):
            for key in ("cat_proxy", "cat_private", "cat_members", "cat_egress", "link_a_b"):
                for body in (None, {}, {"name": f"{project}_{key}"}, {"name": "outside"}):
                    with self.subTest(project=project, key=key, body=body):
                        nets = {key: body}
                        c = {"_compose": {"networks": {key: None}},
                             "_top": {"project": project, "networks": nets}}
                        self.assertEqual(audit.network_name_refusal(c), "")
                        name = stacklib.effective_network(nets, project, key)
                        nets["other"] = {"name": name}
                        self.assertIn("also resolves to", audit.network_name_refusal(c))
                        nets["other"]["name"] += "_other"
                        self.assertEqual(audit.network_name_refusal(c), "")


# (name, volume spec, allowed by the gate for apps/app/ at /srv/apps/app/)
DEVICE_SPECS = [
    ("none/bind outside", {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": "/etc"}}, "/etc", False),
    ("bind of /var/lib/backbar-monitor/public", {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": PUB}}, PUB, False),
    ("rbind outside", {"driver_opts": {"type": "none", "o": "rbind", "device": "/home"}}, "/home", False),
    ("no driver, none/bind", {"driver_opts": {"type": "none", "o": "bind", "device": "/data"}}, "/data", False),
    ("o: bind,ro outside", {"driver_opts": {"type": "none", "o": "bind,ro", "device": "/data"}}, "/data", False),
    ("dot-dot out of the app", {"driver_opts": {"type": "none", "o": "bind", "device": "/srv/apps/app/../other/x"}}, "/srv/apps/app/../other/x", False),
    ("sibling app", {"driver_opts": {"type": "none", "o": "bind", "device": "/srv/apps/other/x"}}, "/srv/apps/other/x", False),
    ("relative device", {"driver_opts": {"type": "none", "o": "bind", "device": "data"}}, "data", False),
    ("inside the app", {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": "/srv/apps/app/data"}}, "/srv/apps/app/data", True),
    ("plain named volume", {}, None, True),
    ("named volume with a driver", {"driver": "local"}, None, True),
    ("other driver", {"driver": "nfs-plugin", "driver_opts": {"device": "/x"}}, None, True),
    ("tmpfs volume", {"driver_opts": {"type": "tmpfs", "device": "tmpfs", "o": "size=1m"}}, None, True),
]


class DeviceBinds(unittest.TestCase):
    """A named volume whose driver_opts bind a host directory is a bind in
    disguise. The gate and the compose audit read it the same way."""

    def test_the_two_definitions_agree(self):
        for name, spec, device, _ in DEVICE_SPECS:
            with self.subTest(name):
                self.assertEqual(stacklib.device_bind(spec), device)
                self.assertEqual(audit.device_bind_source(spec), device)

    def test_the_audit_refuses_what_the_gate_refuses(self):
        for name, spec, device, allowed in DEVICE_SPECS:
            # The audit knows no server root, so it cannot tell one app's folder
            # from another's; the gate does.
            if device is None or name == "sibling app":
                continue
            with self.subTest(name):
                self.assertEqual(not audit.device_bind_refused(device), allowed)

    def test_the_audit_never_applies_the_evidence_exception(self):
        for ro in (True, False):
            cfg = {"services": {"monitor": {"volumes": [{"type": "volume", "source": "ev", "target": "/e", "read_only": ro}]}},
                   "volumes": {"ev": {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": PUB}}}}
            c = audit.inspected_from_compose(cfg, "deploy")["deploy-monitor-1"]
            self.assertEqual(audit.sensitive_mounts(c), [PUB])
        # The same folder as a direct read-only bind into monitor stays allowed.
        cfg = {"services": {"monitor": {"volumes": [{"type": "bind", "source": PUB, "target": "/e", "read_only": True}]}}}
        self.assertEqual(audit.sensitive_mounts(audit.inspected_from_compose(cfg, "deploy")["deploy-monitor-1"]), [])

    def test_the_audit_allows_a_plain_volume_and_an_in_app_device(self):
        for spec in ({}, {"driver_opts": {"type": "none", "o": "bind", "device": "/srv/apps/app/data"}}):
            cfg = {"services": {"app": {"volumes": ["v:/d"]}}, "volumes": {"v": spec}}
            self.assertEqual(audit.sensitive_mounts(audit.inspected_from_compose(cfg, "deploy")["deploy-app-1"]), [])


@unittest.skipUnless(shutil.which("docker") and subprocess.run(["docker", "compose", "version"],
                     capture_output=True).returncode == 0, "needs docker compose")
class Gate(unittest.TestCase):
    def verify(self, app, service, source, read_only, extra=""):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "apps", app))
        mode = ":ro" if read_only else ""
        with open(os.path.join(d, "apps", app, "docker-compose.yml"), "w") as f:
            f.write(f"services:\n  {service}:\n    image: x\n    volumes:\n      - {source}:/evidence{mode}\n{extra}")
        with open(os.path.join(d, "apps", app, f"{app}.caddy"), "w") as f:
            f.write(f"{app}.example.org {{\n\trespond 200\n}}\n")
        with open(os.path.join(d, "docker-compose.yml"), "w") as f:
            f.write(f"include:\n  - apps/{app}/docker-compose.yml\n")
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=d,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", d, "29.0"], input=c.stdout,
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_volumes_from_monitor(self):
        # A second service of the app may not take Monitor's evidence by
        # volumes_from, whatever mode it asks for.
        for mode in ("", ":ro", ":rw"):
            with self.subTest(mode):
                rc, err = self.verify("monitor", "monitor", PUB, True,
                                      extra=f"  worker:\n    image: x\n    volumes_from:\n      - monitor{mode}\n")
                self.assertEqual(rc, 1, err)
                self.assertIn("Monitor's evidence", err)

    def device_volume(self, spec_lines, root_inside=False):
        """The gate on app "app" with a volume declared with these driver_opts."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "apps", "app"))
        spec = spec_lines.replace("@APP@", os.path.join(os.path.realpath(d), "apps", "app"))
        with open(os.path.join(d, "apps", "app", "docker-compose.yml"), "w") as f:
            f.write(f"services:\n  app:\n    image: x\n    volumes:\n      - data:/data\nvolumes:\n  data:\n{spec}")
        with open(os.path.join(d, "apps", "app", "app.caddy"), "w") as f:
            f.write("app.example.org {\n\trespond 200\n}\n")
        with open(os.path.join(d, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - apps/app/docker-compose.yml\n")
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=d,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", d, "29.0"], input=c.stdout,
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_a_device_bind_outside_the_app_is_refused(self):
        for device in ("/etc", PUB, "/var/lib/docker/volumes"):
            with self.subTest(device):
                rc, err = self.device_volume(f"    driver: local\n    driver_opts:\n      type: none\n      o: bind\n      device: {device}\n")
                self.assertEqual(rc, 1, err)
                self.assertIn("driver_opts bind", err)

    def test_a_device_bind_inside_the_app_is_allowed(self):
        rc, err = self.device_volume("    driver: local\n    driver_opts:\n      type: none\n      o: bind\n      device: @APP@/data\n")
        self.assertEqual(rc, 0, err)

    def test_a_plain_named_volume_is_allowed(self):
        rc, err = self.device_volume("    driver: local\n")
        self.assertEqual(rc, 0, err)

    def test_the_gate(self):
        for name, src, ro, svc, app, want in CASES:
            if src.startswith("/") is False or app != "monitor" and app != "other":
                continue
            if svc == "monitor-worker":
                continue
            with self.subTest(name):
                rc, err = self.verify(app, svc, src, ro is True)
                if want:
                    self.assertEqual(rc, 0, err)
                else:
                    self.assertEqual(rc, 1, err)
                    self.assertIn("outside apps/", err)


if __name__ == "__main__":
    unittest.main()
