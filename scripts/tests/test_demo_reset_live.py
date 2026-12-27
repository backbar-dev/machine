#!/usr/bin/env python3
"""vps-demo-reset (docs/07, "The reset") on real containers: Caddy, both
gateways, a fixture app on each side and visitors who write all the while.
It is killed at every step, given images that break their contract, and given
containers and volumes that are not the demonstration's.

    python3 -I scripts/tests/test_demo_reset_live.py

Needs Docker with Compose. Builds one image from this repo's pinned Caddy.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_demogateway_live as live  # noqa: E402

REPO = live.repo.REPO
FILES = REPO / "scripts/tests/fixtures/demo-reset"
SCRIPT = REPO / "ansible/roles/deploy-user/files/vps-demo-reset"
CLUB, STAFF, DEMO, AUTH = live.CLUB, live.STAFF, live.DEMO, live.AUTH
VOLUMES = "/var/lib/docker/volumes"


def sh(*words, check=True, **more):
    r = subprocess.run([str(w) for w in words], capture_output=True, text=True, timeout=300, **more)
    if check and r.returncode:
        raise AssertionError(f"{' '.join(map(str, words))[:300]}: {r.stdout[-1500:]}{r.stderr[-1500:]}")
    return r


class Reset(live.Live):
    requests = False
    test_the_two_stand_apart = None  # test_demogateway_live.py runs it

    @classmethod
    def assembled(cls):
        cls.image = f"{cls.project}-app:test"
        base = re.search(r"image: *(caddy:\S+@sha256:[0-9a-f]{64})", (REPO / "docker/caddy.base.yml").read_text())[1]
        sh("docker", "build", "-q", "-t", cls.image, "--build-arg", f"BASE={base}", FILES)
        cls.addClassCleanup(sh, "docker", "image", "rm", "-f", cls.image, check=False)
        for app in ("club", "staff"):
            path = cls.root / f"apps/{app}/docker-compose.yml"
            text = re.sub(r"image: traefik\S+", f"image: {cls.image}", path.read_text())
            path.write_text(text.replace("mem_limit: 32m", "mem_limit: 96m").replace(
                "      - WHOAMI_PORT_NUMBER=8080\n", "      - NOTE=a $$dollar and $${braces}\n").replace(
                "    pids_limit: 32\n", "    pids_limit: 32\n    healthcheck:\n      test: [CMD, /app, -healthcheck]\n"
                "      interval: 15s\n      start_period: 60s\n"))
        shutil.rmtree(cls.root / "apps/requests")
        for f, pattern in (("docker-compose.yml", r"  - apps/requests/\S+\n"),
                           ("apps/auth-demo/account-roles.tsv", r"(?m)^\S+\trequests\t\S+\n")):
            path = cls.root / f
            path.write_text(re.sub(pattern, "", path.read_text()))
        # The other live test's rules for the published image, which is not here.
        live.OVERRIDE = re.sub(r"  requests:\n    platform: \S+\n", "", live.OVERRIDE)

    @classmethod
    def wait(cls):
        super().wait()
        for _ in range(60):
            if all(sh("docker", "exec", cls.compose("ps", "-aq", s), "/app", "-healthcheck", check=False).returncode == 0
                   for s in ("club", "staff")):
                return
            time.sleep(1)
        raise AssertionError("the apps did not become healthy: " + cls.compose("logs", "--tail", "15", "club", "staff"))

    def setUp(self):
        self.state = self.tmp / "state"
        shutil.rmtree(self.state, ignore_errors=True)
        self.state.mkdir()
        self.argument("-demo-data")

    # --- the server

    def argument(self, value):
        path = self.root / "apps/club/docker-compose.yml"
        path.write_text(re.sub(r'(demo\.prepare: )".*"', rf'\1"{value}"', path.read_text()))

    def host(self, *args, kill="", seconds="20", inside=None):
        """vps-demo-reset, as root of the machine that Docker runs on."""
        words = ["docker", "run", "--rm", "--init", "--user", "0:0", "--network", "none", "--entrypoint", inside[0] if inside else "/host.py"]
        for a, b in (("/var/run/docker.sock", "/var/run/docker.sock"), (VOLUMES, VOLUMES), (self.tmp, self.tmp),
                     (FILES / "host.py", "/host.py:ro"), (SCRIPT, "/vps-demo-reset:ro")):
            words += ["-v", f"{a}:{b}"]
        for k, v in dict(COMPOSE_PROJECT_NAME=self.project, COMPOSE_FILE="docker-compose.yml:test.yml", RELEASE=self.root,
                         SCRIPT="/vps-demo-reset", HOST_STATE=self.state, KILL=kill, SECONDS_EACH=seconds).items():
            words += ["-e", f"{k}={v}"]
        return sh(*words, self.image, *(inside[1:] if inside else args or ("--locked",)), check=False)

    def alerts(self):
        path = self.state / "alerts"
        return path.read_text().splitlines() if path.exists() else []

    def club(self, *args):
        """What the club's app says of itself: its dataset, all its entries and the fictional ones."""
        out = self.compose("exec", "-T", "club", "/usr/bin/python3", "-c",
                           "import urllib.request as u; print(u.urlopen(u.Request('http://127.0.0.1:8080/', "
                           f"method={'POST' if args else 'GET'!r}{', data=b' + repr('x') if args else ''})).read().decode())")
        return out.split()

    def files(self, volume="club_data"):
        r = self.host(inside=("/bin/sh", "-c", f"cd {VOLUMES}/{self.project}_{volume} && find . -type f | sort"))
        return r.stdout.split()

    def standard(self):
        """Everything of the standard side that a reset could have changed."""
        out = {}
        for s in ("auth", "staff", "caddy"):
            cid = self.compose("ps", "-aq", s)
            c = json.loads(sh("docker", "container", "inspect", cid).stdout)[0]
            out[s] = (cid, c["State"]["StartedAt"], c["State"]["Status"], c["RestartCount"],
                      sorted(m.get("Name", "") for m in c["Mounts"]))
        r = self.host(inside=("/bin/sh", "-c", f"cd {VOLUMES}/{self.project}_staff_data && find . -type f | sort | xargs md5sum; ls -lAn . _data"))
        out["data"] = r.stdout
        self.assertIn("app.db", r.stdout)
        return out

    def fresh(self, before):
        """Only the new fictional data, and nothing of what was there."""
        value, entries, fictional = self.club()
        self.assertRegex(value, r"^[0-9a-f]{32}$")
        self.assertNotEqual(value, before)
        self.assertEqual((entries, fictional), ("2", "2"))
        self.assertEqual(self.files(), ["./_data/app.db"])

    def open(self):
        self.assertFalse((self.state / "demo-reset.json").exists())
        b = live.Browser(self.port)
        self.assertEqual(b.ask("GET", f"https://{DEMO}/login", cookies={})[0], 200)

    # --- the tests

    def test_a_reset_during_writes(self):
        visitor, member = live.Browser(self.port), live.Browser(self.port)
        self.assertEqual(self.demo_sign_in(visitor)[0], 200)
        self.assertEqual(self.standard_sign_in(member)[0], 200)
        before, dataset = self.standard(), self.club()[0]
        self.assertEqual(visitor.ask("POST", f"https://{CLUB}/", {"a": "b"})[0], 200)
        self.assertEqual(self.club()[1:], ["3", "2"])
        done, wrote, gaps, staff = threading.Event(), [], [], []

        def visit():
            while not done.is_set():
                try:
                    wrote.append(visitor.ask("POST", f"https://{CLUB}/", {"a": "b"})[0])
                except OSError:
                    wrote.append(0)

        def watch():
            b, gone = live.Browser(self.port), None
            while not done.is_set():
                try:
                    status = b.ask("GET", f"https://{DEMO}/login", cookies={})[0]
                except OSError:
                    status = 0
                now = time.monotonic()
                if status != 200:
                    gone = gone or now
                elif gone:
                    gaps.append(now - gone)
                    gone = None
                time.sleep(0.02)

        def work():
            b = live.Browser(self.port)
            while not done.is_set():
                staff.append(b.ask("GET", f"https://{STAFF}/", cookies={live.SESSION: member.cookies(STAFF)[live.SESSION]})[0])
                time.sleep(0.05)
        threads = [threading.Thread(target=t) for t in (visit, watch, work)]
        for t in threads:
            t.start()
        try:
            r = self.host()
            time.sleep(1)
        finally:
            done.set()
            for t in threads:
                t.join()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        print(f"\n{r.stdout.strip().splitlines()[-1]}; the sign-in page was away for {sum(gaps):.1f} seconds", file=sys.stderr)
        self.assertLess(sum(gaps), 20)
        self.assertIn(200, wrote)
        self.assertEqual(set(staff), {200}, "the standard side was away")
        self.assertEqual(self.standard(), before)
        self.fresh(dataset)
        # The visit has ended, and a new one begins.
        self.assertEqual(visitor.ask("GET", f"https://{CLUB}/")[0], 302)
        self.assertEqual(self.demo_sign_in(live.Browser(self.port))[0], 200)
        self.assertEqual(self.alerts(), [])
        self.open()

    def test_killed_at_every_step(self):
        before = self.standard()
        r = self.host()
        steps = re.findall(r"(?m)^step: (.*)$", r.stdout)
        self.assertEqual((r.returncode, len(steps)), (0, 10), r.stdout + r.stderr)
        # The next run, a deploy and the server's start each finish it.
        ways = [("--locked",), ("--in-deploy",), ("--locked", "--repair")]
        for n, name in enumerate(steps):
            with self.subTest(name):
                self.club("post")
                dataset = self.club()[0]
                r = self.host(kill=name)
                self.assertEqual(r.returncode, 137, r.stdout + r.stderr)
                begun = (self.state / "demo-reset.json").exists()
                self.assertEqual(begun, not name.startswith("prepared"))
                if not begun:  # nothing has changed for anyone
                    self.assertEqual(self.club()[::2], [dataset, "2"])
                    self.open()
                r = self.host(*(ways[n % 3] if begun else ways[0]))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.fresh(dataset)
                self.open()
                self.assertEqual(self.standard(), before)
                self.assertEqual(sh("docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={self.project}",
                                    "--filter", "label=com.docker.compose.oneoff=True").stdout, "")
        self.assertEqual(self.alerts(), [])

    def test_an_image_that_does_not_keep_the_contract(self):
        before, dataset = self.standard(), self.club()[0]
        self.club("post")
        entries, files = self.club()[1], self.files()
        started = self.compose("ps", "-q", "club", "auth-demo")
        for n, (argument, why) in enumerate({
                "-demo-fails": "no room for the fictional data", "-demo-nothing": "wrote no database",
                "-demo-link": "not a file of the app's user", "-demo-open": "did not close the database",
                "-demo-slow": "no answer in"}.items(), 1):
            with self.subTest(argument):
                self.argument(argument)
                r = self.host(seconds="4" if argument == "-demo-slow" else "20")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(why, r.stdout)
                self.assertNotIn("step:", r.stdout)
                self.assertEqual(self.club()[:2], [dataset, entries])
                self.assertEqual(self.files(), files)
                self.assertEqual(len(self.alerts()), n)
        self.assertEqual(self.compose("ps", "-q", "club", "auth-demo"), started)
        self.assertEqual(sh("docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={self.project}-prepare").stdout, "")
        self.open()
        self.assertEqual(self.standard(), before)

    def test_new_data_that_the_app_is_not_healthy_with(self):
        before, dataset = self.standard(), self.club()[0]
        self.argument("-demo-sick")
        for kill in ("", "putting back club"):
            with self.subTest(kill):
                r = self.host(kill=kill, seconds="10")
                if kill:
                    self.assertEqual(r.returncode, 137, r.stdout + r.stderr)
                    r = self.host("--locked", "--repair", seconds="10")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.club()[0], dataset)
                self.assertNotIn("./_demo-bad", " ".join(self.files()))
                self.open()
                self.assertEqual(len(self.alerts()), 2 if kill else 1)
        # Healthy with neither: closed, until a run succeeds.
        self.compose("exec", "-T", "club", "/app", "-break")
        r = self.host(seconds="10")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(self.alerts()[-1].startswith("The demonstration is closed|"), self.alerts())
        self.assertNotEqual(live.Browser(self.port).ask("GET", f"https://{DEMO}/login", cookies={})[0], 200)
        self.assertEqual(self.standard(), before)
        self.argument("-demo-data")
        r = self.host()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.fresh(dataset)
        self.open()

    def test_nothing_happens_in_doubt(self):
        before, dataset = self.standard(), self.club()[0]
        club = self.root / "apps/club/docker-compose.yml"
        texts = {p: p.read_text() for p in (club, self.root / "ansible/inventory.yml", self.root / "apps/club/club.caddy",
                                            self.root / "docker-compose.yml")}
        inventory, snippet, stack = list(texts)[1:]

        def change(path, old, new):
            self.assertIn(old, texts[path])
            path.write_text(texts[path].replace(old, new))
        extra = f"{self.project}-extra"
        other = lambda *mount: sh("docker", "run", "-d", "--name", extra, *mount, "--entrypoint", "/bin/sleep", self.image, "600")
        cases = {
            "no declaration": lambda: change(inventory, "provision_demo_gateway: auth-demo", "x: y"),
            "the standard gateway declared": lambda: change(inventory, "provision_demo_gateway: auth-demo", "provision_demo_gateway: auth"),
            "no marker": lambda: change(snippet, "# scaffold-data-fictional", "# no longer"),
            "no label": lambda: change(club, "vps-scaffold.demo.prepare", "vps-scaffold.other"),
            "the standard app's volume": lambda: change(club, "club_data", "staff_data"),
            "the standard app's volume by name": lambda: change(club, "  club_data:", f"  club_data:\n    name: {self.project}_staff_data"),
            "a volume that its container does not have": lambda: change(club, "club_data", "other_data"),
            "another container with the volume": lambda: other("-v", f"{self.project}_club_data:/data"),
            "a second container of the service": lambda: other(
                "--label", f"com.docker.compose.project={self.project}", "--label", "com.docker.compose.service=club",
                "--label", "com.docker.compose.oneoff=False"),
            "an image that a deploy held back": lambda: change(club, self.image, next(
                l.split()[1] for l in (self.root / "apps/auth/docker-compose.yml").read_text().splitlines() if " image:" in l)),
            "a deploy that did not finish": lambda: (self.state / "journal").write_text("x"),
        }
        for n, (name, make) in enumerate(cases.items(), 1):
            with self.subTest(name):
                make()
                r = self.host()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertNotIn("step:", r.stdout, r.stdout)
                self.assertNotIn("Error:", r.stdout)  # a verdict, not a fault of the script
                self.assertEqual(len(self.alerts()), n)
                for path, text in texts.items():
                    path.write_text(text)
                sh("docker", "rm", "-f", extra, check=False)
                (self.state / "journal").unlink(missing_ok=True)
                self.assertEqual(self.club()[0], dataset)
                self.open()
        self.assertEqual(self.standard(), before)

    def test_a_deploy_that_changes_an_apps_image(self):
        """The new image refuses the data of the old one, and writes its own
        before the deploy reaches the container."""
        new = f"{self.project}-app:next"
        sh("docker", "build", "-q", "-t", new, "-", input=f"FROM {self.image}\nENV APP_VERSION=2\n")
        self.addCleanup(sh, "docker", "image", "rm", "-f", new, check=False)
        coming = self.tmp / "coming"

        def release(club=self.image, staff=self.image, argument="-demo-data"):
            shutil.rmtree(coming, ignore_errors=True)
            shutil.copytree(self.root, coming, symlinks=True)
            for app, image in (("club", club), ("staff", staff)):
                path = coming / f"apps/{app}/docker-compose.yml"
                path.write_text(path.read_text().replace(self.image, image).replace('"-demo-data"', f'"{argument}"'))
        self.assertEqual(self.host().returncode, 0)
        before, dataset, files = self.standard(), self.club()[0], self.files()

        # Nothing to do: the same images, and an image that only the standard side changes.
        for images in ({}, {"staff": new}):
            release(**images)
            r = self.host("--in-deploy", str(coming))
            self.assertEqual((r.returncode, "step:" in r.stdout), (0, False), r.stdout + r.stderr)
            self.assertEqual(self.club()[0], dataset)

        # New data that the running version is not healthy with: it keeps its own.
        release(club=new, argument="-demo-sick")
        r = self.host("--in-deploy", str(coming), seconds="10")
        self.assertEqual((r.returncode, len(self.alerts())), (1, 1), r.stdout + r.stderr)
        self.assertEqual((self.club()[0], self.files()), (dataset, files))
        self.open()

        release(club=new)
        r = self.host("--in-deploy", str(coming))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.fresh(dataset)  # with the version that still runs
        self.open()
        dataset = self.club()[0]
        r = self.host("--in-deploy", str(coming))  # the deploy, tried again
        self.assertNotIn("step:", r.stdout)
        up = lambda folder: sh("docker", "compose", "-p", self.project, "-f", "docker-compose.yml", "-f", "test.yml", "up", "-d",
                               "--no-deps", "club", cwd=folder)
        up(coming)
        self.addCleanup(self.wait)
        self.addCleanup(up, self.root)
        self.wait()
        self.assertEqual(self.club()[0], dataset)
        self.assertEqual(self.standard(), before)

    def test_a_first_start_that_was_killed_halfway(self):
        """The first deploy of an app, whose volume is still empty."""
        volume = f"{self.project}-first"
        self.addCleanup(sh, "docker", "volume", "rm", "-f", volume, check=False)
        app = ["-v", f"{volume}:/data", "--user", "65532:65532", "--entrypoint", "/app", self.image]
        look = lambda: sh("docker", "run", "--rm", "--user", "0:0", "-v", f"{volume}:/data", "--entrypoint", "/bin/ls",
                          self.image, "/data").stdout.split()
        sh("docker", "run", "--rm", "--user", "0:0", "-v", f"{volume}:/data", "--entrypoint", "/bin/chown", self.image,
           "65532:65532", "/data")
        sh("docker", "run", "--rm", *app, "-first-start-killed")
        left = look()
        self.assertIn("app.db.new", left)
        self.assertNotIn("app.db", left)
        started = sh("docker", "run", "-d", *app).stdout.strip()
        self.addCleanup(sh, "docker", "rm", "-f", started, check=False)
        for _ in range(50):
            if sh("docker", "exec", started, "/app", "-healthcheck", check=False).returncode == 0:
                break
            time.sleep(0.2)
        else:
            self.fail(sh("docker", "logs", started, check=False).stderr)
        self.assertEqual(look(), ["app.db"])

    def test_the_volumes_for_the_backup(self):
        """backup.sh asks for them by their label."""
        out = sh("docker", "volume", "ls", "-q", "--filter", "label=vps-scaffold.side=demonstration").stdout.split()
        self.assertEqual([v for v in out if v.startswith(self.project)], [f"{self.project}_auth_demo_data", f"{self.project}_club_data"])


if __name__ == "__main__":
    unittest.main()
