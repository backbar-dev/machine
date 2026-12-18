#!/usr/bin/env python3
"""Tests for scripts/check-pins-resolve.py, offline, with a stubbed resolver.

    python3 scripts/tests/test_check_pins_resolve.py
"""
import importlib.util
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("cpr", ROOT / "scripts/check-pins-resolve.py")
cpr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cpr)

SHA = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "ab12" * 16


class Stub:
    def __init__(self, answers=None, default=(cpr.OK, "")):
        self.answers, self.default, self.calls = answers or {}, default, []

    def check(self, key):
        self.calls.append(key)
        return self.answers.get(key, self.default)


def texts(pins):
    return sorted(p.text for p in pins)


class Extraction(unittest.TestCase):
    def test_uses(self):
        pins = cpr.extract_text("w.yml", f"- uses: actions/checkout@{SHA} # v7\n- uses: github/codeql-action/init@v4\n- uses: ./local\n- uses: org/r/.github/workflows/x.yml@${{{{ v }}}}\n")
        self.assertEqual(texts(pins), sorted([f"actions/checkout@{SHA}", "github/codeql-action@v4"]))
        self.assertEqual(pins[0].line, 1)

    def test_image_and_from(self):
        pins = cpr.extract_text("c.yml", f"    image: ghcr.io/o/app:1@{DIGEST}\nFROM --platform=x alpine:3@{DIGEST}\nimage: nodigest:1\n")
        self.assertEqual(texts(pins), sorted([f"ghcr.io/o/app:1@{DIGEST}", f"alpine:3@{DIGEST}"]))

    def test_checkout_uses_nearest_repo(self):
        pins = cpr.extract_text("lab.sh", f"REPO=https://github.com/backbar-dev/circuit.git\ngit -C \"$d\" checkout {SHA}\n")
        self.assertEqual([p.key for p in pins if p.kind == "ref"], [("ref", "backbar-dev", "circuit", SHA)])
        self.assertEqual(cpr.extract_text("x.sh", f"git checkout {SHA}\n"), [])

    def test_gomod(self):
        text = ("module github.com/backbar-dev/labctl\n\nrequire (\n\tgithub.com/backbar-dev/circuit v0.30.0\n"
                "\tgithub.com/uppertoe/thing/v2 v2.0.0-20261201000000-abcdef123456 // indirect\n\tgithub.com/other/x v1.0.0\n)\n")
        keys = [p.key for p in cpr.extract_text("go.mod", text)]
        self.assertEqual(keys, [("ref", "backbar-dev", "circuit", "v0.30.0"), ("ref", "uppertoe", "thing", "abcdef123456")])

    def test_urls(self):
        text = ("curl https://raw.githubusercontent.com/o/r/main/a.sh.\nsee https://github.com/o/r/blob/v1/x.md)\n"
                "https://github.com/o/r/releases/tag/v0.30.0 https://github.com/o/r/issues/1 https://raw.githubusercontent.com/o/r/${REF}/x\n")
        self.assertEqual(texts(cpr.extract_text("d.md", text)), sorted([
            "https://raw.githubusercontent.com/o/r/main/a.sh", "https://github.com/o/r/blob/v1/x.md",
            "https://github.com/o/r/releases/tag/v0.30.0"]))

    def test_placeholders_skipped(self):
        text = f"image: x@sha256:{'1' * 64}\n- uses: o/r@SCAFFOLD_COMMIT\n"
        self.assertEqual(cpr.extract_text("t.yml", text), [])

    def test_gateway_ref_uses_the_repository_selected_by_the_server(self):
        ref = f"gateway_ref: {SHA}  # guard suite\n"
        old = "uppertoe/vps-scaffold-auth"  # retired-term-ok: the default in older server files
        for text, repo in [(ref, old), (ref + "gateway_repo: 'backbar-dev/interlock'\n", "backbar-dev/interlock"),
                           ("gateway_repo: backbar-dev/interlock\n" + ref, "backbar-dev/interlock")]:
            pin, = cpr.extract_text("server-files/.scaffold-server.yml", text)
            self.assertEqual(pin.key, ("ref", *repo.split("/"), SHA))
            self.assertEqual(pin.line, 1 if text.startswith("gateway_ref") else 2)
        self.assertEqual(cpr.extract_text("notes.md", ref), [])
        self.assertEqual(cpr.extract_text(".scaffold-server.yml", ref + "gateway_repo: other/project\n"), [])

    def test_submodule_gitlink(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a],
                               check=True, capture_output=True)
            git("init", "-q")
            pathlib.Path(d, ".gitmodules").write_text('[submodule "s"]\n\tpath = sub\n\turl = https://github.com/o/r.git\n')
            git("update-index", "--add", "--cacheinfo", f"160000,{SHA},sub")
            git("add", ".gitmodules")
            git("commit", "-qm", "x")
            pins = cpr.extract_gitlinks(d)
            self.assertEqual([p.key for p in pins], [("ref", "o", "r", SHA)])
            self.assertEqual((pins[0].file, pins[0].line), (".gitmodules", 2))


