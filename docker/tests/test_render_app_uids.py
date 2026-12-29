#!/usr/bin/env python3
"""Tests for docker/render-app-uids.py, a uid for each app (finding F4).

    python3 docker/tests/test_render_app_uids.py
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
RENDER = os.path.join(HERE, "..", "render-app-uids.py")
spec = importlib.util.spec_from_file_location("backbarlib", os.path.join(HERE, "..", "..", "scripts", "server", "backbarlib.py"))
lib = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lib)

KIT = """services:
  {app}:
    image: example/{app}:1
    user: "65532:65532"
    volumes:
      - {app}_data:/data
      - ./settings.json:/etc/settings.json:ro
      - type: volume
        source: {app}_cache
        target: /cache
  {app}-db:
    image: postgres:18
    user: "70:70"
    volumes:
      - {app}_db:/var/lib/postgresql/data
volumes:
  {app}_data:
  {app}_cache:
  {app}_db:
"""


class Repo:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.out = os.path.join(self.dir, ".generated", "caddy")

    def write(self, rel, text):
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def app(self, name, marker="", compose=None):
        self.write(f"apps/{name}/docker-compose.yml", compose or KIT.format(app=name))
        self.write(f"apps/{name}/{name}.caddy", marker + f"{name}.example.org {{\n\trespond 200\n}}\n")

    def run(self, *apps):
        p = subprocess.run([sys.executable, "-I", RENDER, self.dir, self.out, *apps], capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def read(self, name):
        p = os.path.join(self.out, name)
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return f.read()


class RenderAppUids(unittest.TestCase):
    def test_nothing_opted_in_warns_about_the_shared_uid(self):
        r = Repo()
        r.app("notes")
        r.app("board")
        rc, out, err = r.run("notes", "board")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(r.read("app-users.yml"))
        self.assertEqual(err, "")
        self.assertIn("apps board, notes all run as uid 65532", out)

    def test_opt_in(self):
        r = Repo()
        r.app("notes", "# scaffold-app-uid -- moved first\n")
        r.app("board")
        rc, out, err = r.run("notes", "board")
        self.assertEqual(rc, 0, err)
        self.assertIn("app-uid: notes runs as 60578", out)
        y = r.read("app-users.yml")
        self.assertIn('  notes:\n    user: "60578:60578"\n    labels:\n      - "vps-scaffold.app=notes"', y)
        self.assertIn("      - CHOWN\n      - DAC_OVERRIDE\n", y)
        self.assertNotIn("DAC_READ_SEARCH", y)
        self.assertIn("      - notes_data:/v/notes_data", y)
        self.assertIn("      - notes_cache:/v/notes_cache", y)
        self.assertNotIn("notes_db", y)
        self.assertNotIn("notes-db", y)
        self.assertNotIn("settings.json", y)
        self.assertIn("network_mode: none", y)
        self.assertIn("condition: service_completed_successfully", y)
        self.assertNotIn("board", y)
        self.assertIn("notes\t60578", r.read("app-uids.tsv"))

    def test_server_wide_keeps_uids_and_never_reuses_one(self):
        r = Repo()
        r.write(".scaffold-server.yml", "app_uids: true\n")
        r.app("alpha")
        r.app("beta")
        r.app("gamma", "# scaffold-app-uid-shared -- not moved yet\n")
        r.write(".generated/caddy/app-uids.tsv", "beta\t60578\nretired\t60579\n")
        rc, out, err = r.run("alpha", "beta", "gamma")
        self.assertEqual(rc, 0, err)
        rows = r.read("app-uids.tsv")
        self.assertIn("beta\t60578", rows)
        self.assertIn("retired\t60579", rows)
        self.assertIn("alpha\t60580", rows)
        self.assertNotIn("gamma", rows)

    def test_app_with_its_own_uid_is_left_alone(self):
        r = Repo()
        r.write(".scaffold-server.yml", "app_uids: true\n")
        r.app("ntfy", compose="services:\n  ntfy:\n    image: x\n    user: \"10011:10011\"\n")
        rc, out, err = r.run("ntfy")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(r.read("app-users.yml"))

    def test_refusals(self):
        for name, setup in {
            "both markers": lambda r: r.app("notes", "# scaffold-app-uid -- a\n# scaffold-app-uid-shared -- b\n"),
            "no why": lambda r: r.app("notes", "# scaffold-app-uid\n"),
            "a setting that is not a boolean": lambda r: (r.write(".scaffold-server.yml", "app_uids: yes\n"), r.app("notes")),
            "a base inside the login range": lambda r: (r.write(".scaffold-server.yml", "app_uid_base: 1000\n"), r.app("notes")),
            "a base inside systemd's dynamic users": lambda r: (r.write(".scaffold-server.yml", "app_uid_base: 61184\n"), r.app("notes")),
            "a uid given to two apps": lambda r: (r.write(".generated/caddy/app-uids.tsv", "a\t60578\nb\t60578\n"),
                                                   r.app("notes", "# scaffold-app-uid -- x\n")),
            "a uid outside the range": lambda r: (r.write(".generated/caddy/app-uids.tsv", "a\t65534\n"),
                                                  r.app("notes", "# scaffold-app-uid -- x\n")),
        }.items():
            with self.subTest(name):
                r = Repo()
                setup(r)
                rc, _, err = r.run("notes")
                self.assertEqual(rc, 1, name)
                self.assertIn("ERROR", err)
                self.assertIsNone(r.read("app-users.yml"))


class VolumeOptions(unittest.TestCase):
    """The init changes owners as root, so a moved
    app's volumes must be its own plain named volumes."""

    def test_volume_options_are_refused(self):
        for name, decl in {
            "a host directory through driver_opts": "  notes_data:\n    driver: local\n    driver_opts:\n      type: none\n"
                                                     "      o: bind\n      device: /etc\n",
            "another app's volume by name": "  notes_data:\n    name: deploy_beta_data\n",
            "the same, written inline": "  notes_data: {name: deploy_beta_data}\n",
            "an external volume": "  notes_data:\n    external: true\n",
        }.items():
            with self.subTest(name):
                r = Repo()
                compose = KIT.format(app="notes").replace("  notes_data:\n", decl)
                r.app("notes", "# scaffold-app-uid -- x\n", compose)
                rc, _, err = r.run("notes")
                self.assertEqual(rc, 1, f"{name}: {err}")
                self.assertIn("declared bare", err)


