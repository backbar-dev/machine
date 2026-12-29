#!/usr/bin/env python3
"""One demonstration gateway beside the standard one (scripts/server/
demogateway.py, docs/07-auth.md): a server repo with both is rendered by the
real renderer and resolved by docker compose, then changed one thing at a time.

    python3 -I scripts/tests/test_demogateway.py

Needs docker compose, and the Caddy image that this repo pins.
"""
import argparse
import copy
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "scripts/tests/fixtures/demo-gateway"
AUTH = REPO / "scripts/containment/fixture/apps/auth"
CATALOGUE = REPO / "docker/tests/fixtures/server-shapes/server4/apps/auth/auth.caddy"
CHECK = "scaffold/scripts/server/check-app-declarations.py"
BUILD = "org.backbar.gateway.build"
SIDE = "vps-scaffold.side"
DECL = "org.vps-app-kit.declaration"  # retired-term-ok: the label that images carry


def personal(name):
    return json.dumps({"card_pages": [], "card_roles": [], "data_class": "personal", "hard_unconfirmed": [], "members": [],
                       "name": name, "network": [], "outbound": [], "public": [], "roles": [], "schema": 1, "smtp": "",
                       "webhooks": []})


def assemble(root, catalogue):
    """The server repo, with throwaway settings, before it is rendered."""
    shutil.copytree(FIXTURE, root)
    shutil.copytree(AUTH, root / "apps/auth")
    shutil.copytree(REPO / "docs/templates/auth-demo", root / "apps/auth-demo")
    shutil.copy(catalogue, root / "apps/auth/auth.caddy")
    (root / "apps/auth-demo/signing-keys.pub").write_text("k1 ed25519 " + "A" * 43 + "\n")
    files = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=REPO,
                           capture_output=True, text=True, check=True).stdout.split("\0")
    for f in filter(None, files):
        if f.startswith(("docker/", "scripts/server/", "spec/")) and (REPO / f).is_file():
            (root / "scaffold" / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / f, root / "scaffold" / f)
    (root / ".env").write_text("DOMAIN=demo.test\n")
    for app, extra in (("auth", "AUTH_PUBLIC_URL=https://auth.demo.test\nCOOKIE_DOMAIN=.demo.test\n"), ("auth-demo", "")):
        (root / "apps" / app / ".env").write_text(extra + "".join(
            f"{k}={os.urandom(32).hex()}\n" for k in ("SESSION_SECRET", "DATA_ENCRYPTION_KEY")))


def render(root):
    return subprocess.run(["bash", "scaffold/docker/render-caddy-routes.sh"], cwd=root, capture_output=True, text=True)


