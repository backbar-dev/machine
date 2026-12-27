#!/usr/bin/env python3
"""One demonstration gateway beside the standard one (scripts/server/
demogateway.py, docs/07-auth.md): a server repo with both is rendered by the
real renderer and resolved by docker compose, then changed one thing at a time.

    python3 -I scripts/tests/test_demogateway.py

Needs docker compose; pulls no image.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "scripts/tests/fixtures/demo-gateway"
AUTH = REPO / "scripts/containment/fixture/apps/auth"
CATALOGUE = REPO / "docker/tests/fixtures/server-shapes/server4/apps/auth/auth.caddy"
CHECK = "scaffold/scripts/server/check-app-declarations.py"
BUILD = "org.backbar.gateway.build"
DECL = "org.vps-app-kit.declaration"  # retired-term-ok: the label that images carry


def personal(name):
    return json.dumps({"card_pages": [], "card_roles": [], "data_class": "personal", "hard_unconfirmed": [], "members": [],
                       "name": name, "network": [], "outbound": [], "public": [], "roles": [], "schema": 1, "smtp": "",
                       "webhooks": []})


def assemble(root, catalogue):
    """The server repo, with throwaway settings, before it is rendered."""
    shutil.copytree(FIXTURE, root)
    shutil.copytree(AUTH, root / "apps/auth")
    shutil.copy(catalogue, root / "apps/auth/auth.caddy")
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

    def setUp(self):
        self.root = self.tmp / self.id().rsplit(".", 1)[-1]
        shutil.copytree(self.base, self.root, symlinks=True)
        self.config = json.loads(self.resolved.replace(str(self.base), str(self.root)))
        self.services = self.config["services"]
        self.labels = {v["image"]: None for v in self.services.values()}
        self.labels[self.services["auth"]["image"]] = {BUILD: "standard"}
        self.labels[self.services["auth-demo"]["image"]] = {BUILD: "demo"}

    def edit(self, rel, old, new):
        p = self.root / rel
        text = p.read_text()
        self.assertIn(old, text)
        p.write_text(text.replace(old, new))

    def inventory(self, line):
        self.edit("ansible/inventory.yml", "      provision_demo_gateway: auth-demo\n", line)

    def rendered(self):
        r = render(self.root)
        self.assertEqual(r.returncode, 0, r.stderr)

    def run_check(self, *args):
        for name, data in (("labels.json", self.labels), ("config.json", self.config)):
            (self.root / name).write_text(json.dumps(data))
        holds = self.root / "holds.tsv"
        holds.unlink(missing_ok=True)
        r = subprocess.run([sys.executable, "-I", CHECK, "--root", ".", *(args or (
            "--labels", "labels.json", "--compose-config", "config.json", "--holds", "holds.tsv"))],
            cwd=self.root, capture_output=True, text=True, env={**os.environ, "GITHUB_ACTIONS": ""})
        self.out = r.stdout + r.stderr
        self.code = r.returncode
        self.assertIn(self.code, (0, 1, 2), self.out)
        if self.code == 2:
            self.assertIn("nothing of this release may deploy", self.out)
        return {l.split("\t")[0]: l.split("\t")[2] for l in holds.read_text().splitlines()} if holds.exists() else {}

    def held(self, apps, reason):
        held = self.run_check()
        self.assertEqual(set(held), set(apps), self.out)
        for app in apps:
            self.assertIn(reason, held[app])

    def refused(self, *reasons):
        """The deploy is refused whole, so the live release keeps its routes."""
        self.run_check()
        self.assertEqual(self.code, 2, self.out)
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
        self.assertFalse((self.root / ".generated/caddy/site-gateways.tsv").exists())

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

    # --- the apps ------------------------------------------------------------------

    def test_every_app_behind_the_demonstration_carries_the_marker(self):
        self.edit("apps/club/club.caddy", "# scaffold-data-fictional: personal -- invented members of an invented club\n", "")
        self.refused("club: apps/club stands behind the demonstration gateway apps/auth-demo without")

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

    def test_no_route_reaches_the_other_side(self):
        for app, upstream in (("staff", "club:8080"), ("staff", "http://auth-demo:8080"), ("club", "deploy-staff-1:8080"),
                              ("club", "auth:8080")):
            with self.subTest(app=app, upstream=upstream):
                path = self.root / f"apps/{app}/{app}.caddy"
                before = path.read_text()
                path.write_text(before + f"\n# scaffold-lint: public -- a page\nmore.{'show.' if app == 'club' else ''}demo.test {{\n"
                                f"\treverse_proxy {upstream} {{\n\t\timport strip_public\n\t}}\n}}\n")
                self.rendered()
                self.refused(f"refused: {app}: A route of", "is on the other side")
                path.write_text(before)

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

    # --- what the two share ------------------------------------------------------------

    def test_nothing_is_shared(self):
        mount = lambda source, kind="bind": {"type": kind, "source": source, "target": "/x"}
        at = lambda rel: str(self.root / rel)
        os.symlink("../auth/.env", self.root / "apps/auth-demo/link")
        cases = {
            # name: (service, change, the apps held)
            "the standard database": ("auth-demo", lambda s: s["volumes"].append(mount("auth_data", "volume")), {"auth", "auth-demo"}),
            "the demonstration's database": ("auth", lambda s: s["volumes"].append(mount("auth_demo_data", "volume")), {"auth", "auth-demo"}),
            "the database, by an app": ("staff", lambda s: s["volumes"].append(mount("auth_demo_data", "volume")), {"staff", "auth-demo"}),
            "an app's volume": ("club", lambda s: s["volumes"].append(mount("staff_data", "volume")), {"staff", "club"}),
            "the standard roles": ("auth-demo", lambda s: s["volumes"].append(mount(at(".generated/caddy/app-roles.tsv"))), {"auth-demo"}),
            "the standard keys": ("auth-demo", lambda s: s["volumes"].append(mount(at("apps/auth/signing-keys.pub"))), {"auth-demo"}),
            "the whole repo": ("auth-demo", lambda s: s["volumes"].append(mount(at(""))), {"auth-demo"}),
            "a link to the standard settings": ("auth-demo", lambda s: s["volumes"].append(mount(at("apps/auth-demo/link"))), {"auth-demo"}),
            "a path on the host": ("auth-demo", lambda s: s["volumes"].append(mount("/srv/x")), {"auth-demo"}),
            "the demonstration's roles": ("auth", lambda s: s["volumes"].append(mount(at(".generated/caddy/auth-demo/app-roles.tsv"))), {"auth"}),
            "the demonstration's folder": ("staff", lambda s: s["volumes"].append(mount(at("apps/auth-demo"))), {"staff"}),
            "the standard folder": ("club", lambda s: s["volumes"].append(mount(at("apps/auth/.env"))), {"club"}),
            "a network": ("auth-demo", lambda s: s["networks"].update({"auth_proxy": None}), {"auth", "auth-demo"}),
            "an app's network": ("staff", lambda s: s["networks"].update({"club_proxy": None}), {"staff", "club"}),
            "the host's network": ("auth-demo", lambda s: s.update(network_mode="host"), {"auth-demo"}),
            "a service's network": ("auth-demo", lambda s: s.update(network_mode="service:auth"), {"auth", "auth-demo"}),
            "a service's mounts": ("staff", lambda s: s.update(volumes_from=["auth-demo:ro"]), {"staff", "auth-demo"}),
            "a Compose secret": ("auth-demo", lambda s: s.update(secrets=[{"source": "k"}]), {"auth-demo"}),
        }
        for name, (service, change, apps) in cases.items():
            with self.subTest(name):
                before = copy.deepcopy(self.services[service])
                change(self.services[service])
                self.assertEqual(set(self.run_check()), apps, self.out)
                self.services[service] = before
        for kind, key, other in (("volumes", "auth_demo_data", "auth_data"), ("networks", "auth-demo_proxy", "auth_proxy")):
            with self.subTest("one name for two " + kind):
                before = self.config[kind][key]
                self.config[kind][key] = {"name": self.config[kind][other]["name"]}
                self.assertEqual(set(self.run_check()), {"auth", "auth-demo"}, self.out)
                self.config[kind][key] = {**before, "external": True}
                self.assertEqual(set(self.run_check()), {"auth-demo"}, self.out)
                self.config[kind][key] = before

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


if __name__ == "__main__":
    unittest.main()