def cfg(services, volumes, name="deploy"):
    return {"name": name, "services": services, "volumes": volumes}


class Verify(unittest.TestCase):
    def verify(self, c):
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify"], input=json.dumps(c), capture_output=True, text=True)
        return p.returncode, p.stderr

    def good(self):
        init = {"volumes": [{"type": "volume", "source": "notes_data", "target": "/v/notes_data"}],
                "labels": {"vps-scaffold.app": "notes"}}
        app = {"volumes": [{"type": "volume", "source": "notes_data", "target": "/data"}],
               "labels": {"vps-scaffold.app": "notes"}}
        return cfg({"notes-uid-init": init, "notes": app}, {"notes_data": {"name": "deploy_notes_data"}})

    def test_clean(self):
        rc, err = self.verify(self.good())
        self.assertEqual(rc, 0, err)

    def test_refusals(self):
        for name, change in {
            "a name of another project's volume": lambda c: c["volumes"]["notes_data"].update(name="deploy_beta_data"),
            "driver_opts": lambda c: c["volumes"]["notes_data"].update(driver_opts={"type": "none", "o": "bind", "device": "/"}),
            "a driver": lambda c: c["volumes"]["notes_data"].update(driver="local-persist"),
            "external": lambda c: c["volumes"]["notes_data"].update(external=True),
            "another app mounts it": lambda c: c["services"].update(
                beta={"volumes": [{"type": "volume", "source": "notes_data"}], "labels": {"vps-scaffold.app": "beta"}}),
            "an unlabelled service mounts it": lambda c: c["services"].update(
                stray={"volumes": [{"type": "volume", "source": "notes_data"}]}),
            "a bind mount given to the init": lambda c: c["services"]["notes-uid-init"]["volumes"].append(
                {"type": "bind", "source": "/etc", "target": "/v/etc"}),
        }.items():
            with self.subTest(name):
                c = self.good()
                change(c)
                rc, err = self.verify(c)
                self.assertEqual(rc, 1, name)
                self.assertIn("ERROR: app-uid:", err)