def resolve(root):
    r = subprocess.run(["docker", "compose", "-p", "deploy", "config", "--format", "json"], cwd=root,
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr)
    return json.loads(r.stdout)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        cls.addClassCleanup(shutil.rmtree, cls.tmp)
        cls.base = cls.tmp / "base"
        assemble(cls.base, CATALOGUE)
        r = render(cls.base)
        assert r.returncode == 0, r.stderr
        cls.resolved = json.dumps(resolve(cls.base))
        r = subprocess.run(["bash", str(REPO / "scripts/server/check-caddy-adapt.sh"), "--adapted", str(cls.tmp / "caddy.json")],
                           env={**os.environ, "SERVER_ROOT": str(cls.base)}, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr

    def setUp(self):
        self.root = self.tmp / self.id().rsplit(".", 1)[-1]
        shutil.copytree(self.base, self.root, symlinks=True)
        self.live, self.env = None, {}
        self.caddy = ["--caddy-config", str(self.tmp / "caddy.json")]  # [] asks Caddy again
        self.config = json.loads(self.resolved.replace(str(self.base), str(self.root)))
        self.services = self.config["services"]
        self.images()

    def images(self):
        """What each image says of itself."""
        self.labels = {v["image"]: None for v in self.services.values()}
        self.labels[self.services["auth"]["image"]] = {BUILD: "standard"}
        self.labels[self.services["auth-demo"]["image"]] = {BUILD: "demo"}
        self.labels[self.services["requests"]["image"]] = (FIXTURE / "apps/requests/declaration.json").read_text()

    def edit(self, rel, old, new):
        p = self.root / rel
        text = p.read_text()
        self.assertIn(old, text)
        p.write_text(text.replace(old, new))

    def inventory(self, line):
        self.edit("ansible/inventory.yml", "      provision_demo_gateway: auth-demo\n", line)

    def test_only_a_demonstrations_sites_have_its_page(self):
        text = (self.root / ".generated/caddy/apps.caddy").read_text()
        for site in text.split("\n}\n"):
            if "vars scaffold_gateway" in site:
                self.assertEqual("import demonstration_updating" in site, "scaffold_gateway auth-demo:8080" in site, site[:200])
        self.assertEqual(text.count("(demonstration_updating) {"), 1)
        self.inventory("")
        self.assertEqual(render(self.root).returncode, 0)
        self.assertNotIn("demonstration_updating", (self.root / ".generated/caddy/apps.caddy").read_text())

    def rendered(self):
        self.caddy = []
        r = render(self.root)
        self.assertEqual(r.returncode, 0, r.stderr)

    def release(self):
        """What is live is the release as it stands; self.root is the next."""
        self.live = self.root.with_name(self.root.name + "-live")
        shutil.rmtree(self.live, ignore_errors=True)
        shutil.copytree(self.root, self.live, symlinks=True)

    def run_check(self, *args, refused=False):
        """{app: why} of the apps that are held. A refusal of everything is a
        failure, unless refused says that it is what the test expects."""
        for name, data in (("labels.json", self.labels), ("config.json", self.config)):
            (self.root / name).write_text(json.dumps(data))
        holds = self.root / "holds.tsv"
        holds.unlink(missing_ok=True)
        r = subprocess.run([sys.executable, "-I", CHECK, "--root", ".", *(args or (
            "--labels", "labels.json", "--compose-config", "config.json", "--holds", "holds.tsv",
            *self.caddy, *(["--live", str(self.live)] if self.live else [])))],
            cwd=self.root, capture_output=True, text=True, env={**os.environ, "GITHUB_ACTIONS": "", **self.env})
        self.out = r.stdout + r.stderr
        self.code = r.returncode
        self.assertIn(self.code, (0, 1, 2), self.out)
        held = {l.split("\t")[0]: l.split("\t")[2] for l in holds.read_text().splitlines()} if holds.exists() else {}
        if refused:
            self.assertEqual(self.code, 2, self.out)
            self.assertIn("nothing of this release may deploy", self.out)
        else:
            self.assertEqual(self.code, 1 if held else 0, self.out)
        return held

    def held(self, apps, reason):
        held = self.run_check()
        self.assertEqual(set(held), set(apps), self.out)
        for app in apps:
            self.assertIn(reason, held[app])

    def refused(self, *reasons):
        """The deploy is refused whole, so the live release keeps its routes."""
        self.run_check(refused=True)
        for reason in reasons:
            self.assertIn(reason, self.out)

    # --- the declaration -------------------------------------------------------

    def test_both_gateways_pass_together(self):
        self.assertEqual(self.run_check(), {}, self.out)
        r = subprocess.run([sys.executable, "-I", CHECK, "--root", ".", "--markers-only"], cwd=self.root,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # In CI the secrets are stand-ins, the same for both.
        for g in ("auth", "auth-demo"):
            self.services[g]["environment"]["SESSION_SECRET"] = "cidummy0"
        for args, code in ((self.config, 0), ({**self.config, "services": {**self.services, "auth-demo": {
                **self.services["auth-demo"], "networks": {"auth_proxy": None}}}}, 1)):
            r = subprocess.run([sys.executable, "-I", "scaffold/scripts/server/demogateway.py", "--verify", "."],
                               cwd=self.root, input=json.dumps(args), capture_output=True, text=True)
            self.assertEqual(r.returncode, code, r.stdout + r.stderr)

    def test_an_ordinary_server_renders_no_table(self):
        self.assertTrue((self.root / ".generated/caddy/site-gateways.tsv").is_file())
        self.inventory("")
        self.rendered()
        for f in ("site-gateways.tsv", "demo-side.yml"):  # nor keeps an old one
            self.assertFalse((self.root / ".generated/caddy" / f).exists(), f)
        self.assertNotIn("demo-side", (self.root / ".generated/caddy/networks.yml").read_text())

    def test_only_an_enabled_app_is_labelled(self):
        side = lambda: (self.root / ".generated/caddy/demo-side.yml").read_text()
        self.assertIn("  club:\n", side())
        self.edit("docker-compose.yml", "  - apps/club/docker-compose.yml\n", "")
        self.rendered()
        self.assertNotIn("club", side())
        self.assertIn("  requests:\n", side())
        resolve(self.root)  # which has no service club to label

    def test_a_declaration_in_any_doubt_declares_nothing(self):
        for line in ("",
                     "      provision_demo_gateway: auth-dem\n",
                     "      provision_demo_gateway: auth\n",
                     "      provision_demo_gateway:\n",
                     "      provision_demo_gateway: true\n",
                     "      provision_demo_gateway: [auth-demo]\n",
                     "      provision_demo_gateway: Auth-demo\n",
                     "      provision_demo_gateway=auth-demo\n",
                     "      provision_demo_gateways: auth-demo\n",
                     "      Provision_demo_gateway: auth-demo\n",
                     "      motd: |\n        provision_demo_gateway: auth-demo\n",
                     "      provision_demo_gateway: auth-demo\n  vars:\n    provision_demo_gateway: auth-x\n",
                     "      provision_demo_gateway: auth-demo\n      provision_demo_server: true\n",
                     "      provision_demo_gateway: auth-demo\n      provision_demo_sever: true\n",
                     "      provision_demo_gateway: auth-demo\n  bad: [\n"):
            with self.subTest(line):
                shutil.copy(self.base / "ansible/inventory.yml", self.root / "ansible/inventory.yml")
                self.inventory(line)
                self.refused("refused: auth-demo: The image is the sign-in gateway's demonstration build",
                             "refused: club: The scaffold-data-fictional marker in apps/club does not count here")
                if line:
                    r = subprocess.run([sys.executable, "-I", CHECK, "--root", ".", "--markers-only"], cwd=self.root,
                                       capture_output=True, text=True)
                    if "motd" not in line and "bad" not in line:
                        self.assertEqual(r.returncode, 1, line)

    def test_the_named_folder_must_be_an_enabled_second_gateway(self):
        self.edit("docker-compose.yml", "  - apps/auth-demo/docker-compose.yml\n", "")
        self.refused("is not an enabled second gateway")
        shutil.copy(self.base / "docker-compose.yml", self.root / "docker-compose.yml")
        self.edit("apps/auth-demo/auth-demo.caddy", "scaffold-gateway-domains:", "no-domains:")
        self.refused("is not an enabled second gateway")

    def test_the_server_must_be_public(self):
        self.edit("ansible/inventory.yml", "provision_data_class: public", "provision_data_class: personal")
        self.refused("counts only on a server whose provision_data_class")

    def test_the_server_wide_setting_keeps_its_meaning(self):
        self.inventory("      provision_demo_server: true\n")
        self.held({"auth"}, "standard build")
        self.labels[self.services["auth"]["image"]] = {BUILD: "demo"}
        self.assertEqual(self.run_check(), {}, self.out)

    # --- the builds --------------------------------------------------------------

    def test_each_gateway_runs_its_own_build_alone(self):
        demo, standard = self.services["auth-demo"]["image"], self.services["auth"]["image"]
        for build in ("demo", None, "Demo"):
            self.labels[standard] = {BUILD: build} if build else None
            self.held({"auth"}, "")
        self.labels[standard] = {BUILD: "standard"}
        for build in ("standard", None, "Demo"):
            self.labels[demo] = {BUILD: build} if build else None
            self.held({"auth-demo"}, "")
        self.labels[demo] = {BUILD: "demo"}
        # The declared gateway's image in another gateway, or in an app.
        for app in ("auth", "staff", "club"):
            with self.subTest(app):
                config = copy.deepcopy(self.config)
                self.services[app]["image"] = demo
                self.assertEqual(set(self.run_check()), {app}, self.out)
                self.config, self.services = config, config["services"]
        self.edit("apps/auth-demo/docker-compose.yml", "\nvolumes:", "\n  second:\n    image: x\nvolumes:")
        self.services["second"] = {"image": demo, "networks": {"auth-demo_proxy": None}}
        self.held({"auth-demo"}, "in a service other than")

    def test_a_second_demonstration_gateway_is_refused(self):
        """An earlier release may have declared it, so its container may run."""
        self.inventory("      provision_demo_gateway: auth-other\n")
        shutil.copytree(self.root / "apps/auth-demo", self.root / "apps/auth-other")
        self.edit("docker-compose.yml", "  - apps/staff/", "  - apps/auth-other/docker-compose.yml\n  - apps/staff/")
        for f in ("docker-compose.yml", "auth-demo.caddy"):
            path = self.root / "apps/auth-other" / f
            path.write_text(path.read_text().replace("auth-demo", "auth-other").replace("auth_demo", "auth_other")
                            .replace("show.demo.test", "other.demo.test"))
        (self.root / "apps/auth-other/auth-demo.caddy").rename(self.root / "apps/auth-other/auth-other.caddy")
        self.rendered()
        self.config = resolve(self.root)
        self.labels[self.config["services"]["auth-other"]["image"]] = {BUILD: "demo"}
        self.refused("refused: auth-demo: The image is the sign-in gateway's demonstration build",
                     "declares auth-other alone")

    # --- a release that changes sides ----------------------------------------------

    def docker(self, containers=(), volumes=(), labelled=(), unreadable=()):
        """What is on the server, by a docker that lists it: each container as
        (service, side, build, networks[, project, name, image]) and each
        volume as (name, side). labelled holds the images and the networks
        that carry the label, and unreadable those that Docker does not show.
        It passes on every other command, so Caddy
        still runs."""
        containers = [(*r, *("deploy", "a-name", "an-image")[len(r) - 4:]) if len(r) >= 4 else r for r in containers]
        folder = self.root / "bin"
        folder.mkdir(exist_ok=True)
        for name, rows in (("containers", containers), ("volumes", volumes), ):
            (folder / name).write_text("".join("\t".join(map(json.dumps, r)) + "\n" for r in rows))
        for name, names in (("labelled", labelled), ("unreadable", unreadable)):
            (folder / name).write_text("".join(f"{x}\n" for x in names))
        (folder / "docker").write_text(
            f"#!/bin/sh\ncase \"$*\" in *{SIDE}*) ;; *) exec {shutil.which('docker')} \"$@\";; esac\nfor last; do :; done\ncase \"$1 $2\" in\n'ps -a') cat {folder}/containers; exit;;\n"
            f"'volume ls') cat {folder}/volumes; exit;;\n'image inspect'|'network inspect') case \"$*\" in *{SIDE}*)\n"
            f"if grep -qxF \"$last\" {folder}/unreadable; then exit 1; fi\nif grep -qxF \"$last\" {folder}/labelled; then echo demonstration; else echo; fi; exit;; esac;;\nesac\nexec {shutil.which('docker')} \"$@\"\n")
        (folder / "docker").chmod(0o755)
        self.env["PATH"] = f"{folder}:{os.environ['PATH']}"

    # As the fixture leaves the server, and as a server of before it does.
    DEMO = [("auth-demo", "demonstration", "demo", "deploy_auth-demo_proxy"), ("auth-demo-uid-init", "", "", "none"),
            ("club", "demonstration", "", "deploy_club_proxy"), ("requests", "demonstration", "", "deploy_requests_proxy")]
    STANDARD = [("auth", "", "standard", "deploy_auth_proxy"), ("staff", "", "", "deploy_staff_proxy"),
                ("caddy", "", "", "deploy_auth_proxy,deploy_club_proxy,deploy_staff_proxy"), ("egress-club", "", "", "deploy_club_egress,deploy_club_proxy")]
    VOLUMES = [("deploy_auth_demo_data", "demonstration"), ("deploy_club_data", "demonstration"), ("deploy_staff_data", ""),
               ("another", "")]

    def ordinary(self, line=""):
        """The release without the demonstration, whose names are standard ones."""
        self.inventory(line)
        for app in ("club", "requests"):
            self.edit(f"apps/{app}/{app}.caddy", "# scaffold-data-fictional", "# no longer")
        self.rendered()
        self.config = resolve(self.root)
        self.services = self.config["services"]
        self.labels = {v["image"]: None for v in self.services.values()}
        self.live = self.root.with_name("gone")

    def test_the_next_release_and_the_retry_of_a_failed_one_pass(self):
        """Whatever part of the first deploy came to be, it says its side."""
        self.release()
        for n in range(len(self.DEMO) + 1):
            self.docker(self.STANDARD + self.DEMO[:n], self.VOLUMES)
            self.assertEqual(self.run_check(), {}, self.out)
        self.live = self.root.with_name("gone")
        self.assertEqual(self.run_check(), {}, self.out)

    def test_a_name_that_the_other_side_has_on_the_server_is_refused(self):
        self.release()
        for service, network in (("auth-demo", "auth-demo"), ("club", "club")):
            self.docker(self.STANDARD + [(service, "", "", f"deploy_{network}_proxy")])
            self.refused(f"refused: {service}: A container of the standard side is still on the server")
        # A container with a name of its own, on the network of an app here.
        self.docker([("older", "", "", "deploy_club_proxy")])
        self.refused("refused: older: A container of the standard side")
        self.assertIn("People cannot use the app from then until", self.out)
        # From another project, or started by hand: its networks alone count.
        for project in ("other", ""):
            self.docker([("club" if project else "", "", "", "bridge,deploy_club_proxy", project, "by-hand")])
            self.refused("refused: by-hand: A container of the standard side")
            self.docker([("club" if project else "", "", "", "bridge,deploy_staff_proxy", project, "by-hand")])
            self.assertEqual(self.run_check(), {}, self.out)
            # Whatever its labels hold, only its networks matter, and it is named.
            odd = ("a\tb\nc", "x\ty\n", "\t")
            self.docker(self.STANDARD + self.DEMO + [(*odd, "bridge", project, "by-hand")], self.VOLUMES + [("another-one", "a\tb\n")])
            self.assertEqual(self.run_check(), {}, self.out)
            self.docker([(*odd, "bridge,deploy_club_proxy", project, "by-hand")])
            self.refused("refused: by-hand: A container of the standard side")
            self.assertNotIn("Docker did not list", self.out)
        self.docker([("staff", "demonstration", "", "deploy_x")])
        self.refused("refused: staff: A container of the demonstration side")
        self.docker(volumes=[("deploy_club_data", "")])
        self.refused("refused: deploy_club_data: A volume of the standard side", "That deletes the data in it")
        self.docker(volumes=[("deploy_staff_data", "demonstration")])
        self.refused("refused: deploy_staff_data: A volume of the demonstration side", "That deletes the data in it")
        # A volume by the name that Compose gives it, and by the one it has by default.
        volume = self.config["volumes"]["staff_data"]
        for name, other in (("called-otherwise", "deploy_staff_data"), (None, "staff_data")):
            volume.pop("name", None)
            volume.update({"name": name} if name else {})
            self.docker(volumes=[(name or "deploy_staff_data", "demonstration")])
            self.refused("A volume of the demonstration side")
            self.docker(volumes=[(other, "demonstration")])
            self.assertEqual(self.run_check(), {}, self.out)

    def test_an_image_that_carries_the_label_holds_its_app_alone(self):
        """Docker copies it to the container, which says nothing then."""
        image = self.services["staff"]["image"]
        self.live = self.root.with_name("gone")
        for ordinary in (False, True):
            if ordinary:
                self.ordinary()
            for value in ("demonstration", "standard", ""):
                with self.subTest(ordinary=ordinary, value=value):
                    self.labels[image] = {SIDE: value}
                    self.docker([self.STANDARD[0]])
                    # The two fixture apps run one image.
                    self.assertEqual(set(self.run_check()), {"staff", "club"}, self.out)
                    self.assertIn("The image carries the label", self.out)
            self.labels[image] = None
            # Such a container from before this check: its networks say its side.
            staff = ("staff", "demonstration", "", "deploy_staff_proxy")
            self.docker([staff], labelled=["an-image"])
            self.assertEqual(self.run_check(), {}, self.out)
            # What Docker does not show leaves the container's own label standing.
            for shown in ({"labelled": ["an-image", "deploy_staff_proxy"]}, {"unreadable": ["an-image"]},
                          {"labelled": ["an-image"], "unreadable": ["deploy_staff_proxy"]}):
                with self.subTest(ordinary=ordinary, **shown):
                    self.docker([staff], **shown)
                    self.refused("refused: staff: A container of the demonstration side")

    def test_the_label_in_the_compose_file_of_an_ordinary_server_holds_the_app(self):
        self.ordinary()
        self.docker(self.STANDARD)
        for kind, name in (("services", "staff"), ("volumes", "staff_data")):
            with self.subTest(kind):
                before = copy.deepcopy(self.config[kind][name])
                self.config[kind][name].setdefault("labels", {})[SIDE] = "demonstration"
                self.held({"staff"}, "which only the renderer writes")
                self.config[kind][name].update(labels={SIDE: ""})
                self.held({"staff"}, "which only the renderer writes")
                self.config[kind][name] = before
        self.assertEqual(self.run_check(), {}, self.out)

    def test_a_release_that_declares_nothing_finds_the_demonstrations_containers(self):
        """However many releases ago they came: nothing is read from the live one."""
        self.ordinary()
        self.docker(self.STANDARD, [("deploy_staff_data", ""), ("deploy_club_data", "")])
        self.assertEqual(self.run_check(), {}, self.out)
        for row, name in ((self.DEMO[0], "auth-demo"), (self.DEMO[2], "club"), (("auth-demo", "", "demo", ""), "auth-demo"),
                          (("older", "demonstration", "", "deploy_club_proxy"), "older"),
                          (("auth", "", "demo", "deploy_auth_proxy"), "auth")):  # wholly a demonstration before
            with self.subTest(row):
                self.docker([row])
                self.refused(f"refused: {name}: A container of the demonstration side is still on the server")
        self.docker(volumes=[("deploy_club_data", "demonstration")])
        self.refused("refused: deploy_club_data: A volume of the demonstration side")
        # One that nothing here has the name of is removed by the deploy, or stays.
        self.docker([("gone", "demonstration", "demo", "deploy_gone_proxy")], [("deploy_gone_data", "demonstration")])
        self.assertEqual(self.run_check(), {}, self.out)

    def test_a_server_that_is_wholly_a_demonstration_has_one_side(self):
        self.ordinary("      provision_demo_server: true\n")
        self.docker([("auth", "", "demo", "deploy_auth_proxy"), *self.DEMO, ("staff", "", "", "deploy_staff_proxy")], self.VOLUMES)
        self.assertEqual(self.run_check(), {}, self.out)

    def test_the_live_release_need_not_be_readable(self):
        self.docker(self.STANDARD)
        self.live = self.root.with_name("broken-" + self.root.name)
        (self.live / "ansible").mkdir(parents=True)
        for f in ("docker-compose.yml", "ansible/inventory.yml"):
            (self.live / f).write_text(": [ not yaml {{\n\t provision_demo_gateway: x")
            (self.live / f).chmod(0)
        self.assertEqual(self.run_check(), {}, self.out)
        self.ordinary()
        self.live = self.root.with_name("broken-" + self.root.name)
        self.assertEqual(self.run_check(), {}, self.out)

    def test_docker_that_lists_nothing_stops_a_declaring_server_alone(self):
        self.release()
        self.docker()
        (self.root / "bin/docker").write_text((self.root / "bin/docker").read_text().replace("cat ", "false "))
        self.refused("Docker did not list what is on the server")
        self.docker([("club",)])
        self.refused("Docker did not list what is on the server")
        self.docker(self.STANDARD, self.VOLUMES)
        (self.root / "bin/volumes").write_text("not JSON\tat all\n")
        self.refused("Docker did not list what is on the server")
        self.docker(self.STANDARD, self.VOLUMES)
        self.assertEqual(self.run_check(), {}, self.out)
        self.assertNotIn("warning: Docker", self.out)
        self.ordinary()
        self.docker([("club",)])
        self.assertEqual(self.run_check(), {}, self.out)
        self.assertIn("warning: Docker did not list what is on the server", self.out)
        self.docker([("club",), self.DEMO[2]])
        self.refused("refused: club: A container of the demonstration side")
        # A server that has only now dropped its declaration does not go on.
        side = self.live / ".generated/caddy/demo-side.yml"
        side.parent.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.live)
        side.write_text("")
        self.docker([("club",)])
        self.refused("refused: the live release: Docker did not list")
        self.docker(self.STANDARD)
        self.assertEqual(self.run_check(), {}, self.out)

    def test_a_slow_docker_is_not_waited_for_twice(self):
        spec = importlib.util.spec_from_file_location("demogateway", self.root / "scaffold/scripts/server/demogateway.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertLessEqual(module.DOCKER_SECONDS, 60)
        module.DOCKER_SECONDS = 3
        self.docker()
        path = self.root / "bin/docker"
        path.write_text(path.read_text().replace("cat ", "exec sleep 20; cat "))
        split = module.Split(self.root)
        before, began = os.environ["PATH"], time.monotonic()
        os.environ["PATH"] = self.env["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", before)
        split.moved(self.root.with_name("gone"), self.config, {})
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(str(split.refusals).count("Docker did not list"), 1)

    def test_files_beside_the_compose_file_are_not_read_as_compose(self):
        self.release()
        self.docker(self.STANDARD + self.DEMO, self.VOLUMES)
        for text in ("services: !override {}\n", "a: 1\n---\nb: 2\n", "- a\n", "services:\n  - name: x\n"):
            (self.root / "apps/staff/settings.yml").write_text(text)
            self.assertEqual(self.run_check(), {}, self.out)

    def test_the_label_says_the_side_of_everything_on_it(self):
        side = "vps-scaffold.side"
        ours = {k: {n for n, v in self.config[k].items() if ((v or {}).get("labels") or {}).get(side) == "demonstration"}
                for k in ("services", "volumes", "networks")}
        self.assertEqual(ours, {
            "services": {"auth-demo", "club", "requests"},
            "volumes": {"auth_demo_data", "club_data", "requests_data"},
            "networks": {"auth-demo_proxy", "club_proxy", "requests_proxy"}})
        for kind, name, value in (("services", "club", None), ("services", "staff", "demonstration"),
                                  ("volumes", "club_data", "other"), ("volumes", "staff_data", "demonstration")):
            with self.subTest(name):
                before = copy.deepcopy(self.config[kind][name])
                self.config[kind][name].setdefault("labels", {})[side] = value
                self.held({name.removesuffix("_data")}, "does not say which side it is on")
                self.config[kind][name] = before

    def test_the_deploy_compares_with_the_live_release_without_being_asked(self):
        spec = importlib.util.spec_from_file_location("check", self.root / CHECK)
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        for labels, holds, live in (("local", "f", "/opt/deploy"), ("registry", None, None)):
            args = argparse.Namespace(live=None, labels=labels, holds=holds)
            self.assertEqual(check.live_release(args), live)

    def test_a_checkout_cannot_declare(self):
        self.live = self.root
        self.refused("deploys from a checkout")
        self.live = None
        self.edit("ansible/inventory.yml", "provision_data_class", "deploy_release_tree: false\n      provision_data_class")
        self.refused("needs the release tree")

    # --- the apps ------------------------------------------------------------------

    def test_every_app_behind_the_demonstration_carries_the_marker(self):
        self.edit("apps/club/club.caddy", "# scaffold-data-fictional: personal -- invented members of an invented club\n", "")
        self.refused("club: apps/club stands behind the demonstration gateway apps/auth-demo, and it is")

    def test_the_marker_admits_personal_information_behind_the_demonstration_alone(self):
        # The two apps run one image, so each is judged by its own place.
        self.labels[self.services["club"]["image"]] = personal("club")
        self.held({"staff"}, "declares personal information")
        self.assertIn("note: club: [A] Data class:", self.out)

    def test_an_app_behind_the_standard_gateway_may_not_carry_the_marker(self):
        self.edit("apps/staff/staff.caddy", "staff.{$DOMAIN}", "# scaffold-data-fictional: personal -- not so\nstaff.{$DOMAIN}")
        for image in (None, personal("staff")):
            self.labels[self.services["staff"]["image"]] = image
            held = self.run_check()
            self.assertEqual(set(held), {"staff"}, self.out)

    def test_an_app_with_sites_on_both_sides_is_held(self):
        with (self.root / "apps/club/club.caddy").open("a") as f:
            f.write('\n# scaffold-lint: public -- a page\nclub.demo.test {\n\trespond "ok" 200\n}\n')
        self.rendered()
        self.refused("and another gateway")

    def test_requests_runs_behind_the_demonstration_as_its_repository_publishes_it(self):
        self.assertEqual(self.run_check(), {}, self.out)
        self.assertIn("note: requests: [A] Data class:", self.out)
        self.edit("apps/requests/requests.caddy", "# scaffold-data-fictional", "# no longer")
        self.refused("refused: requests: apps/requests stands behind")

    def test_every_route_names_a_service_of_its_own_side(self):
        proxy = "\treverse_proxy %s {\n\t\timport strip_public\n\t}\n"
        cases = {
            "the other side": ("club", "", proxy % "staff:8080"),
            "the other gateway": ("club", "", proxy % "http://auth:8080"),
            "a demonstration app": ("staff", "", proxy % "club:8080"),
            "a snippet": ("club", "(via) {\n" + proxy % "staff:8080" + "}\n", "\timport via\n"),
            "dynamic": ("club", "", "\treverse_proxy {\n\t\tdynamic a club 8080\n\t\timport strip_public\n\t}\n"),
            "a setting": ("club", "", proxy % "{$DOMAIN}:8080"),
            "a variable": ("club", "", "\tvars up staff\n" + proxy % "{vars.up}:8080"),
            "an address": ("club", "", proxy % "10.232.7.3:8080"),
            "a container": ("club", "", proxy % "deploy-club-1:8080"),
            "a dot": ("club", "", proxy % "club.:8080"),
            "ports": ("club", "", proxy % "staff:8080-8081"),
        }
        for name, (app, top, body) in cases.items():
            with self.subTest(name):
                path = self.root / f"apps/{app}/{app}.caddy"
                before = path.read_text()
                path.write_text(before + f"\n{top}# scaffold-lint: public -- a page\n"
                                f"more.{'show.' if app == 'club' else ''}demo.test {{\n{body}}}\n")
                self.rendered()
                self.refused("which is not the name and port of a service on the site's own side")
                path.write_text(before)

    def test_what_caddys_configuration_may_say(self):
        """One change at a time to the configuration that Caddy gave."""
        def site(host):
            return next(r for r in self.routes if any(host in (m.get("host") or []) for m in r.get("match") or []))

        def proxy(host="club.show.demo.test"):
            return next(n for n in demogateway.objects(site(host)) if n.get("handler") == "reverse_proxy"
                        and any(u.get("dial", "").startswith("club:") for u in n.get("upstreams") or []))
        apart, unclear, wrong = "is not an app's site behind one", "finds where to pass requests on only as it runs", "which is not the name and port"
        errors = {"routes": [{"match": [{"host": ["staff.demo.test"]}], "handle": [
            {"handler": "vars", "scaffold_gateway": "auth:8080"}, {"handler": "reverse_proxy", "upstreams": [{"dial": "club:8080"}]}]}]}
        cases = {
            "a site domain of the other gateway": (lambda: site("club.show.demo.test")["match"][0].update(host=["club.demo.test"]), apart),
            "no host": (lambda: site("club.show.demo.test").pop("match"), apart),
            "an error route": (lambda: self.server.update(errors=errors), wrong),
            "a named route": (lambda: self.server.update(named_routes={"n": {"handle": [
                {"handler": "reverse_proxy", "upstreams": [{"dial": "club:8080"}]}]}}), apart),
            "a port that is not a number": (lambda: proxy()["upstreams"][0].update(dial="club:http"), wrong),
            "no port": (lambda: proxy()["upstreams"][0].update(dial="club"), wrong),
            "no upstream": (lambda: proxy().update(upstreams=[]), wrong),
            "dynamic upstreams": (lambda: proxy().update(dynamic_upstreams={"source": "a", "name": "club"}), unclear),
            "a transport through a proxy": (lambda: proxy().setdefault("transport", {}).update(forward_proxy_url="http://staff:8080"), unclear),
            "a transport through a proxy module": (lambda: proxy().setdefault("transport", {}).update(network_proxy={"from": "url"}), unclear),
        }
        spec = importlib.util.spec_from_file_location("demogateway", self.root / "scaffold/scripts/server/demogateway.py")
        demogateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demogateway)
        self.caddy = ["--caddy-config", str(self.root / "caddy.json")]
        for name, (change, why) in cases.items():
            with self.subTest(name):
                adapted = json.loads((self.tmp / "caddy.json").read_text())
                self.server = next(v for v in adapted["apps"]["http"]["servers"].values() if "club.show.demo.test" in json.dumps(v))
                self.routes = self.server["routes"]
                change()
                (self.root / "caddy.json").write_text(json.dumps(adapted))
                self.refused(why)

    def test_a_route_in_the_root_caddyfile_is_refused(self):
        with (self.root / "Caddyfile").open("a") as f:
            f.write("\nmore.show.demo.test {\n\treverse_proxy staff:8080\n}\n")
        self.caddy = []
        self.refused("is not an app's site behind one gateway")

    def test_routes_that_caddy_refuses_are_refused(self):
        with (self.root / "Caddyfile").open("a") as f:
            f.write("\nmore.demo.test {\n\tnothing_such\n}\n")
        self.caddy = []
        self.refused("The routes could not be read from Caddy")

    def test_no_service_answers_to_the_name_of_another(self):
        self.services["staff"]["networks"] = {"staff_proxy": {"aliases": ["club"]}}
        self.refused("staff also answers to the name club")
        self.services["staff"]["networks"] = {"staff_proxy": None}
        self.services["staff"]["container_name"] = "auth-demo"
        self.refused("staff also answers to the name auth-demo")

    def test_a_table_that_differs_from_the_routes_places_nothing(self):
        table = self.root / ".generated/caddy/site-gateways.tsv"
        text = table.read_text()
        for change in (text.replace("club\tauth-demo", "club\tauth"), "\n".join(text.splitlines()[:-1]) + "\n",
                       text + "ghost\tauth-demo\tghost.show.demo.test\n"):
            self.assertNotEqual(change, text)
            table.write_text(change)
            self.refused("does not agree")
        table.unlink()
        self.refused("site-gateways.tsv is missing")

    def test_another_gateway_cannot_stand_behind_the_demonstration(self):
        self.edit("docker-compose.yml", "  - apps/staff/", "  - apps/auth-x/docker-compose.yml\n  - apps/staff/")
        (self.root / "apps/auth-x").mkdir()
        (self.root / "apps/auth-x/docker-compose.yml").write_text("services:\n  auth-x:\n    image: x\n")
        (self.root / "apps/auth-x/auth-x.caddy").write_text(
            "# scaffold-gateway-domains: x.demo.test\n# scaffold-data-fictional: personal -- no\n"
            "# scaffold-lint: public -- sign-in\nauth-x.show.demo.test {\n\trespond \"x\" 200\n}\n")
        self.rendered()
        self.refused("refused: auth-x: apps/auth-x stands behind the demonstration gateway apps/auth-demo, and it is another")

    def test_the_demonstrations_sign_in_site_is_under_its_own_domain(self):
        self.edit("apps/auth-demo/auth-demo.caddy", "\nauth.show.demo.test {", "\nauth-show.demo.test {")
        self.rendered()
        self.refused("The sign-in site in apps/auth-demo is not under")

    def test_a_linked_folder_is_not_a_gateway(self):
        (self.root / "apps/auth-demo").rename(self.root / "elsewhere")
        (self.root / "apps/auth-demo").symlink_to("../elsewhere")
        self.refused("is not an enabled second gateway")

    def test_without_the_module_a_declaring_server_is_refused(self):
        (self.root / "scaffold/scripts/server/demogateway.py").unlink()
        self.refused("refused: the demonstration gateway checks could not be loaded")
        self.release()  # the live one alone declares it
        self.inventory("")
        for app in ("club", "requests"):
            self.edit(f"apps/{app}/{app}.caddy", "# scaffold-data-fictional", "# no longer")
        self.labels = dict.fromkeys(self.labels)
        self.refused("refused: the live release: the demonstration gateway checks could not be loaded")
        self.live = None
        self.assertEqual(self.run_check(), {}, self.out)

    def test_every_demonstration_app_can_be_reset(self):
        club, label = self.services["club"], "vps-scaffold.demo.prepare"
        second = {"type": "volume", "source": "club_more", "target": "/more"}
        self.config["volumes"]["club_more"] = {"name": "deploy_club_more"}
        for name, change in {
            "no label": lambda: club["labels"].pop(label),
            "no argument": lambda: club["labels"].update({label: ""}),
            "a command": lambda: club["labels"].update({label: "-demo-data; id"}),
            "no volume": lambda: club["volumes"].clear(),
            "two volumes": lambda: club["volumes"].append(second),
            "a read-only volume": lambda: club["volumes"][0].update(read_only=True),
        }.items():
            with self.subTest(name):
                before = copy.deepcopy(club)
                change()
                self.refused("refused: club: apps/club is on the demonstration side, where the server renews")
                club.clear()
                club.update(before)
        # The standard side needs none.
        self.services["staff"].pop("labels", None)
        self.assertEqual(self.run_check(), {}, self.out)

    # --- the domains -----------------------------------------------------------------

    def test_a_standard_gateway_stays_out_of_the_demonstrations_domains(self):
        self.edit("docker-compose.yml", "  - apps/staff/", "  - apps/auth-x/docker-compose.yml\n  - apps/staff/")
        (self.root / "apps/auth-x").mkdir()
        (self.root / "apps/auth-x/docker-compose.yml").write_text("services:\n  auth-x:\n    image: x\n")
        (self.root / "apps/auth-x/auth-x.caddy").write_text(
            "# scaffold-gateway-domains: x.show.demo.test\n# scaffold-lint: public -- sign-in\n"
            "auth.x.show.demo.test {\n\treverse_proxy auth-x:8080 {\n\t\theader_up X-A b\n\t}\n}\n")
        self.rendered()
        self.refused("x.show.demo.test of apps/auth-x is under")

    def test_the_settings_name_each_gateways_own_domains(self):
        for service, key, value, held in (
                ("auth-demo", "COOKIE_DOMAIN", ".demo.test", True), ("auth-demo", "COOKIE_DOMAIN", "", False),
                ("auth-demo", "DOMAIN", "demo.test", True), ("auth-demo", "DOMAIN", "", True),
                ("auth-demo", "AUTH_PUBLIC_URL", "https://auth.demo.test", True),
                ("auth-demo", "AUTH_PUBLIC_URL", "https://noshow.demo.test", True),
                ("auth", "DOMAIN", "show.demo.test", True), ("auth", "COOKIE_DOMAIN", ".a.show.demo.test", True),
                ("auth", "COOKIE_INSECURE", "true", True), ("auth", "COOKIE_INSECURE", "false", False)):
            with self.subTest(service=service, key=key, value=value):
                env = self.services[service]["environment"]
                before = dict(env)
                env[key] = value
                self.assertEqual(set(self.run_check()), {"auth-demo"} if held else set(), self.out)
                self.services[service]["environment"] = before

    def test_an_apps_settings_that_name_another_gateway_are_reported(self):
        env = self.services["club"]["environment"]
        for key in ("AUTH_URL", "GATEWAY_ASSERTION_ISSUER", "DEMO_SWITCH_URL"):
            for value, said in (("https://auth.demo.test", True), ("https://auth.show.demo.test/demo/switch", False), ("", False)):
                with self.subTest(key=key, value=value):
                    env[key] = value
                    self.assertEqual(self.run_check(), {}, self.out)
                    self.assertEqual(f"warning: {key} of club does not name the demonstration gateway" in self.out, said, self.out)
                    del env[key]

    # --- what the two share ------------------------------------------------------------

    def test_nothing_is_shared(self):
        mount = lambda source, kind="bind": {"type": kind, "source": source, "target": "/x"}
        at = lambda rel: str(self.root / rel)
        os.symlink("../auth/.env", self.root / "apps/auth-demo/link")
        volumes = lambda *m: lambda s: s["volumes"].extend(m)
        cases = {
            # name: (service, change, the apps held)
            "the standard database": ("auth-demo", volumes(mount("auth_data", "volume")), {"auth", "auth-demo"}),
            "the demonstration's database": ("staff", volumes(mount("auth_demo_data", "volume")), {"staff", "auth-demo"}),
            "the standard roles": ("auth-demo", volumes(mount(at(".generated/caddy/app-roles.tsv"))), {"auth-demo"}),
            "the standard keys": ("club", volumes(mount(at("apps/auth/signing-keys.pub"))), {"club"}),
            "the whole repo": ("club", volumes(mount(at(""))), {"club"}),
            "a link to the standard settings": ("auth-demo", volumes(mount(at("apps/auth-demo/link"))), {"auth-demo"}),
            "a path on the host": ("club", volumes(mount("/srv/x")), {"club"}),
            "another kind of mount": ("club", volumes(mount("x", "npipe")), {"club"}),
            "the demonstration's folder": ("staff", volumes(mount(at("apps/auth-demo"))), {"staff"}),
            "the folder above it": ("staff", volumes(mount(at("apps"))), {"staff"}),
            "every generated file": ("staff", volumes(mount(at(".generated"))), {"staff"}),
            "a network": ("auth-demo", lambda s: s["networks"].update({"auth_proxy": None}), {"auth", "auth-demo"}),
            "the default network": ("club", lambda s: (s["networks"].update({"default": None}),
                                                       self.services["staff"]["networks"].update({"default": None})), {"club", "staff"}),
            "the host's network": ("club", lambda s: s.update(network_mode="host"), {"club"}),
            "the demonstration's mounts": ("staff", lambda s: s.update(volumes_from=["auth-demo:ro"]), {"staff"}),
            "a Compose secret": ("auth-demo", lambda s: s.update(secrets=[{"source": "k"}]), {"auth-demo"}),
        }
        for name, (service, change, apps) in cases.items():
            with self.subTest(name):
                before = copy.deepcopy(self.services)
                change(self.services[service])
                self.assertEqual(set(self.run_check()), apps, self.out)
                self.config["services"] = self.services = before
        for name, spec in (("another's name", {"name": "deploy_staff_data"}), ("external", {"name": "deploy_club_data", "external": True}),
                           ("a host path", {"name": "deploy_club_data", "driver_opts": {"type": "none", "o": "bind", "device": "/srv/x"}})):
            with self.subTest("a volume with " + name):
                self.config["volumes"]["club_data"] = spec
                self.assertIn("club", self.run_check(), self.out)

    def test_the_demonstrations_volumes_are_plain_ones(self):
        for change in ({"name": "elsewhere"}, {"driver_opts": {"type": "none", "o": "bind", "device": "/srv"}}, {"external": True}):
            with self.subTest(change):
                before = dict(self.config["volumes"]["club_data"])
                self.config["volumes"]["club_data"].update(change)
                self.held({"club"}, "is not a plain volume of this stack")
                self.config["volumes"]["club_data"] = before

    def test_a_service_outside_the_app_folders_is_held_too(self):
        self.services["extra"] = {"image": "example/extra@sha256:" + "0" * 64, "networks": {"club_proxy": None}}
        self.labels[self.services["extra"]["image"]] = None
        self.held({"extra", "club"}, "share the network")

    def test_no_secret_is_shared_and_none_is_printed(self):
        value = self.services["auth"]["environment"]["DATA_ENCRYPTION_KEY"]
        for service, key, held in (("auth-demo", "SESSION_SECRET", "auth-demo"), ("auth-demo", "NTFY_TOKEN", "auth-demo"),
                                   ("auth-demo", "DATA_ENCRYPTION_KEY_PREVIOUS", "auth-demo"), ("club", "API_KEY", "club")):
            with self.subTest(service=service, key=key):
                env = self.services[service]["environment"]
                before = dict(env)
                env[key] = "another-value " + value
                self.held({held}, f"{key} of {service} and DATA_ENCRYPTION_KEY of auth hold the same secret")
                self.assertNotIn(value, self.out + (self.root / "holds.tsv").read_text())
                self.services[service]["environment"] = before
        self.services["staff"]["environment"]["TOKEN"] = self.services["auth-demo"]["environment"]["SESSION_SECRET"]
        self.held({"auth-demo"}, "TOKEN of staff")

    def test_no_signing_key_is_shared(self):
        line = "# a comment that both files may hold, of thirty-two characters\nk1 " + "A" * 43 + "\n"
        (self.root / "apps/auth/signing-keys.pub").write_text(line)
        (self.root / "apps/auth-demo/signing-keys.pub").write_text(line.replace("A" * 43, "B" * 43))
        self.assertEqual(self.run_check(), {}, self.out)
        (self.root / "apps/auth-demo/signing-keys.pub").write_text(line)
        self.refused("list the same key")


class Input(unittest.TestCase):
    def test_a_server_without_a_demonstration_reads_its_whole_input(self):
        """Docker Compose writes the stack into a pipe, and fails when nobody reads it."""
        with tempfile.TemporaryDirectory() as root:
            Path(root, "apps").mkdir()
            check = [sys.executable, "-I", str(REPO / "scripts/server/demogateway.py"), "--verify", root]
            with subprocess.Popen(check, stdin=subprocess.PIPE) as p:
                p.stdin.write(b" " * 4_000_000)  # more than any pipe holds
                p.stdin.close()
            self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
