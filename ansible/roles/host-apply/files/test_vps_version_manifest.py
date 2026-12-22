#!/usr/bin/env python3
"""Tests for vps-version-manifest, the per-server version manifest (docs/12).

    python3 ansible/roles/host-apply/files/test_vps_version_manifest.py

A fake docker answers ps, container inspect and image inspect from fixture
files, so the test runs anywhere with Python.
"""
import io
import json
import os
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "vps-version-manifest")
A = "a" * 40
B = "b" * 40
C = "c" * 40
D = "d" * 40
DIG = "sha256:" + "1" * 64
IMG = "sha256:" + "2" * 64

FAKE_DOCKER = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys
    d = os.environ["FAKE_DIR"]
    a = sys.argv[1:]
    if os.path.exists(os.path.join(d, "fail")):
        sys.exit(1)
    if a[0] == "ps":
        print("\\n".join(c["Id"] for c in json.load(open(os.path.join(d, "containers.json")))))
    elif a[:2] == ["container", "inspect"]:
        cs = json.load(open(os.path.join(d, "containers.json")))
        print(json.dumps([c for c in cs if c["Id"] in a[2:]]))
    elif a[:2] == ["image", "inspect"]:
        print(json.dumps([{"Id": i, "RepoDigests": ["example/x@sha256:" + i[7:].replace("2", "3")]} for i in a[2:]]))
    """)


def container(cid, service, ref, labels=None):
    lab = {"com.docker.compose.project": "deploy", "com.docker.compose.service": service}
    lab.update(labels or {})
    return {"Id": cid, "Name": f"/deploy-{service}-1", "Image": IMG, "State": {"Status": "running"},
            "Config": {"Image": ref, "Labels": lab}}


class Box:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.fake = os.path.join(self.dir, "fake")
        os.makedirs(self.fake)
        self.docker = os.path.join(self.dir, "docker")
        with open(self.docker, "w") as f:
            f.write(FAKE_DOCKER)
        os.chmod(self.docker, 0o755)
        self.state = os.path.join(self.dir, "vps-deploy")
        os.makedirs(self.state)
        self.out = os.path.join(self.state, "version-manifest.json")

    def put(self, name, text):
        p = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        return p

    def containers(self, cs):
        with open(os.path.join(self.fake, "containers.json"), "w") as f:
            json.dump(cs, f)

    def env(self):
        return dict(os.environ,
                    FAKE_DIR=self.fake,
                    VPS_MANIFEST_RELEASE=os.path.join(self.dir, "release", ".release"),
                    VPS_MANIFEST_DEPLOY_STATE=self.state,
                    VPS_MANIFEST_APPLIED=os.path.join(self.dir, "applied"),
                    VPS_MANIFEST_APPLIED_REPO=os.path.join(self.dir, "applied-repo"),
                    VPS_MANIFEST_HOST_APPLY=os.path.join(self.dir, "vps-host-apply"),
                    VPS_MANIFEST_DOCKER=self.docker,
                    VPS_MANIFEST_GUARD_LAST=os.path.join(self.dir, "guard-last.json"),
                    VPS_MANIFEST_OUT=self.out)

    def run(self, *args):
        return subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True, env=self.env())

    def read(self):
        with open(self.out) as f:
            return json.load(f)


class VersionManifest(unittest.TestCase):
    def setUp(self):
        self.b = Box()
        self.addCleanup(shutil.rmtree, self.b.dir)

    def test_decisions_follow_the_release_and_stay_out_of_the_manifest(self):
        b = self.b
        fixture = Path(b.dir)
        root = Path(__file__).resolve().parents[4]
        tools = fixture / "tools"
        tools.mkdir()
        for name in ("backbar_report.py", "backbarlib.py"):
            shutil.copyfile(root / "scripts/server" / name, tools / name)
        spec = root / "spec/backbar-yaml/v1"
        for name in ("backbar.schema.json", "backbar-decisions.schema.json"):
            shutil.copyfile(spec / name, tools / name)
        b.containers([])
        b.put("release/.release", f"commit={A}\n")
        examples = spec / "examples/valid"
        declaration = (examples / "apex.backbar.yaml").read_text()
        decisions = (examples / "apex.backbar-decisions.yaml").read_text()
        b.put("release/apps/notices/backbar.yaml", declaration)
        b.put("release/apps/notices/backbar-decisions.yaml", decisions)
        b.put("release/apps/broken/backbar.yaml", "backbar: [\n")
        b.put("release/apps/broken/backbar-decisions.yaml", decisions)
        b.put("linked-app/backbar.yaml", declaration.replace("name: notices", "name: linked"))
        b.put("linked-app/backbar-decisions.yaml", decisions.replace('subdomain: "@"', "subdomain: linked"))
        (fixture / "release/apps/linked").symlink_to(fixture / "linked-app", target_is_directory=True)
        for prefix in ("release", "release/scaffold"):
            b.put(f"{prefix}/scripts/server/backbar_report.py",
                  'raise AssertionError("release formatter was imported")\n')

        with (patch.dict(os.environ, b.env()), patch.object(sys, "argv", [SCRIPT]),
              patch.object(sys, "stdout", io.StringIO()), patch.object(sys, "stderr", io.StringIO()),
              patch.object(sys, "dont_write_bytecode", False)):
            main = runpy.run_path(SCRIPT)["main"]
            with patch.dict(main.__globals__, TOOLS=tools):
                self.assertEqual(main(), 0)
                manifest = b.read()
                self.assertEqual(manifest["server_repo"]["live"], A)
                self.assertNotIn("copies", manifest)
                path = Path(b.state) / "decision-report.json"
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                companion = json.loads(path.read_text())
                self.assertEqual((companion["commit"], companion["written_at"]), (A, manifest["written_at"]))
                self.assertIs(companion["runtime_observed"], False)
                copies = {copy["copy"]: copy for copy in companion["copies"]}
                self.assertEqual(set(copies), {"notices", "broken"})
                self.assertIsNone(copies["broken"]["report"])
                self.assertIsNone(copies["broken"]["image_digest"])
                notice = copies["notices"]
                self.assertEqual(notice["image_digest"],
                                 "sha256:8d8cddd5de713a9add23847bea904512eb20261335c6507f14dcb20216ffd586")
                self.assertEqual(notice["report"]["copy"], "notices")
                approval, = (row for row in notice["report"]["rows"] if row["row"] == "approval")
                self.assertIs(approval["known"], False)
                self.assertEqual(list(fixture.rglob("__pycache__")), [])

                (tools / "backbar_report.py").unlink()
                b.put("release/.release", f"commit={B}\n")
                with patch.object(sys, "stderr", io.StringIO()) as err:
                    self.assertEqual(main(), 0)
                self.assertEqual(err.getvalue(), "FileNotFoundError\n")
                manifest = b.read()
                self.assertEqual(manifest["server_repo"]["live"], B)
                companion = json.loads(path.read_text())
                self.assertEqual((companion["commit"], companion["written_at"]), (B, manifest["written_at"]))
                self.assertIsNone(companion["copies"])
                self.assertIs(companion["runtime_observed"], False)
                self.assertEqual(list(fixture.rglob("__pycache__")), [])

    def test_the_access_guards_last_outcome_is_reported(self):
        b = self.b
        b.put("release/.release", f"commit={A}\nscaffold={B}\n")
        b.containers([])
        self.assertEqual(b.run().returncode, 0)
        self.assertIsNone(b.read()["machine"]["access_guard"])
        b.put("guard-last.json", json.dumps({"outcome": "reverted", "at": 1780000000, "failed": ["firewall-ssh"], "reason": "failed-check"}))
        self.assertEqual(b.run().returncode, 0)
        g = b.read()["machine"]["access_guard"]
        self.assertEqual((g["outcome"], g["failed"], g["reason"]), ("reverted", ["firewall-ssh"], "failed-check"))
        b.put("guard-last.json", "not json")
        self.assertEqual(b.run().returncode, 0)
        self.assertIsNone(b.read()["machine"]["access_guard"])

    def test_a_full_server(self):
        b = self.b
        b.put("release/.release", f"commit={A}\nscaffold={B}\nexported=2026-12-08T00:00:00Z\n")
        b.put("vps-deploy/last-deployed", A + "\n")
        b.put("applied", C + "\n")
        b.put("applied-repo", D + "\n")
        hp = b.put("vps-host-apply", "#!/bin/sh\necho person\n")
        os.chmod(hp, 0o755)
        b.containers([
            container("2", "notes", f"ghcr.io/example/notes:1@{DIG}",
                      {"org.opencontainers.image.revision": "abc", "org.opencontainers.image.source": "https://github.com/example/notes"}),
            container("1", "auth", f"ghcr.io/example/auth:2@{DIG}"),
            container("3", "auth-second", "ghcr.io/example/auth:2"),
        ])
        p = b.run()
        self.assertEqual(p.returncode, 0, p.stderr)
        m = b.read()
        self.assertEqual(m["schema"], "backbar.version-manifest/1")
        self.assertEqual(m["server_repo"]["live"], A)
        self.assertEqual(m["server_repo"]["last_deployed"], A)
        self.assertIsNotNone(m["server_repo"]["last_deployed_at"])
        self.assertIsNone(m["server_repo"]["held_after_rollback"])
        self.assertEqual(m["machine"], dict(m["machine"], live=B, host_applied=C, host_applied_server_repo=D, host_plan="person"))
        self.assertEqual([s["service"] for s in m["services"]], ["auth", "auth-second", "notes"])
        notes = m["services"][2]
        self.assertEqual(notes["pinned_digest"], DIG)
        self.assertEqual(notes["image_id"], IMG)
        self.assertEqual(notes["repo_digests"], ["example/x@sha256:" + "3" * 64])
        self.assertEqual(notes["revision"], "abc")
        self.assertIsNone(notes["version"])
        self.assertIsNone(m["services"][1]["pinned_digest"])
        self.assertEqual([g["service"] for g in m["gateways"]], ["auth", "auth-second"])
        mode = stat.S_IMODE(os.stat(b.out).st_mode)
        self.assertEqual(mode, 0o644)
        self.assertIn("wrote", p.stdout)
        self.assertEqual([f for f in os.listdir(b.state) if f.startswith(".version-manifest.")], [])

    def test_credentials_in_a_source_url_are_removed(self):
        b = self.b
        b.containers([
            container("1", "one", "x:1", {"org.opencontainers.image.source": "https://user:tok@github.com:443/example/one"}),
            container("2", "two", "x:1", {"org.opencontainers.image.source": "https://tok@github.com/example/two"}),
            container("3", "three", "x:1", {"org.opencontainers.image.source": "https://github.com/example/three"}),
        ])
        self.assertEqual(b.run().returncode, 0)
        got = {r["service"]: r["source"] for r in b.read()["services"]}
        self.assertEqual(got, {"one": "https://github.com:443/example/one", "two": "https://github.com/example/two",
                               "three": "https://github.com/example/three"})
        with open(b.out) as f:
            self.assertNotIn("tok", f.read())

    def test_every_shape_of_source_is_safe(self):
        withheld = "(withheld: the label could not be shown safely)"
        cases = {
            "badport": ("https://u:x@host:notaport/r", "https://host:notaport/r"),
            "noscheme": ("u:tok@host/r", withheld),
            "noschemenoslash": ("tok@host", withheld),
            "ipv6": ("https://u:tok@[2001:db8::1]:8443/r", "https://[2001:db8::1]:8443/r"),
            "ipv6clean": ("https://[2001:db8::1]/r", "https://[2001:db8::1]/r"),
            "twoats": ("https://a@b:c@host/r", "https://host/r"),
            "atinpath": ("https://host/r@v1", "https://host/r@v1"),
            "atinpathnoscheme": ("host/r@v1", withheld),
            "schemeless": ("//tok@github.com/x", withheld),
            "oneslash": ("https:/tok@github.com/x", withheld),
            "threeslash": ("https:///tok@h/x", "https://h/x"),
            "manyslash": ("https://////u:tok@h/x", "https://h/x"),
            "userpw": ("https://user:pw@h/x", "https://h/x"),
            "emptyhost": ("https:///x", "https://x"),
            "noat": ("github.com/example/r", "github.com/example/r"),
            "query": ("https://u:tok@host?x=1", "https://host?x=1"),
            "git": ("git+ssh://git:tok@host/r.git", "git+ssh://host/r.git"),
            "control": ("https://host/r\nu:tok@x", withheld),
            "backslash": ("https://host\\u:tok@x/r", withheld),
        }
        b = self.b
        b.containers([container(str(i), name, "x:1", {"org.opencontainers.image.source": src})
                      for i, (name, (src, _)) in enumerate(sorted(cases.items()))])
        p = b.run()
        self.assertEqual(p.returncode, 0, p.stderr)
        got = {r["service"]: r["source"] for r in b.read()["services"]}
        self.assertEqual(got, {name: want for name, (_, want) in cases.items()})
        with open(b.out) as f:
            text = f.read()
        self.assertNotIn("tok", text)
        self.assertNotIn("user:pw", text)
        for src in got.values():
            self.assertNotRegex(src, r"^[A-Za-z][A-Za-z0-9+.-]*://[^/?#]*@.*|^[A-Za-z][A-Za-z0-9+.-]*:///+[^/?#]*@")

    def test_one_bad_label_does_not_stop_the_manifest(self):
        # A label value that is not a string at all (a broken image config).
        b = self.b
        b.containers([container("1", "odd", "x:1", {"org.opencontainers.image.source": ["u:tok@host"]}),
                      container("2", "fine", "x:1", {"org.opencontainers.image.source": "https://host/r"})])
        p = b.run()
        self.assertEqual(p.returncode, 0, p.stderr)
        got = {r["service"]: r["source"] for r in b.read()["services"]}
        self.assertEqual(got["odd"], "(withheld: the label could not be shown safely)")
        self.assertEqual(got["fine"], "https://host/r")

    def test_a_rollback_hold_is_reported(self):
        b = self.b
        b.put("vps-deploy/hold", C + "\n")
        b.containers([])
        self.assertEqual(b.run().returncode, 0)
        self.assertEqual(b.read()["server_repo"]["held_after_rollback"], C)

    def test_what_cannot_be_read_is_null(self):
        b = self.b
        b.put("release/.release", "commit=not-a-commit\n")
        b.put("applied", "unknown\n")
        b.put("fake/fail", "")
        p = b.run()
        self.assertEqual(p.returncode, 0, p.stderr)
        m = b.read()
        self.assertIsNone(m["server_repo"]["live"])
        self.assertIsNone(m["machine"]["live"])
        self.assertIsNone(m["machine"]["host_applied"])
        self.assertIsNone(m["machine"]["host_plan"])
        self.assertIsNone(m["services"])
        self.assertIsNone(m["gateways"])

    def test_no_containers_is_an_empty_list(self):
        b = self.b
        b.containers([])
        self.assertEqual(b.run().returncode, 0)
        self.assertEqual(b.read()["services"], [])

    def test_print_writes_nothing(self):
        b = self.b
        b.containers([])
        p = b.run("--print")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["schema"], "backbar.version-manifest/1")
        self.assertFalse(os.path.exists(b.out))

    def test_an_unknown_argument_is_refused(self):
        self.assertEqual(self.b.run("--nope").returncode, 2)


if __name__ == "__main__":
    unittest.main()