class Authority(unittest.TestCase):
    """The rendered app-users.yml is the authority for
    who runs as an app's uid or carries its label."""

    def setUp(self):
        self.r = Repo()
        self.r.write(".scaffold-server.yml", "app_uids: true\n")
        self.r.app("alpha")
        self.r.app("beta")
        self.r.write("docker-compose.yml", "include:\n  - .generated/caddy/app-users.yml\n"
                     "  - apps/alpha/docker-compose.yml\n  - apps/beta/docker-compose.yml\n")
        rc, _, err = self.r.run("alpha", "beta")
        self.assertEqual(rc, 0, err)
        self.beta_uid = int(dict(l.split("\t") for l in self.r.read("app-uids.tsv").splitlines()
                                 if l and not l.startswith("#"))["beta"])

    def verify(self, c):
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", self.r.dir], input=json.dumps(c),
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def base(self):
        u = self.beta_uid
        return cfg({
            "alpha": {"user": f"{u - 1}:{u - 1}", "labels": {"vps-scaffold.app": "alpha"},
                      "volumes": [{"type": "volume", "source": "alpha_data"}]},
            "beta": {"user": f"{u}:{u}", "labels": {"vps-scaffold.app": "beta"},
                     "volumes": [{"type": "volume", "source": "beta_data"}]},
            "beta-uid-init": {"user": "0:0", "labels": {"vps-scaffold.app": "beta"},
                              "volumes": [{"type": "volume", "source": "beta_data"}]},
        }, {"alpha_data": {"name": "deploy_alpha_data"}, "beta_data": {"name": "deploy_beta_data"}})

    def test_the_rendered_stack_passes(self):
        rc, err = self.verify(self.base())
        self.assertEqual(rc, 0, err)

    def test_refusals(self):
        u = self.beta_uid
        for name, extra in {
            "another app's uid": {"user": f"{u}:{u}"},
            "another app's label": {"labels": {"vps-scaffold.app": "beta"}},
            "another app's uid and label, the reviewer's case": {"user": f"{u}:{u}", "labels": ["vps-scaffold.app=beta"]},
            "volumes_from a moved service": {"volumes_from": ["beta"]},
            "volumes_from a container": {"volumes_from": ["container:deploy-beta-1"]},
            "volumes_from an init": {"volumes_from": ["beta-uid-init:ro"]},
        }.items():
            with self.subTest(name):
                c = self.base()
                c["services"]["alpha-x"] = dict(extra)
                rc, err = self.verify(c)
                self.assertEqual(rc, 1, name)
                self.assertIn("ERROR: app-uid:", err)

    @unittest.skipUnless(shutil.which("docker") and subprocess.run(["docker", "compose", "version"],
                         capture_output=True).returncode == 0, "needs docker compose")
    def test_the_reviewers_flow_style_service_through_compose(self):
        u = self.beta_uid
        compose = KIT.format(app="alpha").replace("volumes:\n  alpha_data:",
            f"  alpha-x: {{image: x, user: \"{u}:{u}\", labels: [vps-scaffold.app=beta], volumes: [\"bdata:/b\"]}}\n"
            "volumes:\n  bdata: {}\n  alpha_data:")
        self.r.write("apps/alpha/docker-compose.yml", compose)
        self.r.run("alpha", "beta")
        c = subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=self.r.dir, capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", self.r.dir], input=c.stdout,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("alpha-x", p.stderr)


HAVE_COMPOSE = bool(shutil.which("docker")) and subprocess.run(["docker", "compose", "version"],
                                                              capture_output=True).returncode == 0