class Running(unittest.TestCase):
    def go(self, pins, stub, rules=(), strict=False):
        out, err = io.StringIO(), io.StringIO()
        code = cpr.run(pins, stub, rules, strict, out, err)
        return code, out.getvalue(), err.getvalue()

    def pins(self):
        return cpr.extract_text("a.yml", "- uses: o/good@v1\n- uses: o/bad@v2\n- uses: o/good@v1\n")

    def test_all_resolve_exits_zero(self):
        code, out, _ = self.go(self.pins(), Stub())
        self.assertEqual(code, 0)
        self.assertIn("0 dangling", out)

    def test_missing_gateway_commit_fails_the_pin_check(self):
        text = f"gateway_repo: backbar-dev/interlock\ngateway_ref: {SHA}\n"
        pins = cpr.extract_text(".scaffold-server.yml", text)
        code, out, err = self.go(pins, Stub(default=(cpr.DANGLING, "missing commit")))
        self.assertEqual(code, 1)
        self.assertIn(f".scaffold-server.yml:2: backbar-dev/interlock@{SHA}", out + err)

    def test_dangling_exits_one_and_names_the_line(self):
        stub = Stub({("ref", "o", "bad", "v2"): (cpr.DANGLING, "no such tag")})
        code, out, _ = self.go(self.pins(), stub)
        self.assertEqual(code, 1)
        self.assertIn("a.yml:2: o/bad@v2 does not resolve (no such tag)", out)

    def test_network_error_is_a_warning_unless_strict(self):
        stub = Stub({("ref", "o", "bad", "v2"): (cpr.ERROR, "timed out")})
        code, out, err = self.go(self.pins(), stub)
        self.assertEqual(code, 0)
        self.assertIn("warning: o/bad@v2 could not be checked (timed out)", err)
        self.assertNotIn("does not resolve", out)
        self.assertEqual(self.go(self.pins(), stub, strict=True)[0], 1)

    def test_dangling_beats_warning(self):
        stub = Stub({("ref", "o", "bad", "v2"): (cpr.DANGLING, "gone"), ("ref", "o", "good", "v1"): (cpr.ERROR, "x")})
        self.assertEqual(self.go(self.pins(), stub)[0], 1)

    def test_results_are_cached_per_run(self):
        stub = Stub()
        self.go(self.pins(), stub)
        self.assertEqual(len(stub.calls), 2)

    def test_resolver_crash_is_a_warning(self):
        class Boom:
            def check(self, key):
                raise RuntimeError("bug")
        code, _, err = self.go(self.pins(), Boom())
        self.assertEqual(code, 0)
        self.assertIn("RuntimeError", err)

    def test_allow_list_skips_with_pattern(self):
        stub = Stub(default=(cpr.DANGLING, "gone"))
        code, out, _ = self.go(self.pins(), stub, [("o/*", "fixture")])
        self.assertEqual(code, 0)
        self.assertEqual(stub.calls, [])
        code, _, _ = self.go(self.pins(), stub, [("a.yml:o/bad@*", "fixture")])
        self.assertEqual(code, 1)


