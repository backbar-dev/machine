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
PRECHECK = SCRIPT.with_name("vps-deploy-precheck")
CLUB, STAFF, DEMO, AUTH = live.CLUB, live.STAFF, live.DEMO, live.AUTH
VOLUMES = "/var/lib/docker/volumes"
NOW, TIMER = ("--locked",), ("--locked", "--scheduled")  # an administrator's reset, and the timer's
KILLED = (137, 247)  # itself, or the run inside it
EVERYTHING = ["auth-demo", "club", "club-uid-init"]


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
        self.sent = 0
        self.argument("-demo-data")
        self.reset_was(0)

    # --- the server

    def argument(self, value):
        path = self.root / "apps/club/docker-compose.yml"
        path.write_text(re.sub(r'(demo\.prepare: )".*"', rf'\1"{value}"', path.read_text()))

    def host(self, *args, kill="", seconds="20", inside=None, given=None, **settings):
        """vps-demo-reset, as root of the machine that Docker runs on."""
        words = ["docker", "run", "--rm", "-i", "--init", "--user", "0:0", "--network", "none",
                 "--entrypoint", inside[0] if inside else "/host.py"]
        for a, b in (("/var/run/docker.sock", "/var/run/docker.sock"), (VOLUMES, VOLUMES), (self.tmp, self.tmp),
                     (FILES / "host.py", "/host.py:ro"), (SCRIPT, "/vps-demo-reset:ro")):
            words += ["-v", f"{a}:{b}"]
        for k, v in dict(COMPOSE_PROJECT_NAME=self.project, COMPOSE_FILE="docker-compose.yml:test.yml", RELEASE=self.root,
                         SCRIPT="/vps-demo-reset", HOST_STATE=self.state, KILL=kill, SECONDS_EACH=seconds, **settings).items():
            words += ["-e", f"{k}={v}"]
        return sh(*words, self.image, *(inside[1:] if inside else args or NOW), check=False, input=given or "")

    def reset_was(self, seconds_ago, scheduled=3600):
        """The last successful reset, and the last scheduled time."""
        now = time.time()
        (self.state / "times").write_text(time.strftime("%H:%M\n", time.gmtime(now - scheduled)))
        self.record(new={"at": now - seconds_ago, "refused": {}})

    def record(self, new=None, **changes):
        path = self.state / "demo-reset.json"
        record = new or json.loads(path.read_text())
        if new or changes:
            record.update(changes)
            # Replaced, not written to: on Linux the reset's file is root's.
            path.with_suffix(".test").write_text(json.dumps(record))
            path.with_suffix(".test").replace(path)
        return record

    def hold(self, *refused):
        """What a deploy of the live release would leave as it is."""
        services = json.loads(self.compose("config", "--format", "json"))["services"]
        r = self.host("--hold", *refused, given=json.dumps(services))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.split()

    def deploy(self, held):
        """What a deploy starts: every service that is not held."""
        services = [s for s in self.compose("config", "--services").split() if s not in held]
        self.compose("up", "-d", "--no-deps", *services)

    def alerts(self):
        """Those since the test last set self.sent."""
        path = self.state / "alerts"
        return (path.read_text().splitlines() if path.exists() else [])[self.sent:]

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

    def running(self):
        out = sh("docker", "ps", "--filter", f"label=com.docker.compose.project={self.project}", "--filter",
                 "label=com.docker.compose.oneoff=False", "--format", '{{.Label "com.docker.compose.service"}}').stdout.split()
        return sorted({"auth-demo", "club"} & set(out))

    def open(self):
        self.assertFalse(self.record().get("closed"))
        b = live.Browser(self.port)
        self.assertEqual(b.ask("GET", f"https://{DEMO}/login", cookies={})[0], 200)

    def closed(self):
        """Closed for visitors, and nothing but a successful reset opens it."""
        self.assertTrue(self.record()["closed"])
        self.assertEqual(self.running(), [])
        for host in (DEMO, CLUB):
            answer = live.Browser(self.port).ask("GET", f"https://{host}/", cookies={})
            self.assertEqual(answer[0], 503)
            self.assertIn("This site is being updated", str(answer))
        for name in ("auth-demo", "club"):  # not with the server either
            self.assertEqual(sh("docker", "inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}",
                                self.compose("ps", "-aq", name)).stdout.strip(), "no")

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
            self.reset_was(9999)
            r = self.host(*TIMER)
            time.sleep(1)
        finally:
            done.set()
            for t in threads:
                t.join()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        print(f"\n{re.search("the demonstration was away.*", r.stdout)[0]}; the sign-in page was away for {sum(gaps):.1f} seconds", file=sys.stderr)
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
        self.reset_was(9999)
        r = self.host(*TIMER)
        steps = re.findall(r"(?m)^step: (.*)$", r.stdout)
        self.assertEqual((r.returncode, len(steps)), (0, 9), r.stdout + r.stderr)
        for name in steps:
            with self.subTest(name):
                self.club("post")
                dataset = self.club()[0]
                self.reset_was(9999)
                r = self.host(*TIMER, kill=name)
                self.assertEqual(r.returncode, 137, r.stdout + r.stderr)
                if name.startswith("prepared"):  # nothing has changed for anyone
                    self.assertEqual(self.club()[::2], [dataset, "2"])
                    self.open()
                elif name != "closing":  # a deploy now, before the next run
                    self.assertNotIn("auth-demo", self.running())
                    if name != "open":
                        held = self.hold()
                        self.assertEqual(held, EVERYTHING)
                        self.deploy(held)
                        self.assertNotIn("auth-demo", self.running())
                r = self.host(*TIMER)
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
                self.reset_was(0)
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

    def test_a_scheduled_reset_that_cannot_be_prepared(self):
        """Tried three times while visitors are there, then closed, then tried every hour."""
        before, dataset = self.standard(), self.club()[0]
        self.argument("-demo-fails")
        self.reset_was(9999, scheduled=60)
        for attempt in (1, 2):
            r = self.host("--scheduled")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual((self.record()["tries"], self.alerts()), (attempt, []))
            self.assertLess(self.record()["next"] - time.time(), 600)
            self.open()
            self.assertEqual(self.host("--scheduled").stdout, "")  # not yet
            self.assertEqual(self.hold(), EVERYTHING)
            self.assertEqual(self.running(), ["auth-demo", "club"])
            self.record(next=0)
        # Killed between the decision to close and the stop: the next run stops them.
        r = self.host("--scheduled", kill="giving up")
        self.assertIn(r.returncode, KILLED, r.stdout + r.stderr)
        self.assertEqual(self.running(), ["auth-demo", "club"])
        self.host("--scheduled")
        self.closed()
        self.record(next=0)
        for _ in range(2):  # hourly, with one alert
            r = self.host("--scheduled")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.closed()
            self.assertEqual(self.files(), [])  # the old data has made room for the new
            self.assertEqual(len(self.alerts()), 1)
            self.assertTrue(self.alerts()[0].startswith("The demonstration is closed|"))
            self.assertGreater(self.record()["next"] - time.time(), 3000)
            self.assertEqual(self.host("--scheduled").stdout, "")
            self.record(next=0)
        # A deploy goes on without them, and does not open them.
        held = self.hold()
        self.assertEqual(held, EVERYTHING)
        self.deploy(held)
        self.closed()
        self.assertEqual(self.standard(), before)
        self.argument("-demo-data")
        r = self.host("--scheduled")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.fresh(dataset)
        self.open()
        self.assertEqual(self.hold(), [])
        self.assertEqual(self.standard(), before)

    def test_the_server_was_off_at_the_scheduled_time(self):
        before, dataset = self.standard(), self.club()[0]
        for overdue in (False, True):
            with self.subTest(overdue=overdue):
                self.compose("stop", "-t", "3", "auth-demo", "club")  # Docker starts neither again
                self.reset_was(9999 if overdue else 0)
                if overdue:
                    held = self.hold()  # a deploy that comes first
                    self.assertEqual(held, EVERYTHING)
                    self.deploy(held)
                    self.closed()
                    self.argument("-demo-fails")
                    self.host("--scheduled")
                    self.closed()
                    self.argument("-demo-data")
                    self.record(next=0)
                r = self.host("--scheduled")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.wait_for_the_gateway()
                self.open()
                if not overdue:
                    self.assertEqual(self.club()[0], dataset)
        self.fresh(dataset)
        self.assertEqual(self.standard(), before)

    def wait_for_the_gateway(self):
        for _ in range(60):
            if live.Browser(self.port).ask("GET", f"https://{DEMO}/login", cookies={})[0] == 200:
                return
            time.sleep(0.5)

    def test_another_job_holds_the_lock(self):
        before, dataset = self.standard(), self.club()[0]
        self.reset_was(9999, scheduled=60)
        self.host("--scheduled", BUSY="backup")
        self.assertEqual(self.record()["tries"], 1)
        self.open()
        # Past the half hour: a deploy that may be starting them is not disturbed, a backup does not matter.
        self.reset_was(9999, scheduled=2400)
        self.host("--scheduled", BUSY="deploy")
        self.assertEqual((self.running(), self.alerts()), (["auth-demo", "club"], []))
        for _ in range(2):  # five minutes later, and again, because only the lock was busy
            self.host("--scheduled", BUSY="backup")
            self.closed()
            self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(self.host("--scheduled").returncode, 0)
        self.fresh(dataset)
        self.open()
        self.assertEqual(self.standard(), before)

    def test_new_data_that_the_app_is_not_healthy_with(self):
        before, dataset, files = self.standard(), self.club()[0], self.files()
        self.argument("-demo-sick")
        # An administrator's early reset goes back.
        r = self.host(seconds="8")
        self.assertEqual((r.returncode, len(self.alerts())), (1, 1), r.stdout + r.stderr)
        self.assertEqual((self.club()[0], self.files()), (dataset, files))
        self.open()
        # Killed on the way back: closed, and then new data.
        self.reset_was(0)
        self.assertEqual(self.host(kill="putting back club", seconds="8").returncode, 137)
        self.assertNotIn("auth-demo", self.running())
        self.argument("-demo-data")
        self.assertEqual(self.host(*TIMER).returncode, 0)
        self.fresh(dataset)
        dataset = self.club()[0]
        # A scheduled one never does, nor an administrator's that is overdue.
        self.argument("-demo-sick")
        for n, way in enumerate((TIMER, NOW)):
            with self.subTest(way):
                self.sent += len(self.alerts())
                self.reset_was(9999, scheduled=60)
                for _ in range(2):
                    r = self.host(*way, seconds="8")
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.closed()
                    self.assertEqual(self.files(), ["./_data/app.db"])  # the old data is gone
                    self.assertEqual(len(self.alerts()), 1)
                    self.record(next=0)
        self.argument("-demo-data")
        self.assertEqual(self.host(*TIMER).returncode, 0)
        self.fresh(dataset)
        self.open()
        self.assertEqual(self.standard(), before)

    def test_sessions_that_may_not_have_ended(self):
        before, dataset = self.standard(), self.club()[0]
        for way, last in ((NOW, 0), (TIMER, 9999)):
            with self.subTest(way):
                self.sent += len(self.alerts())
                self.reset_was(last)
                r = self.host(*way, MARKING_FAILS="1")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("could not end the old sessions: the sessions are still there", r.stdout)
                self.closed()
                self.assertEqual(self.hold(), EVERYTHING)
                self.assertEqual(len(self.alerts()), 1)
                self.record(next=0)
                self.assertEqual(self.host(*TIMER).returncode, 0)
                self.fresh(dataset)
                self.open()
        self.assertEqual(self.standard(), before)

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
        other_image = next(l.split()[1] for l in (self.root / "apps/auth/docker-compose.yml").read_text().splitlines() if " image:" in l)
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
            "an image that a deploy held back": lambda: (change(club, self.image, other_image), self.hold("club")),
            "a deploy that did not finish": lambda: (self.state / "journal").write_text("x"),
        }
        for n, (name, make) in enumerate(cases.items(), 1):
            with self.subTest(name):
                self.reset_was(0)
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
        # When a reset is overdue, doubt closes the demonstration, and only that.
        cases["no declaration"]()
        self.reset_was(9999)
        self.assertEqual(self.host(*TIMER).returncode, 1)
        self.closed()
        inventory.write_text(texts[inventory])
        self.assertEqual(self.standard(), before)
        self.record(next=0)
        self.assertEqual(self.host(*TIMER).returncode, 0)
        self.fresh(dataset)
        self.open()
        self.assertEqual(self.standard(), before)

    def test_a_deploy_that_changes_an_apps_image(self):
        """The new image refuses the data of the old one. The deploy leaves the
        app to the reset, which follows it."""
        new = f"{self.project}-app:next"
        sh("docker", "build", "-q", "-t", new, "-", input=f"FROM {self.image}\nENV APP_VERSION=2\n")
        self.addCleanup(sh, "docker", "image", "rm", "-f", new, check=False)
        path = {app: self.root / f"apps/{app}/docker-compose.yml" for app in ("club", "staff")}
        text = {app: p.read_text() for app, p in path.items()}

        def release(club=self.image, staff=self.image):
            for app, image in (("club", club), ("staff", staff)):
                path[app].write_text(text[app].replace(self.image, image))

        def runs():
            return sh("docker", "inspect", "-f", "{{.Config.Image}}", self.compose("ps", "-aq", "club")).stdout.strip()
        before, dataset = self.standard(), self.club()[0]
        self.assertEqual(self.hold(), [])
        release(staff=new)  # the standard side's update is nothing to the reset
        self.assertEqual(self.hold(), [])
        self.assertFalse((self.state / "systemctl").exists())
        for kill in ("", "containers replaced"):
            with self.subTest(kill):
                release(club=new)
                held = self.hold()
                self.assertEqual(held, ["club", "club-uid-init"])
                self.assertIn("start --no-block vps-demo-reset.service", (self.state / "systemctl").read_text())
                self.deploy(held)
                self.open()  # with the earlier version, until the reset
                self.assertEqual((runs(), self.club()[0]), (self.image, dataset))
                r = self.host("--scheduled", kill=kill)
                if kill:
                    self.assertIn(r.returncode, KILLED, r.stdout + r.stderr)
                    self.assertNotIn("auth-demo", self.running())
                    r = self.host("--scheduled")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(runs(), new)
                self.fresh(dataset)
                self.open()
                self.assertEqual(self.hold(), [])
                release()  # and back, as a rollback does
                self.deploy(self.hold())
                self.assertEqual(self.host("--scheduled").returncode, 0)
                self.assertEqual(runs(), self.image)
                self.open()
                dataset = self.club()[0]
        self.assertEqual(self.standard(), before)

    def test_what_a_deploy_finds_missing_or_started(self):
        """An app's container is gone, as after its removal from the release
        and its return. Its volume still has the old entries, so the deploy
        leaves the app to the reset, which pulls a missing image first."""
        new = f"{self.project}-app:gone"
        self.addCleanup(sh, "docker", "image", "rm", "-f", new, check=False)
        path = self.root / "apps/club/docker-compose.yml"
        text = path.read_text()
        self.addCleanup(path.write_text, text)
        before, dataset = self.standard(), self.club()[0]
        self.club("post")
        self.compose("rm", "-sf", "club")
        held = self.hold()
        self.assertEqual(held, EVERYTHING)
        self.deploy(held)
        self.assertEqual((self.running(), self.record()["closed"]), ([], True))
        path.write_text(text.replace(self.image, new))
        (self.state / "order").unlink(missing_ok=True)
        r = self.host("--scheduled", PULLED=f"{self.image} {new}")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.state / "order").read_text().split(), ["locked", "free", "pull", "locked", "free"])
        self.fresh(dataset)
        self.open()
        # The recovery of an interrupted deploy started one while it is closed.
        self.record(closed=True)
        self.assertEqual(self.hold(), EVERYTHING)
        self.closed()
        path.write_text(text)
        self.assertEqual(self.host("--scheduled").returncode, 0)
        self.open()
        self.assertEqual(self.standard(), before)

    def test_an_app_that_a_deploy_refused_and_that_never_ran(self):
        """The reset goes on without it. Once a deploy accepts the app, it
        starts with new data, whatever its volume held."""
        before, dataset = self.standard(), self.club()[0]
        self.club("post")
        self.compose("rm", "-sf", "club")
        self.assertEqual(self.hold("club"), [])
        for scheduled in ((), ("--scheduled",)):
            self.reset_was(9999)
            self.record(refused={"club": self.image}, renew=bool(scheduled))
            r = self.host(*scheduled)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("club is left out", r.stdout)
            self.assertEqual((self.running(), self.compose("ps", "-aq", "club")), (["auth-demo"], ""))
            self.open()
        held = self.hold()
        self.assertEqual(held, EVERYTHING)
        self.deploy(held)
        self.assertEqual(self.host("--scheduled").returncode, 0)
        self.fresh(dataset)
        self.open()
        self.assertEqual(self.standard(), before)

    def without_reset(self, *refused):
        """What a deploy leaves as it is while the server has no reset yet."""
        r = sh(sys.executable, "-I", PRECHECK, "--commit", "c", *(a for app in refused for a in ("--skip", app)), cwd=self.root,
               env={**os.environ, "COMPOSE_PROJECT_NAME": self.project, "COMPOSE_FILE": "docker-compose.yml:test.yml",
                    "VPS_DEPLOY_PRECHECK_NOTIFY": "", "VPS_DEPLOY_PRECHECK_DEMO": str(self.state / "none"),
                    "VPS_DEPLOY_PRECHECK_RECORD": str(self.state / "prechecks.jsonl"),
                    "VPS_DEPLOY_PRECHECK_DEMO_LOCK": str(self.state / "check.lock")})
        self.assertIn("is not installed", r.stderr)
        self.assertEqual(r.stdout.split(), [])

    def test_an_app_that_a_deploy_refused_before_the_reset_was_installed(self):
        before, dataset = self.standard(), self.club()[0]
        record = self.state / "demo-reset.json"

        def refused_at_first():
            self.compose("rm", "-sf", "club")
            record.unlink()
            self.without_reset("club")
        refused_at_first()
        r = self.host("--scheduled")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.running(), self.compose("ps", "-aq", "club")), (["auth-demo"], ""))
        self.open()
        held = self.hold()  # a deploy accepts it
        self.assertEqual(held, EVERYTHING)
        self.deploy(held)
        self.assertEqual(self.host("--scheduled").returncode, 0)
        self.fresh(dataset)
        self.open()
        # Accepted while the reset is still missing.
        refused_at_first()
        self.without_reset()
        self.deploy(["club-uid-init"])
        self.wait()
        self.assertEqual(self.host("--scheduled").returncode, 0)
        self.assertEqual(self.running(), ["auth-demo", "club"])
        self.open()
        # The record was lost: the app stays off until a deploy settles it.
        refused_at_first()
        record.unlink()
        r = self.host("--scheduled")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("it is not known whether a deploy refused it", r.stdout)
        self.assertEqual(self.compose("ps", "-aq", "club"), "")
        self.deploy(self.hold())
        self.assertEqual(self.host("--scheduled").returncode, 0)
        self.assertEqual(self.running(), ["auth-demo", "club"])
        self.open()
        self.assertEqual(self.standard(), before)

    def test_a_deploy_that_refuses_an_app_during_an_alert(self):
        """The alert's own change of the record keeps what the deploy wrote."""
        before = self.standard()
        self.compose("rm", "-sf", "club")
        self.reset_was(9999, scheduled=2400)
        self.record(tried=time.time() - 600, tries=4, next=0)
        alerting = threading.Thread(target=lambda: self.host("--scheduled", BUSY="deploy", SLOW="12"))
        alerting.start()
        while alerting.is_alive() and not (self.state / "alerting").exists():
            time.sleep(0.1)
        self.assertEqual(self.hold("club"), EVERYTHING)
        self.assertEqual(self.alerts(), [])  # it is still being sent
        alerting.join()
        self.assertEqual(len(self.alerts()), 1)
        record = self.record()
        self.assertEqual((record["refused"], record["renew"], record["told"]), ({"club": self.image}, True, "open"))
        r = self.host("--scheduled")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.running(), self.compose("ps", "-aq", "club")), (["auth-demo"], ""))
        self.deploy(self.hold())
        self.assertEqual(self.host("--scheduled").returncode, 0)
        self.assertEqual(self.running(), ["auth-demo", "club"])
        self.open()
        self.assertEqual(self.standard(), before)

    def test_an_app_that_fills_what_it_can(self):
        """Folders as deep as AppArmor lets a container go, and output without end."""
        before, dataset = self.standard(), self.club()[0]
        self.compose("exec", "-T", "club", "/usr/bin/python3", "-c", "import os\nos.chdir('/data')\n"
                     "for _ in range(1500):\n os.mkdir('d', 0o700); os.chdir('d')\nos.symlink('/', 'x')")
        self.argument("-demo-loud")
        self.reset_was(9999, scheduled=60)
        r = self.host("--scheduled", seconds="5")
        self.assertIn("no answer in", r.stdout)
        self.assertLess(len(r.stdout), 5000)
        self.argument("-demo-data")
        self.record(next=0)
        r = self.host("--scheduled")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.fresh(dataset)
        self.open()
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
