#!/usr/bin/env python3
"""Tests for containment.py: the image layout and the comparison with expected.tsv."""
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import containment  # noqa: E402


class ImageTar(unittest.TestCase):
    def test_layout(self):
        with tempfile.TemporaryDirectory() as d:
            b = os.path.join(d, "probe")
            open(b, "wb").write(b"\x7fELF fake")
            out = os.path.join(d, "img.tar")
            containment.image_tar(b, out)
            with tarfile.open(out) as t:
                m = {i.name: i for i in t.getmembers()}
            self.assertEqual(m["probe-suid"].mode, 0o4755)
            self.assertEqual(m["probe-suid"].uid, 0)
            self.assertEqual(m["probe"].mode, 0o755)
            self.assertEqual((m["data"].uid, m["data"].mode), (65532, 0o700))
            self.assertEqual(m["tmp"].mode, 0o1777)


class Report(unittest.TestCase):
    def run_report(self, results, expected=None):
        d = tempfile.mkdtemp()
        exp = os.path.join(d, "expected.tsv")
        open(exp, "w").write(expected or "# comment\nid\tarea\texpect\tcis_docker\tnist_800_190\tfinding\ttitle\n"
                             "a.one\ta\tdenied\t5.3\t4.4.3\t-\tOne\n"
                             "a.two\ta\tdenied\t-\t4.4.2\tF1\tTwo\n")
        paths = []
        for i, r in enumerate(results):
            p = os.path.join(d, f"r{i}.json")
            json.dump(r, open(p, "w"))
            paths.append(p)
        out = os.path.join(d, "out")
        rc = containment.main(["report", "--expected", exp, "--out", out, "--target-class", "fresh test VM"] + paths)
        run = json.load(open(os.path.join(out, "containment-run.json")))
        detail = json.load(open(os.path.join(out, "results.json")))
        return rc, run, detail

    def test_all_denied_passes(self):
        rc, run, _ = self.run_report([{"results": [
            {"id": "a.one", "result": "denied", "evidence": ["x"]}]},
            {"id": "a.two", "result": "denied", "evidence": ["y"]}])
        self.assertEqual(rc, 0)
        self.assertEqual(run["schema"], "backbar.monitor.run/1")
        self.assertEqual(run["suite"], "containment")
        self.assertEqual(run["counts"]["pass"], 2)
        self.assertTrue(run["run_id"].startswith("containment-"))

    def test_allowed_fails_and_keeps_finding(self):
        rc, run, detail = self.run_report([{"results": [
            {"id": "a.one", "result": "denied", "evidence": []},
            {"id": "a.two", "result": "allowed", "evidence": ["reached 10.0.0.1"]}]}])
        self.assertEqual(rc, 1)
        self.assertEqual([r["result"] for r in run["results"]], ["pass", "fail"])
        self.assertEqual(detail["results"][1]["finding"], "F1")

    def test_missing_and_error_fail(self):
        rc, run, _ = self.run_report([{"results": [{"id": "a.one", "result": "error", "evidence": []}]}])
        self.assertEqual(rc, 1)
        self.assertEqual(run["counts"]["error"], 1)
        self.assertEqual(run["counts"]["not_checked"], 1)

    def test_unlisted_probe_fails(self):
        rc, run, _ = self.run_report([{"results": [
            {"id": "a.one", "result": "denied"}, {"id": "a.two", "result": "denied"},
            {"id": "a.three", "result": "denied"}]}])
        self.assertEqual(rc, 1)
        self.assertEqual(run["counts"]["error"], 1)

    def test_evidence_is_withheld_from_the_run(self):
        _, run, _ = self.run_report([{"results": [
            {"id": "a.one", "result": "denied", "evidence": ["connect 172.18.0.3:8080: refused"]},
            {"id": "a.two", "result": "denied", "evidence": ["/opt/deploy"]}]}])
        text = json.dumps(run)
        self.assertNotIn("172.18.0.3", text)
        self.assertNotIn("/opt/deploy", text)

    def test_expected_must_say_denied(self):
        with self.assertRaises(SystemExit):
            self.run_report([], "id\tarea\texpect\tcis_docker\tnist_800_190\tfinding\ttitle\n"
                                "a.one\ta\tallowed\t-\t-\t-\tOne\n")


class ExpectedFile(unittest.TestCase):
    def test_lists_every_probe_once(self):
        rows = containment.read_expected(os.path.join(HERE, "expected.tsv"))
        ids = {r["id"] for r in rows}
        src = open(os.path.join(HERE, "probe", "main.go")).read()
        import re
        probe_ids = set(re.findall(r'id: "([a-z.-]+)"', src))
        runner_ids = {"integrity.log-suppression", "resources.neighbours", "firewall.reload-stable"}
        self.assertEqual(ids, probe_ids | runner_ids)
        for r in rows:
            self.assertNotRegex(r["title"], r"/[a-z]", f"{r['id']}: a title must name no path (Monitor's leak check)")


if __name__ == "__main__":
    unittest.main()
