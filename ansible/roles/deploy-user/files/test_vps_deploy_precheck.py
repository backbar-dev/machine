#!/usr/bin/env python3
"""Tests of vps-deploy-precheck, the pre-deploy check runner (docs/04).

Runs anywhere with python3, no root, no docker and no network:
    python3 ansible/roles/deploy-user/files/test_vps_deploy_precheck.py

docker is a stub that answers from files in a scenario directory: the
resolved compose configuration, each service's containers, config hash and
running state, and what each check prints and returns. The notifier is a stub
that records the alert. Each test sets up a stack and checks which services
are held back, what is recorded and what the alert says.
"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "vps-deploy-precheck")

# Stand-ins for secret values, built at run time so that no secret scanner
# reads them as keys: a long token and a short value under a secret-looking name.
FAKE_KEY = "fake" + "x" * 36
SHORT_VALUE = "not" + "-a-" + "secret"
FAKE_COMMIT = "c0" + "ffee" * 3  # a made-up commit id, built at run time

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys, time
d = os.environ["FAKE"]
a = sys.argv[1:]
with open(os.path.join(d, "docker.log"), "a") as f:
    f.write(" ".join(a) + "\n")
def read(name, default=""):
    p = os.path.join(d, name)
    return open(p).read() if os.path.exists(p) else default
if a[:4] == ["compose", "config", "--format", "json"]:
    if os.path.exists(os.path.join(d, "config-broken")):
        sys.exit(1)
    sys.stdout.write(read("config.json")); sys.exit(0)
if a[:3] == ["compose", "config", "--hash"]:
    h = read("hash-" + a[3]).strip()
    if h: print(a[3] + " " + h)
    sys.exit(0)
if a[:4] == ["compose", "ps", "-a", "-q"]:
    sys.stdout.write(read("ps-" + a[4])); sys.exit(0)
if a[:2] == ["image", "inspect"]:
    print(read("image-id", "sha256:new").strip()); sys.exit(0)
if a[0] == "inspect":
    sys.stdout.write(read("inspect-" + a[-1], "")); sys.exit(0 if os.path.exists(os.path.join(d, "inspect-" + a[-1])) else 1)
if a[:2] == ["compose", "run"]:
    svc = a[a.index("--name") + 2]
    spec = json.loads(read("run-" + svc, '{"rc": 0, "out": "configuration OK"}'))
    if spec.get("sleep"):
        time.sleep(spec["sleep"])
    sys.stdout.write(spec.get("out", "") + "\n")
    sys.exit(spec.get("rc", 0))
sys.exit(0)
'''

FAKE_NOTIFY = r'''#!/bin/sh
printf 'TITLE %s\n%s\nPRIORITY %s %s\n' "$1" "$2" "$3" "$4" >>"$FAKE/notify.log"
'''


def slurp(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def service(image="ghcr.io/x/app@sha256:aa", labels=None, env=None):
    s = {"image": image}
    if labels is not None:
        s["labels"] = labels
    if env is not None:
        s["environment"] = env
    return s


class PrecheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.fake = os.path.join(self.dir, "fake")
        self.stack = os.path.join(self.dir, "stack")
        os.makedirs(self.fake)
        os.makedirs(self.stack)
        for name, body in (("docker", FAKE_DOCKER), ("notify", FAKE_NOTIFY)):
            p = os.path.join(self.fake, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, stat.S_IRWXU)
        self.record = os.path.join(self.dir, "state", "prechecks.jsonl")

    def tearDown(self):
        shutil.rmtree(self.dir)

    # --- scenario helpers -------------------------------------------------
    def app(self, name, compose):
        d = os.path.join(self.stack, "apps", name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "docker-compose.yml"), "w") as f:
            f.write(textwrap.dedent(compose))

    def config(self, services):
        self.write("config.json", json.dumps({"name": "deploy", "services": services}))

    def write(self, name, text):
        with open(os.path.join(self.fake, name), "w") as f:
            f.write(text)

    def running(self, svc, hash_="h1", image="sha256:new", live_hash=None, state="true"):
        """A container of svc exists; by default compose would leave it alone."""
        cid = "c-" + svc
        self.write("ps-" + svc, cid + "\n")
        self.write("hash-" + svc, hash_ + "\n")
        self.write("inspect-" + cid, f"{state} {image} {live_hash or hash_}\n")

    def check(self, svc, rc=0, out="configuration OK", sleep=0):
        self.write("run-" + svc, json.dumps({"rc": rc, "out": out, "sleep": sleep}))

    def run_helper(self, *args, timeout="60"):
        env = dict(os.environ, FAKE=self.fake,
                   VPS_DEPLOY_PRECHECK_DOCKER=os.path.join(self.fake, "docker"),
                   VPS_DEPLOY_PRECHECK_NOTIFY=os.path.join(self.fake, "notify"),
                   VPS_DEPLOY_PRECHECK_RECORD=self.record,
                   VPS_DEPLOY_PRECHECK_DEMO_LOCK=os.path.join(self.fake, "demo.lock"),
                   VPS_DEPLOY_PRECHECK_DEMO=os.path.join(self.fake, "demo-reset"),
                   VPS_DEPLOY_PRECHECK_TIMEOUT=timeout)
        r = subprocess.run(["python3", HELPER, "--commit", FAKE_COMMIT, *args],
                           cwd=self.stack, env=env, capture_output=True, text=True, timeout=60)
        self.stderr = r.stderr
        return r.returncode, [l for l in r.stdout.splitlines() if l]

    def docker_log(self):
        p = os.path.join(self.fake, "docker.log")
        return slurp(p) if os.path.exists(p) else ""

    def notify_log(self):
        p = os.path.join(self.fake, "notify.log")
        return slurp(p) if os.path.exists(p) else ""

    def records(self):
        if not os.path.exists(self.record):
            return []
        return [json.loads(l) for l in slurp(self.record).splitlines() if l]

    def gateway_stack(self):
        self.app("auth", """
            services:
              auth:
                image: ghcr.io/backbar-dev/interlock@sha256:aa
                labels:
                  vps-scaffold.deploy.precheck: "-check-config"
            volumes:
              auth_data:
            """)
        self.app("planka", """
            services:
              planka:
                image: planka
              planka-db:
                image: postgres
            """)
        self.config({
            "auth": service("ghcr.io/backbar-dev/interlock@sha256:aa",
                            {"vps-scaffold.deploy.precheck": "-check-config"},
                            {"RATELIMIT_PER_EMAIL_CEILING": "6/h",
                             "AUTH_SIGNING_KEY": FAKE_KEY,
                             "SMTP_AUTH_VALUE": SHORT_VALUE, "DOMAIN": "example.org"}),
            "planka": service("planka"),
            "planka-db": service("postgres"),
            "caddy": service("caddy"),
        })

    # --- tests --------------------------------------------------------------
    def test_restore_runs_only_database_checks_before_loading_files(self):
        self.app("club", "services:\n  club: {}\n  club--db: {}\n  club-uid-init: {}\n")
        services = {key: service(labels={"vps-scaffold.deploy.precheck": "-check-config"})
                    for key in ("club", "club--db")}
        services["club-uid-init"] = service(labels={"vps-scaffold.app": "club",
                                                    "vps-scaffold.audit": "init-volume-owner"})
        services["club--db"]["depends_on"] = {"club-uid-init": {}}
        self.config(services)
        args = ("--restore-database", "club--db", "--all-due")
        self.assertEqual(self.run_helper(*args), (0, []), self.stderr)
        self.assertIn(" club--db -check-config", self.docker_log())
        self.assertNotIn(" club -check-config", self.docker_log())
        services["club--db"]["depends_on"]["club"] = {}
        self.config(services)
        self.assertNotEqual(self.run_helper(*args)[0], 0)

    def test_no_label_runs_nothing(self):
        self.config({"web": service(), "caddy": service("caddy")})
        rc, held = self.run_helper()
        self.assertEqual((rc, held), (0, []))
        self.assertNotIn("compose run", self.docker_log())
        self.assertEqual(self.records(), [])
        self.assertEqual(self.notify_log(), "")

    def test_passing_check_holds_nothing(self):
        self.gateway_stack()
        self.check("auth", 0, "configuration OK")
        rc, held = self.run_helper()
        self.assertEqual((rc, held), (0, []))
        self.assertIn("compose run --rm --no-deps -T --name deploy-precheck-auth auth -check-config", self.docker_log())
        self.assertEqual([r["result"] for r in self.records()], ["passed"])
        self.assertEqual(self.notify_log(), "")

    def test_failing_check_holds_the_app_and_alerts_once(self):
        self.gateway_stack()
        self.check("auth", 1, "config: RATELIMIT_PER_EMAIL_CEILING: \"6/h\" is not <n>/<window> "
                              f"(SMTP_AUTH_VALUE={SHORT_VALUE}, key {FAKE_KEY})")
        rc, held = self.run_helper()
        self.assertEqual(rc, 0)
        self.assertEqual(held, ["auth"])
        alert = self.notify_log()
        self.assertEqual(alert.count("TITLE "), 1)
        self.assertIn("TITLE Deploy of " + FAKE_COMMIT[:7] + ": auth held back by its pre-deploy check", alert)
        self.assertIn('"6/h"', alert, "the value at fault must reach the alert")
        self.assertNotIn(SHORT_VALUE, alert)
        self.assertNotIn(FAKE_KEY, alert)
        self.assertIn("[redacted]", alert)
        self.assertIn("still serving", alert)
        self.assertIn("PRIORITY high warning", alert)
        rec = self.records()
        self.assertEqual(len(rec), 1)
        self.assertEqual((rec[0]["result"], rec[0]["exit"], rec[0]["app"], rec[0]["commit"]),
                         ("held", 1, "auth", FAKE_COMMIT))
        self.assertNotIn(SHORT_VALUE, json.dumps(rec))
        self.assertEqual(oct(os.stat(self.record).st_mode & 0o777), "0o600")

    def test_every_service_of_a_held_app_is_held(self):
        self.app("enquiries", """
            services:
              web:
                image: enquiries
                labels:
                  vps-scaffold.deploy.precheck: "manage.py check --deploy"
              worker:
                image: enquiries
            """)
        self.app("other", """
            services:
                other:
                    image: other
            """)
        self.config({
            "web": service("enquiries", {"vps-scaffold.deploy.precheck": "manage.py check --deploy"}),
            "worker": service("enquiries"),
            "other": service("other"),
        })
        self.check("web", 2, "SystemCheckError")
        rc, held = self.run_helper()
        self.assertEqual(held, ["web", "worker"])
        self.assertIn("web manage.py check --deploy", self.docker_log())

    def test_a_check_not_due_is_not_run(self):
        self.gateway_stack()
        self.running("auth")
        self.check("auth", 1, "would fail")
        rc, held = self.run_helper()
        self.assertEqual((rc, held), (0, []))
        self.assertNotIn("compose run", self.docker_log())
        self.assertEqual([r["result"] for r in self.records()], ["not-due"])

    def test_due_when_anything_differs(self):
        cases = {
            "definition": dict(live_hash="h0"),
            "image": dict(image="sha256:old"),
            "stopped": dict(state="false"),
        }
        for why, kw in cases.items():
            with self.subTest(why=why):
                for f in os.listdir(self.fake):
                    if f.endswith(".log"):
                        os.remove(os.path.join(self.fake, f))
                self.gateway_stack()
                self.running("auth", **kw)
                self.check("auth", 1, "bad")
                rc, held = self.run_helper()
                self.assertEqual(held, ["auth"], why)

    def test_force_and_first_switch_make_it_due(self):
        self.gateway_stack()
        self.running("auth")
        self.check("auth", 1, "bad")
        self.assertEqual(self.run_helper("--force", "auth")[1], ["auth"])
        self.assertEqual(self.run_helper("--all-due")[1], ["auth"])

    def test_a_skipped_service_is_never_checked(self):
        # A service the deploy already holds back (its image's declaration
        # was refused) must not have its new image started for the check,
        # even when the check would be due for every reason at once.
        self.gateway_stack()
        self.check("auth", 1, "bad")
        rc, held = self.run_helper("--skip", "auth", "--force", "auth", "--all-due")
        self.assertEqual((rc, held), (0, []))
        self.assertNotIn("compose run", self.docker_log())
        self.assertIn("auth: already held back by the deploy; its check was not run.", self.stderr)
        self.assertEqual([r["result"] for r in self.records()], ["skipped-held"])
        self.assertEqual(self.notify_log(), "")

    def test_changed_network_is_not_checked_and_not_held(self):
        self.gateway_stack()
        self.check("auth", 1, "bad")
        rc, held = self.run_helper("--network-changed", "auth")
        self.assertEqual(held, [])
        self.assertNotIn("compose run", self.docker_log())
        self.assertIn("network whose definition changed", self.stderr)
        self.assertEqual([r["result"] for r in self.records()], ["unchecked-network"])

    def test_timeout_holds_and_says_so(self):
        self.gateway_stack()
        self.check("auth", 0, "", sleep=5)
        rc, held = self.run_helper(timeout="1")
        self.assertEqual(held, ["auth"])
        self.assertIn("did not finish within 1 seconds", self.notify_log())
        self.assertEqual(self.records()[0]["exit"], 124)
        self.assertGreaterEqual(self.docker_log().count("rm -f deploy-precheck-auth"), 2)

    def test_a_malformed_label_holds_the_app(self):
        for value in ("", "-check-config; rm -rf /", "$(id)"):
            with self.subTest(value=value):
                self.config({"auth": service(labels={"vps-scaffold.deploy.precheck": value})})
                rc, held = self.run_helper()
                self.assertEqual(held, ["auth"])
                self.assertNotIn("compose run", self.docker_log())

    def test_an_image_older_than_its_check_goes_ahead_unchecked(self):
        self.gateway_stack()
        self.check("auth", 2, "flag provided but not defined: -check-config\nUsage of /app:\n  -healthcheck")
        rc, held = self.run_helper()
        self.assertEqual(held, [])
        self.assertIn("predates its check", self.stderr)
        self.assertEqual([r["result"] for r in self.records()], ["unsupported"])
        self.assertEqual(self.notify_log(), "")
        # Any other exit status 2 is a failed check.
        self.check("auth", 2, "flag provided but not defined: -other")
        self.assertEqual(self.run_helper()[1], ["auth"])

    def test_unreadable_configuration_exits_1(self):
        self.write("config-broken", "")
        rc, held = self.run_helper()
        self.assertEqual(rc, 1)
        self.assertIn("could not be read", self.stderr)

    def test_compose_progress_lines_are_dropped(self):
        self.gateway_stack()
        self.check("auth", 1, " Container deploy-precheck-auth  Creating\n Container deploy-precheck-auth  Created\nconfig: bad value")
        self.run_helper()
        alert = self.notify_log()
        self.assertIn("config: bad value", alert)
        self.assertNotIn("Creating", alert)

    def test_record_is_bounded(self):
        self.gateway_stack()
        os.makedirs(os.path.dirname(self.record), exist_ok=True)
        with open(self.record, "w") as f:
            for i in range(600):
                f.write(json.dumps({"n": i}) + "\n")
        self.run_helper()
        lines = slurp(self.record).splitlines()
        self.assertEqual(len(lines), 500)
        self.assertEqual(json.loads(lines[-1])["result"], "passed")


    # --- settings a copy's backbar.yaml requires (card TREU0) -----------
    CANARY = "canary-" + "7f3a" * 6  # a secret's value, built at run time

    def press_copy(self, name="press", env=None, label=False):
        """A copy declared in backbar.yaml: a web service and a print worker
        on the same image, as in the 2026-12-19 evidence."""
        self.app(name, f"""
            services:
              {name}:
                image: ghcr.io/x/{name}@sha256:aa
              {name}--worker:
                image: ghcr.io/x/{name}@sha256:aa
            """)
        with open(os.path.join(self.stack, "apps", name, "backbar.yaml"), "w") as f:
            f.write(textwrap.dedent("""
                site: {}
                settings:
                  - name: REPORT_FOOTER
                    secret: false
                    required: true
                  - name: PRINT_QUEUE
                    secret: false
                    required: true
                    default: "queue:6379"
                  - name: PAPER_SIZE
                    secret: false
                    required: false
                  - name: PRINTER_TOKEN
                    secret: true
                    required: true
                """))
        labels = {"vps-scaffold.deploy.precheck": "-check-config"} if label else None
        env = {"PORT": "8080", "PRINT_QUEUE": "queue:6379"} if env is None else env
        return {name: service(f"ghcr.io/x/{name}@sha256:aa", labels, env),
                name + "--worker": service(f"ghcr.io/x/{name}@sha256:aa", None, dict(env))}

    def test_a_missing_required_setting_holds_the_copy(self):
        self.config(self.press_copy(env={"PORT": "8080", "PRINT_QUEUE": "queue:6379",
                                         "PRINTER_TOKEN": self.CANARY}))
        rc, held = self.run_helper("--all-due")
        self.assertEqual((rc, held), (0, ["press", "press--worker"]))
        msg = ("The deploy has held back press, because its required setting REPORT_FOOTER "
               "is not set in secrets/apps/press/.env.sops and has no default.")
        self.assertIn(msg, self.stderr)
        alert = self.notify_log()
        self.assertIn("TITLE Deploy of " + FAKE_COMMIT[:7] + ": press held back by its pre-deploy check", alert)
        self.assertIn("press, service press:\n" + msg, alert)
        self.assertNotIn("exit status", alert)
        self.assertNotIn("compose run", self.docker_log())
        rec = self.records()
        self.assertEqual([(r["app"], r["result"], r["missing"]) for r in rec],
                         [("press", "held", ["REPORT_FOOTER"])])

    def test_several_missing_settings_are_named_together(self):
        self.config(self.press_copy())
        self.assertEqual(self.run_helper("--all-due")[1], ["press", "press--worker"])
        self.assertIn("its required settings PRINTER_TOKEN and REPORT_FOOTER are not set in "
                      "secrets/apps/press/.env.sops and have no default.", self.stderr)

    def test_supplied_required_settings_pass(self):
        # An empty value is set: the spec does not count it as missing.
        self.config(self.press_copy(env={"PORT": "8080", "PRINT_QUEUE": "queue:6379",
                                         "REPORT_FOOTER": "", "PRINTER_TOKEN": self.CANARY}))
        rc, held = self.run_helper("--all-due")
        self.assertEqual((rc, held), (0, []))
        self.assertEqual([r["result"] for r in self.records()], ["settings-present"])
        self.assertEqual(self.notify_log(), "")

    def test_optional_and_defaulted_settings_are_not_required(self):
        # PAPER_SIZE is optional and PRINT_QUEUE has a default: neither is in
        # the resolved settings here, and neither holds the copy.
        self.config(self.press_copy(env={"PORT": "8080", "REPORT_FOOTER": "Pressroom",
                                         "PRINTER_TOKEN": self.CANARY}))
        self.assertEqual(self.run_helper("--all-due")[1], [])

    def test_another_copy_still_deploys(self):
        services = self.press_copy(env={"REPORT_FOOTER": "Pressroom", "PRINTER_TOKEN": self.CANARY})
        services.update(self.press_copy("ledger", env={"PRINTER_TOKEN": self.CANARY}))
        # render-app-uids.py generates these outside each copy's Compose file.
        for copy in ("press", "ledger"):
            services[copy + "-uid-init"] = service("busybox", {"vps-scaffold.app": copy})
        services["caddy"] = service("caddy")
        self.config(services)
        rc, held = self.run_helper("--all-due")
        self.assertEqual(held, ["ledger", "ledger--worker", "ledger-uid-init"])
        self.assertIn("TITLE Deploy of " + FAKE_COMMIT[:7] + ": ledger held back", self.notify_log())
        self.assertNotIn("press", self.notify_log())

    def test_a_secret_value_never_reaches_the_output(self):
        self.config(self.press_copy(env={"PRINTER_TOKEN": self.CANARY, "PORT": "8080"}, label=True))
        rc, held = self.run_helper("--all-due")
        self.assertEqual(held, ["press", "press--worker"])
        for where, text in (("stdout", "\n".join(held)), ("stderr", self.stderr), ("alert", self.notify_log()),
                            ("record", slurp(self.record)), ("docker", self.docker_log())):
            self.assertNotIn(self.CANARY, text, where)
        # The copy is held for its settings, so its image is not started for
        # the label's check either.
        self.assertNotIn("compose run", self.docker_log())

    def test_a_copy_not_being_replaced_is_not_checked(self):
        self.config(self.press_copy())
        self.running("press")
        self.running("press--worker")
        self.assertEqual(self.run_helper()[1], [])
        self.assertEqual(self.notify_log(), "")
        # A copy the deploy already holds is left to that hold.
        self.assertEqual(self.run_helper("--all-due", "--skip", "press")[1], [])
        self.assertEqual(self.notify_log(), "")

    def test_an_unreadable_backbar_yaml_holds_the_copy(self):
        self.config(self.press_copy())
        with open(os.path.join(self.stack, "apps", "press", "backbar.yaml"), "w") as f:
            f.write("settings: [unclosed\n")
        self.assertEqual(self.run_helper("--all-due")[1], ["press", "press--worker"])
        self.assertIn("its backbar.yaml could not be read", self.stderr)

    def test_a_demonstration_whose_reset_is_due_is_left_as_it_is(self):
        side = {"vps-scaffold.side": "demonstration"}
        check = {"vps-scaffold.deploy.precheck": "-check-config"}
        self.config({"auth": service(labels=check), "auth-demo": service(labels={**side, **check}),
                     "club": service(labels=side), "club-uid-init": service(), "staff": service()})

        def demo(body):
            self.write("demo-reset", "#!/bin/sh\n" + body)
            os.chmod(os.path.join(self.fake, "demo-reset"), stat.S_IRWXU)
        self.assertEqual(self.run_helper("--all-due"), (0, []))  # the host layer has not installed the reset yet
        self.assertIn("Run sudo vps-host-apply", self.stderr)
        self.assertEqual(self.notify_log().count("The demonstration has no reset yet"), 1)
        self.assertIn("run: sudo vps-host-apply --status", self.notify_log())
        self.assertNotIn("nightly", self.notify_log())  # which some servers never make
        self.write("notify.log", "")
        demo('cat > "$FAKE/given"; echo "$@" > "$FAKE/args"; echo auth-demo; echo club; echo club-uid-init; echo unknown\n')
        self.write("docker.log", "")
        self.assertEqual(self.run_helper("--all-due", "--skip", "club"), (0, ["auth-demo", "club-uid-init"]))
        self.assertEqual(slurp(os.path.join(self.fake, "args")).split(), ["--hold", "club"])
        self.assertIn("club", json.loads(slurp(os.path.join(self.fake, "given"))))
        self.assertIn("precheck-auth ", self.docker_log())  # the standard gateway is still checked
        self.assertNotIn("precheck-auth-demo", self.docker_log())
        self.assertEqual(self.notify_log(), "")
        demo("cat > /dev/null; exit 0\n")  # nothing is due
        self.assertEqual(self.run_helper("--all-due"), (0, []))
        for broken in ("cat > /dev/null; echo staff; exit 1\n", "exec sleep 5\n"):  # no answer: all of the demonstration
            demo(broken)
            self.assertEqual(self.run_helper("--all-due", timeout="1"), (0, ["auth-demo", "club"]))

    def test_the_reset_learns_what_a_deploy_refused(self):
        """Whether the reset is installed or not, since it starts what has no container."""
        side = {"vps-scaffold.side": "demonstration"}
        self.config({"auth-demo": service(labels=side), "staff": service(),
                     "club": service("club@sha256:1", {**side, "vps-scaffold.deploy.precheck": "-check-config"})})
        state = os.path.dirname(self.record)
        path = os.path.join(state, "demo-reset.json")
        refused = lambda: json.loads(slurp(path))["refused"]
        self.assertEqual(self.run_helper("--skip", "club", "--skip", "staff"), (0, []))
        self.assertEqual(json.loads(slurp(path)), {"refused": {"club": "club@sha256:1"}})
        info = os.stat(path)
        self.assertEqual((stat.S_IMODE(info.st_mode), info.st_uid), (0o600, os.geteuid()))
        self.assertEqual(stat.S_IMODE(os.stat(state).st_mode) & 0o022, 0)
        self.assertEqual(self.run_helper(), (0, []))  # a later deploy accepts it
        self.assertEqual(refused(), {})
        self.check("club", rc=1)
        self.assertEqual(self.run_helper(), (0, ["club"]))  # its own check fails
        self.assertEqual(refused(), {"club": "club@sha256:1"})

        def demo(body):
            self.write("demo-reset", "#!/bin/sh\ncat > /dev/null; " + body)
            os.chmod(os.path.join(self.fake, "demo-reset"), stat.S_IRWXU)

        def known():
            with open(path, "w") as f:
                json.dump({"at": 5, "refused": {}}, f)
        for body, args, held in (("exit 0", (), ["club"]), ("exit 1", ("--skip", "club"), ["auth-demo"])):
            with self.subTest(body):
                demo(body)
                known()
                self.assertEqual(self.run_helper(*args), (0, held))
                self.assertEqual(json.loads(slurp(path)), {"at": 5, "refused": {"club": "club@sha256:1"}})
        os.unlink(os.path.join(self.fake, "demo-reset"))
        known()
        os.mkdir(path + ".new")  # nothing can be written: no record, with which the reset starts nothing new
        self.assertEqual(self.run_helper("--skip", "club"), (0, []))
        self.assertFalse(os.path.exists(path))
        os.makedirs(path + "/x")  # nor can the old one be removed: the deploy stops
        self.assertNotEqual(self.run_helper("--skip", "club")[0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