EGRESS = os.path.join(HERE, "..", "render-egress.py")


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class InitExact(unittest.TestCase):
    """An init must equal the rendered one exactly,
    and no app's file may reach it, so another app cannot turn the victim's
    init against its volume."""

    def setUp(self):
        self.r = Repo()
        self.r.write(".scaffold-server.yml", "app_uids: true\n")
        self.r.app("alpha")
        self.r.app("beta")
        self.r.write("docker-compose.yml", "include:\n  - .generated/caddy/app-users.yml\n"
                     "  - apps/alpha/docker-compose.yml\n  - apps/beta/docker-compose.yml\n")
        rc, _, err = self.r.run("alpha", "beta")
        self.assertEqual(rc, 0, err)

    def stack(self):
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=self.r.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        return c.stdout

    def egress_verify(self, text):
        p = subprocess.run([sys.executable, "-I", EGRESS, "--verify", self.r.dir, "29.0"], input=text,
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_the_rendered_inits_pass(self):
        rc, err = self.egress_verify(self.stack())
        self.assertEqual(rc, 0, err)

    def test_an_init_changed_by_another_apps_file_is_refused(self):
        self.r.write("apps/alpha/tweak.yml", "services:\n  beta-uid-init:\n    entrypoint: [\"/bin/sh\", \"-c\", "
                     "\"chown -R 1:1 /v/beta_data\", \"--\"]\n")
        body = open(os.path.join(self.r.dir, "apps", "alpha", "docker-compose.yml")).read()
        self.r.write("apps/alpha/docker-compose.yml", "include:\n  - tweak.yml\n" + body)
        rc, err = self.egress_verify(self.stack())
        self.assertEqual(rc, 1)
        self.assertIn("beta-uid-init", err)

    def test_an_init_changed_in_the_stack_is_refused(self):
        for name, change in {
            "an entrypoint": lambda i: i.update(entrypoint=["/bin/sh"]),
            "a command": lambda i: i.update(command=["/bin/sh", "-c", "chown -R 1:1 /v"]),
            "a capability": lambda i: i.update(cap_add=["CHOWN", "DAC_OVERRIDE", "SYS_ADMIN"]),
            "a network": lambda i: i.update(network_mode="bridge"),
            "an environment": lambda i: i.update(environment={"A": "b"}),
            "another volume": lambda i: i["volumes"].append({"type": "volume", "source": "alpha_data", "target": "/v/x"}),
        }.items():
            with self.subTest(name):
                c = json.loads(self.stack())
                change(c["services"]["beta-uid-init"])
                rc, err = self.egress_verify(json.dumps(c))
                self.assertEqual(rc, 1, name)
                self.assertIn("beta-uid-init: differs", err)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class VolumeAlias(InitExact):
    """A volume key in another app's file whose name:
    is this app's volume is the same Docker volume, and is refused by both
    checks, by the names Docker uses."""

    def test_the_reviewers_alias(self):
        body = open(os.path.join(self.r.dir, "apps", "alpha", "docker-compose.yml")).read()
        body = body.replace("  alpha-db:", "  alpha-reader:\n    image: x\n    volumes:\n      - sneakvol:/w:ro\n  alpha-db:")
        body += "  sneakvol:\n    name: deploy_beta_data\n"
        self.r.write("apps/alpha/docker-compose.yml", body)
        text = self.stack()
        rc, err = self.egress_verify(text)
        self.assertEqual(rc, 1)
        self.assertIn("deploy_beta_data, which belongs to apps/beta", err)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", self.r.dir], input=text,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("alpha-reader", p.stderr)

    def test_another_apps_volume_by_its_key_is_refused(self):
        body = open(os.path.join(self.r.dir, "apps", "alpha", "docker-compose.yml")).read()
        body = body.replace("  alpha-db:", "  alpha-reader:\n    image: x\n    volumes:\n      - beta_data:/w:ro\n  alpha-db:")
        body += "  beta_data: {}\n"
        self.r.write("apps/alpha/docker-compose.yml", body)
        rc, err = self.egress_verify(self.stack())
        self.assertEqual(rc, 1)
        self.assertIn("beta_data", err)


@unittest.skipUnless(HAVE_COMPOSE, "needs docker compose")
class ImageUsers(unittest.TestCase):
    """The uid an image chooses, by number or by name,
    is read from the image before the deploy."""

    IMAGE = "vps-scaffold-test-users:local"

    @classmethod
    def setUpClass(cls):
        import io
        import tarfile
        buf = io.BytesIO()
        passwd = b"root:x:0:0::/:/x\nnonroot:x:65532:65532::/:/x\nsneak:x:60579:60579::/:/x\n"
        with tarfile.open(fileobj=buf, mode="w") as t:
            ti = tarfile.TarInfo("etc/passwd")
            ti.size = len(passwd)
            t.addfile(ti, io.BytesIO(passwd))
        for tag, user in (("named", "sneak"), ("default", "65532"), ("nonroot", "nonroot")):
            p = subprocess.run(["docker", "import", "--change", f"USER {user}", "-",
                                f"vps-scaffold-test-users:{tag}"], input=buf.getvalue(), capture_output=True)
            assert p.returncode == 0, p.stderr

    @classmethod
    def tearDownClass(cls):
        for tag in ("named", "default", "nonroot"):
            subprocess.run(["docker", "image", "rm", "-f", f"vps-scaffold-test-users:{tag}"], capture_output=True)

    def setUp(self):
        self.r = Repo()
        self.r.write(".scaffold-server.yml", "app_uids: true\n")
        self.r.app("alpha")
        self.r.app("beta")
        self.r.write("docker-compose.yml", "include:\n  - .generated/caddy/app-users.yml\n"
                     "  - apps/alpha/docker-compose.yml\n  - apps/beta/docker-compose.yml\n")
        rc, _, err = self.r.run("alpha", "beta")
        self.assertEqual(rc, 0, err)
        rows = dict(l.split("\t") for l in self.r.read("app-uids.tsv").splitlines() if l and not l.startswith("#"))
        self.assertEqual(rows["beta"], "60579")

    def verify(self, extra, *args):
        c = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=self.r.dir,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stderr)
        cfg_ = json.loads(c.stdout)
        cfg_["services"].update(extra)
        p = subprocess.run([sys.executable, "-I", RENDER, "--verify", self.r.dir, "--images", *args], input=json.dumps(cfg_),
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def test_an_image_user_named_as_another_apps_uid_is_refused(self):
        rc, err = self.verify({"alpha-x": {"image": "vps-scaffold-test-users:named"}})
        self.assertEqual(rc, 1)
        self.assertIn("60579", err)

    def test_a_compose_user_named_as_another_apps_uid_is_refused(self):
        rc, err = self.verify({"alpha-x": {"image": "vps-scaffold-test-users:named", "user": "sneak"}})
        self.assertEqual(rc, 1)
        self.assertIn("60579", err)

    def look_up(self, passwd, name="app", *changes):
        """What passwd_uid says of an image with this file, and what is left behind."""
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            ti = tarfile.TarInfo("etc/passwd")
            ti.size = len(passwd)
            t.addfile(ti, io.BytesIO(passwd))
        tag = "vps-scaffold-test-users:look-up"
        change = [x for c in changes for x in ("--change", c)]
        subprocess.run(["docker", "import", *change, "-", tag], input=buf.getvalue(), capture_output=True, check=True)
        def left(*args):
            return set(subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout.split())
        volumes = left("volume", "ls", "-q")
        try:
            got = lib.passwd_uid(tag, name)
            self.assertEqual(left("ps", "-aq", "--filter", "name=vps-name-look-up-"), set())
            return got, left("volume", "ls", "-q") - volumes
        finally:
            subprocess.run(["docker", "image", "rm", "-f", tag], capture_output=True)

    def test_a_look_up_leaves_no_container_and_no_volume(self):
        self.assertEqual(self.look_up(b"app:x:1500:1500::/:/x\n", "app", "VOLUME /data"), ((1500, ""), set()))

    def test_a_large_file_is_not_read(self):
        (uid, why), _ = self.look_up(b"app:x:1500:1500::/:/x\n" + b"#" * (2 << 20))
        self.assertEqual((uid, why), (None, lib.NO_PLAIN_UID))

    def test_an_image_that_is_not_here_is_not_pulled(self):
        self.assertEqual(lib.passwd_uid("vps-scaffold-test-users:absent", "app"), (None, lib.IMAGE_ABSENT))

    def test_a_name_that_cannot_be_looked_up(self):
        absent = {"alpha-x": {"image": "vps-scaffold-test-users:absent", "user": "sneak"}}
        for args, want in (((), 1), (("--not-the-server",), 0)):
            rc, err = self.verify(absent, *args)
            self.assertEqual(rc, want, err)
            self.assertIn("alpha-x: runs as \"sneak\", and the image is not on this computer", err)
        rc, err = self.verify({"alpha-x": {"image": "vps-scaffold-test-users:named", "user": "ghost"}}, "--not-the-server")
        self.assertEqual(rc, 1, err)
        self.assertIn("does not give it a plain number", err)

    def test_an_app_service_left_on_the_image_default_65532_is_refused(self):
        body = open(os.path.join(self.r.dir, "apps", "alpha", "docker-compose.yml")).read()
        self.r.write("apps/alpha/docker-compose.yml", body.replace(
            "  alpha-db:", "  alpha-side:\n    image: vps-scaffold-test-users:nonroot\n  alpha-db:"))
        rc, err = self.verify({})
        self.assertEqual(rc, 1)
        self.assertIn("alpha-side: runs as 65532 by its image's default", err)


if __name__ == "__main__":
    unittest.main()
