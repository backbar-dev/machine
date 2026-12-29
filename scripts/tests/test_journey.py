#!/usr/bin/env python3
"""The Whole journey's own checks, against a stand-in for the server.

The stand-in answers the journey's look at each app's database from a table in
memory. Each test loses or repeats records there, and the journey must stop
before it destroys the first server.
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location("journey", os.path.join(HERE, "..", "journey", "journey.py"))


class Journey(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.j = j = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(j)
        j.WORLD = j.LOG = folder.name
        self.world = []
        j.world = lambda *a: self.world.append(a)
        j.sh = lambda *a, **kw: j.Result("", 0)
        j.box = self.box
        j.check_page = lambda app, want: None
        j.browser = self.browser
        self.server = {a: [] for a in j.APPS}
        quiet = mock.patch("sys.stdout", io.StringIO())
        quiet.start()
        self.addCleanup(quiet.stop)

    def box(self, ip, command, **kw):
        app = command.split()[5]
        return self.j.Result("ROWS " + json.dumps(self.server[app]), 0)

    def browser(self, command, **kw):
        verb, url, text = command.split(" ", 2)
        assert verb == "save", command
        self.add(url.split("//")[1].split(".")[0], text.strip("'"))

    def add(self, app, text):
        self.server[app].append([len(self.server[app]) + 1, text, "2026-12-28"])

    def lived(self):
        """A server up to its last backup."""
        self.j.save_records("first")
        self.add("notes", "update 1")
        self.j.save_records("second")

    def stopped(self, call, text):
        with self.assertRaisesRegex(self.j.Failure, text):
            call()
        self.assertNotIn(("destroy", "first"), self.world)

    def test_a_server_with_every_record_is_kept(self):
        self.lived()
        self.j.keep()
        self.assertIn(("destroy", "first"), self.world)
        with open(self.j.WORLD + "/want.json", encoding="utf-8") as f:
            self.assertEqual(json.load(f), self.server)

    # The three losses. Each is found by the next step, whichever it is, and by keep().
    def lose(self, change):
        for call in (self.j.printed_commands, self.j.keep):
            with self.subTest(call=call):
                self.server = {a: [] for a in self.j.APPS}
                self.j.KNOWN.clear()
                self.lived()
                change()
                self.stopped(call, "no longer has the records")

    def test_the_first_eight_of_olderapp_are_gone(self):
        def change():
            self.server["olderapp"] = self.server["olderapp"][8:]
        self.lose(change)

    def test_all_but_one_record_are_gone(self):
        def change():
            self.server["olderapp"] = self.server["olderapp"][-1:]
        self.lose(change)

    def test_every_record_is_gone(self):
        def change():
            self.server["olderapp"] = []
        self.lose(change)

    def test_a_loss_in_the_first_backup_is_found_by_the_next_step(self):
        self.j.save_records("first")
        self.server["olderapp"] = []
        self.stopped(self.j.printed_commands, "olderapp no longer has the records")

    def test_a_changed_record_is_found(self):
        self.lived()
        self.server["starterapp"][3][1] = "other"
        self.stopped(self.j.printed_commands, "1 of 16 are gone or changed")

    def test_an_app_without_records_is_refused_when_none_were_known(self):
        self.stopped(self.j.still_there, "holds 0")

    def test_keep_asks_for_every_marked_record_by_name(self):
        for change in (lambda r: r[8:], lambda r: r[:-1], lambda r: r + [[99, r[0][1], "2026-12-28"]]):
            with self.subTest(change=change):
                self.server = {a: [] for a in self.j.APPS}
                self.j.KNOWN.clear()
                self.lived()
                # The journey's own list has the same fault, so only the names can show it.
                self.server["olderapp"] = change(self.server["olderapp"])
                self.j.KNOWN["olderapp"] = list(self.server["olderapp"])
                self.stopped(self.j.keep, "marked records exactly once")

    def answers(self, *codes, stored=None):
        out = [(f"update {n}", c) for n, c in enumerate(codes, 1)]
        for text in stored if stored is not None else [t for t, c in out if c == "303"]:
            self.add("notes", text)
        return out

    def test_saves(self):
        self.j.check_accepted("notes", self.answers("303", "502", "303", "303", "303"))

    def test_a_save_without_an_answer_may_be_there_once(self):
        self.j.check_accepted("notes", self.answers("303", "TimeoutError", "303", "303", "303", stored=[f"update {n}" for n in range(1, 6)]))

    def test_an_accepted_save_that_is_missing(self):
        self.stopped(lambda: self.j.check_accepted("notes", self.answers("303", "303", "303", "303", stored=["update 2", "update 3", "update 4"])), "not there exactly once")

    def test_a_refused_save_that_is_there_twice(self):
        self.stopped(lambda: self.j.check_accepted("notes", self.answers("502", "303", "303", "303", stored=["update 1", "update 1", "update 2", "update 3", "update 4"])),
                     "more than once")

    def test_an_app_that_accepts_nothing_after_the_update(self):
        self.stopped(lambda: self.j.check_accepted("notes", self.answers("303", "303", "303", "502")), "did not accept the last 3")

    def test_too_few_saves(self):
        self.stopped(lambda: self.j.check_accepted("notes", self.answers("303", "303")), "did not accept the last 3")

    def cut(self, ended, states):
        """The whole step, on a server that started again at 12:00:00. Its newest deploy ended at ENDED, and STATES says
        how each deploy of the commit ended."""
        j, boots = self.j, iter(["before", "", "after"])
        j.save_records("first")

        def box(ip, command, **kw):
            if "ROWS" in kw.get("stdin", ""):
                return self.box(ip, command)
            if "DEPLOYS" in kw.get("stdin", ""):
                self.assertIn("c0ffee1", command)
                return j.Result("DEPLOYS " + json.dumps(states), 0)
            answers = {"docker events": "", "status --summary": json.dumps({"state": "committed", "new_head": "c0ffee1", "exit_code": 0, "updated": ended}),
                       "/proc/stat": "1798459200", "Config.Env": "[TZ=Australia/Melbourne]"}
            return j.Result(next(v for k, v in answers.items() if k in command), 0)
        j.box, j.boot_id, j.push = box, lambda ip: next(boots), lambda message: "c0ffee1"
        j.op = lambda *a, **kw: j.Result("302", 0)
        j.saving = lambda app, word: lambda: self.answers("303", "502", "303", "303", "303")
        with mock.patch.object(j.time, "sleep"):
            j.power_cut()
        self.assertIn(("cut", "first"), self.world)

    def test_a_cut_that_meets_an_unfinished_deploy(self):
        self.cut("2026-12-28T12:01:30.123456789Z", ["interrupted", "committed"])

    def test_a_cut_after_the_deploy_had_ended(self):
        self.stopped(lambda: self.cut("2026-12-28T11:59:59.9Z", ["committed"]), "no interrupted deploy of c0ffee1")

    def test_a_cut_after_the_deploy_had_ended_and_a_later_deploy_of_the_same_commit(self):
        self.stopped(lambda: self.cut("2026-12-28T12:01:30Z", ["committed", "committed"]), "no interrupted deploy of c0ffee1")

    def test_a_deploy_that_was_finished_before_the_restart(self):
        self.stopped(lambda: self.cut("2026-12-28T11:59:59.9Z", ["interrupted", "committed"]), "the cut interrupted nothing")

    def test_the_look_at_the_journal(self):
        """The program that runs on the server, on records as the engine writes them."""
        with tempfile.TemporaryDirectory() as d:
            for n, (seq, head, state) in enumerate(((3, "a", "committed"), (2, "a", "interrupted"), (1, "b", "interrupted"), (4, None, "skipped"))):
                with open(f"{d}/{n}.json", "w", encoding="utf-8") as f:
                    json.dump({"seq": seq, "state": state, **({"new_head": head} if head else {})}, f)
            program = self.j.DEPLOYS.replace("/var/lib/vps-deploy/journal", d)
            out = subprocess.run([sys.executable, "-I", "-", "a"], input=program, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, 'DEPLOYS ["interrupted", "committed"]\n')

    def test_the_gateway_is_compared_table_by_table(self):
        held = {"groups": [[1, "staff"]], "suspensions": [["away@clinic.example", "owner"]], "admin_events": [[1, "give"]]}
        self.j.same_gateway({**held, "admin_events": [[1, "give"], [2, "take"]]}, held)
        for table in held:
            with self.subTest(table=table):
                self.stopped(lambda t=table: self.j.same_gateway({**held, t: []}, held), f"table {table} has lost 1 of 1")
        self.stopped(lambda: self.j.same_gateway({"groups": []}, {"groups": []}), "nothing to compare")

    def test_leaks(self):
        """A folder of logs and a Python file are looked at like everything else."""
        invented = "value-of-the-runner-0123456789"
        os.environ["JOURNEY_TEST_TOKEN"] = invented
        self.addCleanup(os.environ.pop, "JOURNEY_TEST_TOKEN")
        shape = "gh" + "s_" + "A1b2" * 9
        for name, text, found in (("a.log", invented, True), ("a.py", invented, True), ("a.py", shape, True), ("a.log", "nothing", False)):
            with self.subTest(name=name, text=text), tempfile.TemporaryDirectory() as d:
                os.mkdir(d + "/logs")
                with open(f"{d}/logs/{name}", "w", encoding="utf-8") as f:
                    f.write(text)
                with tarfile.open(d + "/kept.tar.gz", "w:gz") as t:
                    t.add(d + "/logs", "logs")
                for path in (d + "/logs", d + "/kept.tar.gz"):
                    if found:
                        with self.assertRaisesRegex(SystemExit, "not published"):
                            self.j.leaks(path)
                    else:
                        self.j.leaks(path)
        with self.assertRaises(OSError):
            self.j.leaks("/nonexistent/logs")


class OutsideHosts(unittest.TestCase):
    """The names that the servers may reach: the list, and what its hosts stand for."""
    ALIAS = "s3-r-w.dualstack.us-east-1.amazonaws.com"

    def follow(self, target):
        """allowed_hosts of world.sh, with a look-up that gives one host the alias TARGET."""
        folder = os.path.join(HERE, "..", "journey")
        with open(folder + "/world.sh", encoding="utf-8") as f:
            text = f.read()
        start = text.index("allowed_hosts() {")
        script = (text[start:text.index("\n}\n", start) + 3]
                  + 'dig() { [[ "$*" != *docker-images-prod* ]] || echo "$TARGET."; echo 192.0.2.7; }\nallowed_hosts 192.0.2.53\n')
        r = subprocess.run(["bash", "-euo", "pipefail", "-c", script], capture_output=True, text=True, check=True,
                           env={"PATH": os.environ["PATH"], "HERE": folder, "S3_REGION": "ap-southeast-2", "TARGET": target})
        return r.stdout.split(), r.stderr

    def test_an_alias_of_an_allowed_host_is_allowed(self):
        names, said = self.follow(self.ALIAS)
        self.assertIn(self.ALIAS, names)
        self.assertIn("ghcr.io", names)
        self.assertNotIn("192.0.2.7", names)
        self.assertEqual(said, "")

    def test_the_names_of_the_stand_in_for_s3_stay_with_it(self):
        for name in ("s3.amazonaws.com", "x.s3.ap-southeast-2.amazonaws.com", "s3.dualstack.ap-southeast-2.amazonaws.com"):
            with self.subTest(name):
                names, said = self.follow(name)
                self.assertNotIn(name, names)
                self.assertIn("belongs to the stand-in", said)

    def test_an_alias_that_is_not_allowed_is_reported(self):
        j = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(j)
        with tempfile.TemporaryDirectory() as folder:
            j.WORLD = j.LOG = folder
            with open(folder + "/dns.log", "w", encoding="utf-8") as f:
                f.write(f"dnsmasq[1]: query[A] {self.ALIAS} from 192.88.99.10\n"
                        "dnsmasq[1]: query[A] clinic-example-logs.s3.ap-southeast-2.amazonaws.com from 192.88.99.10\n")
            self.assertEqual(j.unexpected(), [f"DNS asked for {self.ALIAS}, which is not on the list"])
            with open(folder + "/allowed-hosts", "w", encoding="utf-8") as f:
                f.write(self.ALIAS + "\n")
            self.assertEqual(j.unexpected(), [])


class SignInCode(unittest.TestCase):
    def test_only_a_way_off_the_sign_in_host_is_a_page(self):
        with tempfile.TemporaryDirectory() as home:
            for contract, to, want in (("6", "https://notes.clinic.example/", 302), ("7", "https://notes.clinic.example/", 200),
                                       ("7", "https://auth.clinic.example/welcome", 302), ("7", "/welcome", 302),
                                       ("7", "https://auth.clinic.example.org/", 200)):
                with self.subTest(contract=contract, to=to), mock.patch.dict(
                        os.environ, HOME=home, DOMAIN="clinic.example", CONTRACT=contract):
                    old = os.umask(0o077)
                    try:
                        spec = importlib.util.spec_from_file_location("browser", os.path.join(HERE, "..", "journey", "browser.py"))
                        browser = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(browser)
                    finally:
                        os.umask(old)
                    self.assertEqual(browser.after_code(to), want)


if __name__ == "__main__":
    unittest.main()
