#!/usr/bin/env python3
"""Tests for the coverage extractor and check (scripts/coverage/).

    python3 scripts/coverage/test_coverage.py

The extractor runs on this Machine tree and on a small Interlock written
here, so the test needs no network and no Interlock checkout.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"coverage_{name}", HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


extract = load("extract")
check = load("check")

CONFIG_GO = '''\
package config

var RetiredSettings = []struct{ Name, Why string }{
	{"OLD_THING", "OLD_THING is no longer read, so remove it."},
}

var demoRetired = []string{"DEMO_GONE"}

func Load() {
	a := getenv("SESSION_TTL", "1h")
	b, _ := getbool("TOTP_ENABLED", false)
	rates := []rate{
		{"RATELIMIT_PER_IP", &c.RateLimitPerIP, RateLimit{60, 0}},
	}
	d := os.Getenv("DEMO_DOMAIN")
	_ = FeedTokenEnv("x")
}

func FeedTokenEnv(group string) string {
	return "GROUP_FEED_TOKEN_" + strings.ToUpper(group)
}

func MemberReaderTokenEnv(app string) string {
	return "MEMBER_READER_TOKEN_" + strings.ToUpper(app)
}

func MemberReaderNextTokenEnv(app string) string {
	return MemberReaderTokenEnv(app) + "_NEXT"
}
'''

SERVER_GO = '''\
package server

const signedInPath = "/signed-in"

const (
	headerApp   = "X-Auth-App"
	headerRoles = "Remote-Roles"
)

func (s *Server) routes(mux *http.ServeMux) {
	mux.HandleFunc("GET /verify", s.handleVerify)
	mux.HandleFunc("GET "+signedInPath, s.handleSignedIn)
	mux.HandleFunc("/smoke-session", s.handleSmoke)
}

func (s *Server) admit(w http.ResponseWriter, r *http.Request) {
	app := r.Header.Get(headerApp)
	h := w.Header()
	h["Remote-User"] = []string{"x"}
	h[headerRoles] = []string{"y"}
	w.Header().Set("Content-Type", "text/plain")
	blankIdentity(w, "Remote-Assertion")
	for _, k := range []string{"X-Real-Ip", "Forwarded"} {
		r.Header.Del(k)
	}
}

func blankIdentity(w http.ResponseWriter, names ...string) {
	for _, n := range names {
		w.Header()[n] = []string{""}
	}
}

const knownDeviceCookie = "vps_auth_device"
'''

MANIFEST_GO = '''\
package roles

const (
	lineLabel = "@label"
	linePath  = "@path"
)
'''

CATALOGUE = '''\
# guard-contract: 3
(role) {
	forward_auth auth:8080 {
		header_up X-Auth-App "{args[0]}"
		copy_headers Remote-User
	}
}

(strip_public) {
	request_header -Remote-Groups
	request_header -*_*
}
'''

MAIN_GO = '''\
package main

func main() {
	os.Exit(run(os.Getenv("LISTEN_ADDR")))
}

func runSeed(getenv func(string) string) {
	_ = getenv("SEED_ALLOW")
}
'''


def make_interlock(base: Path) -> Path:
    il = base / "interlock"
    for rel, text in (("internal/config/config.go", CONFIG_GO),
                      ("internal/config/config_test.go", 'x := getenv("TEST_ONLY", "")\n'),
                      ("internal/server/server.go", SERVER_GO),
                      ("internal/roles/manifest.go", MANIFEST_GO),
                      ("deploy/auth.caddy", CATALOGUE),
                      ("main.go", MAIN_GO)):
        p = il / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return il


def names(found, component, kind):
    return {n for (c, k, n) in found.items if c == component and k == kind}


class ExtractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.il = make_interlock(Path(cls.tmp.name))
        cls.found = extract.extract(ROOT, cls.il)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_settings(self):
        got = names(self.found, "interlock", "setting")
        for want in ("SESSION_TTL", "TOTP_ENABLED", "RATELIMIT_PER_IP", "DEMO_DOMAIN",
                     "GROUP_FEED_TOKEN_<GROUP>", "MEMBER_READER_TOKEN_<APP>",
                     "MEMBER_READER_TOKEN_<APP>_NEXT", "LISTEN_ADDR", "SEED_ALLOW"):
            self.assertIn(want, got)
        self.assertNotIn("TEST_ONLY", got, "a test file's setting is not a setting")
        self.assertEqual(names(self.found, "interlock", "setting-retired"), {"OLD_THING", "DEMO_GONE"})

    def test_routes_resolve_constants_and_methods(self):
        self.assertEqual(names(self.found, "interlock", "route"),
                         {"GET /verify", "GET /signed-in", "ANY /smoke-session"})

    def test_manifest_keywords(self):
        self.assertEqual(names(self.found, "interlock", "manifest-line"), {"@label", "@path"})

    def test_headers(self):
        got = names(self.found, "interlock", "header")
        for want in ("X-Auth-App", "Remote-User", "Remote-Roles", "Remote-Assertion",
                     "X-Real-Ip", "Forwarded", "Remote-Groups", "*_*"):
            self.assertIn(want, got)
        self.assertNotIn("Content-Type", got, "HTTP mechanics are left out")
        unresolved = [c for c in self.found.consolidate if "cannot resolve" in c["why"]]
        self.assertEqual(unresolved, [], "loop variables and blankIdentity's parameter are resolved")

    def test_snippets_and_cookies(self):
        self.assertEqual(names(self.found, "interlock", "snippet"), {"role", "strip_public"})
        self.assertEqual(names(self.found, "interlock", "cookie"), {"vps_auth_device"})

    def test_machine_surfaces(self):
        markers = names(self.found, "machine", "marker")
        for want in ("scaffold-members", "scaffold-roles", "scaffold-egress-open",
                     "scaffold-app-uid-shared", "scaffold-lint: public", "scaffold-lint: open-path"):
            self.assertIn(want, markers)
        self.assertNotIn("scaffold-server", markers, ".scaffold-server.yml is a file, not a marker")
        self.assertIn("@contract", names(self.found, "machine", "manifest-line"))
        self.assertIn(".generated/caddy/route-access.tsv", names(self.found, "machine", "generated-file"))
        self.assertIn("<app>_members", names(self.found, "machine", "network"))
        snippets = names(self.found, "machine", "snippet")
        self.assertIn("role_redir", snippets)
        self.assertNotIn("sys", snippets, "a Python import is not a Caddy import")

    def test_deterministic(self):
        again = extract.extract(ROOT, self.il)
        self.assertEqual(again.items, self.found.items)
        self.assertEqual(again.consolidate, self.found.consolidate)


HEADER = "\t".join(check.COLUMNS)


def table(*rows: str) -> list[dict[str, str]]:
    with tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False) as f:
        f.write("# comment\n" + HEADER + "\n" + "".join(r + "\n" for r in rows))
    out, problems = check.read_table(Path(f.name))
    Path(f.name).unlink()
    assert not problems, problems
    return out


def row(id_, comp, kind, name, status="covered", spec="A3", outcome="undecided", chk="code", audit=""):
    return "\t".join([id_, comp, kind, name, "x", "yes", status, spec, outcome, chk, audit, ""])


SECTIONS = {"A3", "A10.2"}


class CheckTest(unittest.TestCase):
    def found(self, *keys):
        return {k: {"f:1"} for k in keys}

    def test_agreement(self):
        rows = table(row("CV-001", "interlock", "setting", "A"),
                     row("CV-002", "interlock", "route", "* /admin*"))
        found = self.found(("interlock", "setting", "A"), ("interlock", "route", "GET /admin/x"))
        self.assertEqual(check.validate(rows, SECTIONS, False), [])
        self.assertEqual(check.compare(rows, found), [])

    def test_code_without_row_fails(self):
        rows = table(row("CV-001", "interlock", "setting", "A"))
        problems = check.compare(rows, self.found(("interlock", "setting", "A"), ("interlock", "setting", "B")))
        self.assertEqual(len(problems), 1)
        self.assertIn('"B"', problems[0])

    def test_row_without_code_fails_unless_spec_only(self):
        rows = table(row("CV-001", "interlock", "setting", "A"),
                     row("CV-002", "interlock", "setting", "GONE"),
                     row("CV-003", "interlock", "setting", "SPEC", chk="spec-only"),
                     row("CV-004", "machine", "label", "x.y", chk="outside"))
        problems = check.compare(rows, self.found(("interlock", "setting", "A")))
        self.assertEqual(len(problems), 1)
        self.assertIn("CV-002", problems[0])

    def test_spec_only_row_the_code_has_fails(self):
        rows = table(row("CV-001", "interlock", "setting", "A", chk="spec-only"))
        problems = check.compare(rows, self.found(("interlock", "setting", "A")))
        self.assertTrue(any("set check to code" in p for p in problems))

    def test_glob_that_matches_nothing_fails(self):
        rows = table(row("CV-001", "interlock", "route", "* /team*"))
        self.assertEqual(len(check.compare(rows, {})), 1)

    def test_longest_glob_wins(self):
        rows = table(row("CV-001", "interlock", "route", "* /admin*"),
                     row("CV-002", "interlock", "route", "* /admin/break*"))
        found = self.found(("interlock", "route", "GET /admin/x"), ("interlock", "route", "GET /admin/break/1"))
        self.assertEqual(check.compare(rows, found), [])

    def test_missing_section_fails(self):
        rows = table(row("CV-001", "interlock", "setting", "A", spec="A99"))
        self.assertTrue(any("A99" in p for p in check.validate(rows, SECTIONS, False)))

    def test_malformed_rows_fail(self):
        rows = table(row("CV-001", "interlock", "setting", "A", status="maybe"),
                     row("CV-001", "interlock", "setting", "B"),
                     row("X-3", "interlock", "setting", "C"),
                     row("CV-004", "machine", "label", "D"),
                     row("CV-005", "interlock", "setting", "E", audit="item 3"))
        problems = check.validate(rows, SECTIONS, False)
        self.assertTrue(any("status" in p for p in problems))
        self.assertTrue(any("also used" in p for p in problems))
        self.assertTrue(any("CV- and three" in p for p in problems))
        self.assertTrue(any("must be outside" in p for p in problems))
        self.assertTrue(any("audit must" in p for p in problems))

    def test_require_outcomes(self):
        rows = table(row("CV-001", "interlock", "setting", "A"),
                     row("CV-002", "interlock", "setting", "B", outcome="describe"))
        self.assertEqual(check.validate(rows, SECTIONS, False), [])
        problems = check.validate(rows, SECTIONS, True)
        self.assertEqual(len(problems), 1)
        self.assertIn("CV-001", problems[0])

    def test_real_table_is_well_formed(self):
        rows, problems = check.read_table(ROOT / check.TABLE)
        self.assertEqual(problems, [])
        self.assertEqual(check.validate(rows, check.spec_sections(ROOT / check.SPEC), False), [])

    def test_pin_is_one_commit(self):
        self.assertRegex(check.pinned_interlock(ROOT), r"^[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main(verbosity=1)