class AllowFile(unittest.TestCase):
    def test_load(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "allow")
            pathlib.Path(f).write_text("# c\n\nfoo/*  because reasons\n")
            self.assertEqual(cpr.load_allow(f), [("foo/*", "because reasons")])
            pathlib.Path(f).write_text("foo/*\n")
            with self.assertRaises(ValueError):
                cpr.load_allow(f)


class RepoTree(unittest.TestCase):
    def test_real_allow_list_on_this_tree_finds_nothing_unexpected(self):
        """CI-equivalent: real script, real allow-list, resolver stubbed to succeed."""
        stub = Stub()
        out, err = io.StringIO(), io.StringIO()
        rules = cpr.load_allow(str(ROOT / ".github/pins-allow.txt"))
        pins = cpr.extract(str(ROOT))
        code = cpr.run(pins, stub, rules, True, out, err)
        self.assertEqual((code, err.getvalue()), (0, ""))
        for kind, *rest in stub.calls:
            self.assertNotRegex(" ".join(rest), r"(?:^|[ /@])(?:o/r|example)\b|0123456789abcdef0123")


class GhcrDenial(unittest.TestCase):
    IMG = f"ghcr.io/backbar-dev/nope:1@{DIGEST}"
    CH = {"Www-Authenticate": 'Bearer realm="https://ghcr.io/token",service="ghcr.io"'}

    def run_image(self, img, tstatus, tbody=None, mstatus=200, owners=("backbar-dev",)):
        orig = cpr.http, cpr.fetch_token
        calls = iter([(401, self.CH), (mstatus, {})])
        cpr.http = lambda *a, **k: next(calls)
        cpr.fetch_token = lambda url: (tstatus, tbody if tbody is not None else {"token": "t"})
        try:
            return cpr.resolve_image(img, owners)
        finally:
            cpr.http, cpr.fetch_token = orig

    def test_403_for_public_owner_is_dangling(self):
        st, why = self.run_image(self.IMG, 403, {"errors": [{"code": "DENIED"}]})
        self.assertEqual(st, cpr.DANGLING)
        self.assertIn("no such public package", why)

    def test_denied_body_with_200_for_public_owner_is_dangling(self):
        self.assertEqual(self.run_image(self.IMG, 200, {"errors": [{"code": "DENIED"}]})[0], cpr.DANGLING)

    def test_403_for_other_owner_is_a_warning(self):
        self.assertEqual(self.run_image(f"ghcr.io/someone/x:1@{DIGEST}", 403)[0], cpr.ERROR)

    def test_403_for_public_owner_off_ghcr_is_a_warning(self):
        self.assertEqual(self.run_image(f"example.com/backbar-dev/x@{DIGEST}", 403)[0], cpr.ERROR)

    def test_token_then_manifest_401_is_a_warning(self):
        self.assertEqual(self.run_image(self.IMG, 200, mstatus=401)[0], cpr.ERROR)

    def test_token_then_manifest_404_is_dangling(self):
        self.assertEqual(self.run_image(self.IMG, 200, mstatus=404)[0], cpr.DANGLING)

    def test_token_then_manifest_ok(self):
        self.assertEqual(self.run_image(self.IMG, 200)[0], cpr.OK)


class Helpers(unittest.TestCase):
    def test_split_image(self):
        self.assertEqual(cpr.split_image(f"ghcr.io/o/a:1@{DIGEST}"), ("ghcr.io", "o/a", DIGEST))
        self.assertEqual(cpr.split_image(f"redis:7@{DIGEST}"), ("registry-1.docker.io", "library/redis", DIGEST))
        self.assertEqual(cpr.split_image(f"grafana/grafana@{DIGEST}")[:2], ("registry-1.docker.io", "grafana/grafana"))


if __name__ == "__main__":
    unittest.main()
