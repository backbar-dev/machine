#!/usr/bin/env python3
"""Tests for the coverage extractor and check (scripts/coverage/).

    python3 scripts/coverage/test_coverage.py

The extractor runs on a copy of this Machine tree and on a small Interlock
module written here, so the test needs Go and no network.

PlantTest is the regression test for the attack review of Machine #65: each
plant is a form of mechanism the first extractor missed or let through, and
each must make the check fail with its own message.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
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

INTERLOCK = {
    "go.mod": "module example.com/il\n\ngo 1.22\n",
    "internal/config/parse.go": '''
        package config

        import "os"

        func getenv(key, def string) string {
        	if v, ok := os.LookupEnv(key); ok {
        		return v
        	}
        	return def
        }

        func getbool(key string, def bool) bool { return getenv(key, "") == "true" || def }
        ''',
    "internal/config/config.go": '''
        package config

        import (
        	"os"
        	"strings"
        )

        type rate struct {
        	key string
        	def int
        }

        var RetiredSettings = []struct{ Name, Why string }{
        	{"OLD_THING", "OLD_THING is no longer read, so remove it."},
        }

        func rateLimits() []rate {
        	return []rate{{"RATELIMIT_PER_IP", 60}, {"", 0}}
        }

        func Load() {
        	_ = getenv("SESSION_TTL", "1h")
        	_ = getbool("TOTP_ENABLED", false)
        	for _, r := range rateLimits() {
        		if r.key != "" {
        			_ = getenv(r.key, "")
        		}
        	}
        	for _, r := range RetiredSettings {
        		if os.Getenv(r.Name) != "" {
        			panic(r.Why)
        		}
        	}
        	_ = os.Getenv(FeedTokenEnv("x"))
        }

        func FeedTokenEnv(group string) string {
        	return "GROUP_FEED_TOKEN_" + strings.ToUpper(group)
        }
        ''',
    "internal/config/config_test.go": '''
        package config

        func init() { _ = getenv("TEST_ONLY", "") }
        ''',
    "internal/email/email.go": "package email\n",
    "internal/server/server.go": '''
        package server

        import "net/http"

        const signedInPath = "/signed-in"

        const (
        	headerApp   = "X-Auth-App"
        	headerRoles = "Remote-Roles"
        )

        type Server struct{ secure bool }

        func (s *Server) routes(mux *http.ServeMux) {
        	mux.HandleFunc("GET /verify", s.handleVerify)
        	mux.HandleFunc("GET "+signedInPath, s.handleVerify)
        	mux.HandleFunc("GET /admin/one", s.handleVerify)
        	mux.HandleFunc("POST /admin/two", s.handleVerify)
        }

        func (s *Server) handleVerify(w http.ResponseWriter, r *http.Request) {
        	_ = r.Header.Get(headerApp)
        	h := w.Header()
        	h["Remote-User"] = []string{"x"}
        	h[headerRoles] = []string{"y"}
        	blankIdentity(w, "Remote-Assertion")
        	for _, k := range []string{"X-Real-Ip", "Forwarded"} {
        		r.Header.Del(k)
        	}
        	SetHostCookie(w, s.secure, "vps_auth_device", "v")
        }

        func blankIdentity(w http.ResponseWriter, names ...string) {
        	for _, n := range names {
        		w.Header()[n] = []string{""}
        	}
        }

        func HostCookie(secure bool, base string) string {
        	if secure {
        		return "__Host-" + base
        	}
        	return base
        }

        func SetHostCookie(w http.ResponseWriter, secure bool, name, value string) {
        	http.SetCookie(w, &http.Cookie{Name: HostCookie(secure, name), Value: value})
        }
        ''',
    "internal/roles/manifest.go": '''
        package roles

        const (
        	lineLabel = "@label"
        	linePath  = "@path"
        )
        ''',
    "deploy/auth.caddy": '''
        # guard-contract: 3
        (role) {
        	forward_auth auth:8080 {
        		header_up X-Auth-App "{args[0]}"
        		copy_headers Remote-User Remote-Email
        	}
        }

        (strip_public) {
        	request_header -Remote-Groups
        	request_header -*_*
        }
        ''',
    "main.go": '''
        package main

        import "os"

        func main() {
        	_ = os.Getenv("LISTEN_ADDR")
        	runSeed(os.Getenv)
        }

        func runSeed(getenv func(string) string) {
        	_ = getenv("SEED_ALLOW")
        }
        ''',
}

# Each plant: the files it adds or appends to, and the text the check's
# failure must hold. Paths under interlock/ go into the Interlock module,
# the rest into the copy of Machine.
PLANTS = {
    "os.Getenv in internal/email": (
        {"interlock/internal/email/plant.go": '''
            package email

            import "os"

            func From() string { return os.Getenv("PLANT_EMAIL") }
            '''},
        '"PLANT_EMAIL"'),
    "os.Getenv in cmd/": (
        {"interlock/cmd/plant/main.go": '''
            package main

            import "os"

            func main() { _ = os.Getenv("PLANT_CMD") }
            '''},
        '"cmd/plant: PLANT_CMD"'),
    "os.Getenv in a root file": (
        {"interlock/plant_root.go": '''
            package main

            import "os"

            func init() { _ = os.Getenv("PLANT_ROOT") }
            '''},
        '"PLANT_ROOT"'),
    "a route on admin.HandleFunc, written over several lines": (
        {"interlock/internal/server/plant_routes.go": '''
            package server

            import (
            	"net/http"
            	"os"
            )

            func plantRoutes() {
            	admin := http.NewServeMux()
            	admin.HandleFunc(
            		"GET /plant-admin",
            		func(http.ResponseWriter, *http.Request) {},
            	)
            	m := http.NewServeMux()
            	m.HandleFunc("GET /plant-m", nil)
            	http.HandleFunc("GET /plant-global", nil)
            	admin.HandleFunc("GET /admin/three", nil)
            	reg(m, os.Args[1])
            }

            func reg(mux *http.ServeMux, pattern string) { mux.HandleFunc(pattern, nil) }
            '''},
        '"GET /plant-admin"'),
    "a route on m.HandleFunc": ({}, '"GET /plant-m"'),
    "a route on http.HandleFunc": ({}, '"GET /plant-global"'),
    "a new /admin/ route behind the wildcard": ({}, "stands for 2 routes, and 3 routes under /admin/"),
    "a route whose pattern is not a constant": ({}, "the route name is not a constant"),
    "hdr := w.Header(); hdr.Set": (
        {"interlock/internal/server/plant_headers.go": '''
            package server

            import "net/http"

            func plantHeaders(w http.ResponseWriter, r *http.Request) {
            	hdr := w.Header()
            	hdr.Set("X-Plant-Hdr", "1")
            	_ = http.Header{"X-Plant-Lit": nil}
            	w.Header().Set(r.URL.Query().Get("h"), "x")
            	http.SetCookie(w, &http.Cookie{Name: "plant_cookie"})
            	SetHostCookie(w, true, "plant_helper", "")
            }
            '''},
        '"X-Plant-Hdr"'),
    "an http.Header literal": ({}, '"X-Plant-Lit"'),
    "a header whose name is not a constant": ({}, "the header name is not a constant"),
    "an http.Cookie literal": ({}, '"plant_cookie"'),
    "a cookie set through SetHostCookie": ({}, '"__Host-plant_helper"'),
    "a manifest keyword with a digit, and one followed by a space": (
        {"interlock/internal/roles/plant.go": '''
            package roles

            var plantLines = []string{"@plant2\\tapp", "@plantsp app"}
            '''},
        '"@plant2"'),
    "a manifest keyword followed by a space": ({}, '"@plantsp"'),
    "os.Getenv kept in a variable, which only the tripwire sees": (
        {"interlock/internal/server/plant_trip.go": '''
            package server

            import "os"

            var readEnv = os.Getenv

            func plantTrip() string { return readEnv("PLANT_HIDDEN") }
            '''},
        "internal/server/plant_trip.go:5: the line names a mechanism"),
    "a marker in ansible/": (
        # The name is joined here so that this file does not carry it.
        {"ansible/roles/plant/tasks/main.yml": "- name: plant\n  # scaffold" + "-plantmark\n  debug: {}\n"},
        '"scaffold' + '-plantmark" is not in the marker registry'),
    "a Python renderer writing through os.path.join and pathlib": (
        {"docker/render-app-links.py": '''

            def _plant(out_dir):
                import pathlib
                open(os.path.join(out_dir, "plant-out.json"), "w")
                (pathlib.Path(out_dir) / "plant-path.tsv").write_text("")
            '''},
        '".generated/caddy/plant-out.json"'),
    "pathlib output": ({}, '".generated/caddy/plant-path.tsv"'),
    "a manifest line a renderer writes": (
        {"docker/render-app-roles.sh": "\nprintf '@plantline\\t%s\\n' x\n"},
        '"@plantline"'),
}


def write_tree(base: Path, files: dict[str, str], append: bool = False) -> None:
    for rel, text in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        text = textwrap.dedent(text).lstrip("\n")
        if append and p.exists():
            p.write_text(p.read_text() + text)
        else:
            p.write_text(text)


def names(found, component, kind):
    return {n for (c, k, n) in found.items if c == component and k == kind}


class Fixture:
    """A copy of Machine and the small Interlock, with a table that agrees."""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.machine = base / "machine"
        shutil.copytree(ROOT, self.machine, ignore=shutil.ignore_patterns(".git", "__pycache__", ".coverage-interlock"))
        self.il = base / "interlock"
        write_tree(self.il, INTERLOCK)
        self.found = extract.extract(self.machine, self.il)
        self.write_table()

    def write_table(self) -> None:
        rows, n = [], 1
        admin = 0
        for (c, k, name) in sorted(self.found.items):
            if k == "route" and " /admin/" in name:
                admin += 1
                continue
            rows.append([c, k, name, "x", "code"])
        if admin:
            rows.append(["interlock", "route", f"* /admin/* [{admin}]", "x", "code"])
        for p in self.found.problems:
            rows.append([p["component"], p["kind"], "built at run time", p["where"], "dynamic"])
        out = ["\t".join(check.COLUMNS)]
        for c, k, name, where, chk in rows:
            out.append("\t".join([f"CV-{n:03d}", c, k, name, where, "yes", "covered", "", "undecided", chk, "", ""]))
            n += 1
        (self.machine / check.TABLE).write_text("\n".join(out) + "\n")

    def run(self) -> tuple[int, str]:
        r = subprocess.run([sys.executable, str(self.machine / "scripts/coverage/check.py"),
                            "--machine", str(self.machine), "--interlock", str(self.il)],
                           capture_output=True, text=True)
        return r.returncode, r.stderr

    def cleanup(self) -> None:
        self.tmp.cleanup()


class ExtractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        cls.found = cls.fx.found

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def test_settings(self):
        got = names(self.found, "interlock", "setting")
        self.assertEqual(got, {"SESSION_TTL", "TOTP_ENABLED", "RATELIMIT_PER_IP", "LISTEN_ADDR", "SEED_ALLOW"})
        self.assertEqual(names(self.found, "interlock", "setting-retired"), {"OLD_THING"})

    def test_a_name_built_at_run_time_is_a_problem(self):
        where = {p["where"] for p in self.found.problems if p["component"] == "interlock"}
        text = textwrap.dedent(INTERLOCK["internal/config/config.go"]).lstrip("\n").splitlines()
        line = next(n for n, l in enumerate(text, 1) if "FeedTokenEnv(\"x\")" in l)
        self.assertEqual(where, {f"internal/config/config.go:{line}"})

    def test_routes(self):
        self.assertEqual(names(self.found, "interlock", "route"),
                         {"GET /verify", "GET /signed-in", "GET /admin/one", "POST /admin/two"})

    def test_manifest_keywords(self):
        self.assertEqual(names(self.found, "interlock", "manifest-line"), {"@label", "@path"})

    def test_headers(self):
        got = names(self.found, "interlock", "header")
        self.assertEqual(got, {"X-Auth-App", "Remote-User", "Remote-Roles", "Remote-Assertion", "X-Real-Ip",
                               "Forwarded", "Remote-Email", "Remote-Groups", "*_*"})

    def test_snippets_and_cookies(self):
        self.assertEqual(names(self.found, "interlock", "snippet"), {"role", "strip_public"})
        self.assertEqual(names(self.found, "interlock", "cookie"), {"__Host-vps_auth_device"})

    def test_machine_surfaces(self):
        markers = names(self.found, "machine", "marker")
        for want in ("scaffold-members", "scaffold-roles", "scaffold-egress-open",
                     "scaffold-app-uid-shared", "scaffold-lint: public", "scaffold-lint: open-path"):
            self.assertIn(want, markers)
        self.assertNotIn("scaffold-drift", markers, "the registry lists it as other")
        self.assertIn("@contract", names(self.found, "machine", "manifest-line"))
        self.assertIn(".generated/caddy/route-access.tsv", names(self.found, "machine", "generated-file"))
        self.assertIn("<app>_members", names(self.found, "machine", "network"))
        snippets = names(self.found, "machine", "snippet")
        self.assertIn("role_redir", snippets)
        self.assertNotIn("sys", snippets, "a Python import is not a Caddy import")

    def test_the_fixture_table_agrees(self):
        rc, err = self.fx.run()
        self.assertEqual(rc, 0, err)

    def test_deterministic(self):
        again = extract.extract(self.fx.machine, self.fx.il)
        self.assertEqual(again.items, self.found.items)
        self.assertEqual(again.problems, self.found.problems)


class PlantTest(unittest.TestCase):
    """Every plant from the review of #65 must fail the check."""

    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        rc, err = cls.fx.run()
        assert rc == 0, err
        for files, _ in PLANTS.values():
            il = {k[len("interlock/"):]: v for k, v in files.items() if k.startswith("interlock/")}
            m = {k: v for k, v in files.items() if not k.startswith("interlock/")}
            write_tree(cls.fx.il, il)
            write_tree(cls.fx.machine, m, append=True)
        cls.rc, cls.err = cls.fx.run()
        cls.fails = [l for l in cls.err.splitlines() if l.startswith("FAIL: ")]

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def test_the_check_exits_non_zero(self):
        self.assertEqual(self.rc, 1, self.err)

    def test_each_plant_fails(self):
        for label, (_, want) in PLANTS.items():
            with self.subTest(label):
                self.assertTrue(any(want in f for f in self.fails), f"{label}: no failure holds {want!r}\n{self.err}")


HEADER = "\t".join(check.COLUMNS)


def table(*rows: str) -> list[dict[str, str]]:
    with tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False) as f:
        f.write("# comment\n" + HEADER + "\n" + "".join(r + "\n" for r in rows))
    out, problems = check.read_table(Path(f.name))
    Path(f.name).unlink()
    assert not problems, problems
    return out


def row(id_, comp, kind, name, status="covered", spec="A3", outcome="undecided", chk="code", audit="", where="x"):
    return "\t".join([id_, comp, kind, name, where, "yes", status, spec, outcome, chk, audit, ""])


SECTIONS = {"A3", "A10.2"}


class CheckTest(unittest.TestCase):
    def found(self, *keys):
        return {k: {"f:1"} for k in keys}

    def test_agreement(self):
        rows = table(row("CV-001", "interlock", "setting", "A"),
                     row("CV-002", "interlock", "route", "* /admin* [1]"))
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

    def test_route_wildcard_count_must_match(self):
        rows = table(row("CV-001", "interlock", "route", "* /admin/* [2]"))
        found = self.found(("interlock", "route", "GET /admin/a"), ("interlock", "route", "GET /admin/b"),
                           ("interlock", "route", "GET /admin/c"))
        self.assertTrue(any("stands for 2 routes, and 3" in p for p in check.compare(rows, found)))
        self.assertTrue(any("stands for 2 routes, and 0" in p for p in check.compare(rows, {})))

    def test_route_wildcard_needs_a_count(self):
        rows = table(row("CV-001", "interlock", "route", "* /admin*"),
                     row("CV-002", "interlock", "route", "* /admin* [0]"))
        problems = check.validate(rows, SECTIONS, False)
        self.assertTrue(any("CV-001" in p and "[N]" in p for p in problems))
        self.assertTrue(any("CV-002" in p and "one route or more" in p for p in problems))

    def test_a_star_outside_routes_is_part_of_the_name(self):
        rows = table(row("CV-001", "interlock", "header", "X-*"))
        problems = check.compare(rows, self.found(("interlock", "header", "X-Foo")))
        self.assertTrue(any('"X-Foo"' in p for p in problems), "X-* hides nothing")
        self.assertTrue(any("CV-001" in p for p in problems), "and X-* itself is not in the code")

    def test_longest_wildcard_wins(self):
        rows = table(row("CV-001", "interlock", "route", "* /admin* [1]"),
                     row("CV-002", "interlock", "route", "* /admin/break* [1]"))
        found = self.found(("interlock", "route", "GET /admin/x"), ("interlock", "route", "GET /admin/break/1"))
        self.assertEqual(check.compare(rows, found), [])

    def test_unresolved_items_fail_without_a_dynamic_row(self):
        unresolved = [{"component": "interlock", "kind": "setting", "where": "a.go:3", "what": "x"},
                      {"component": "interlock", "kind": "header", "where": "b.go:9", "what": "y"}]
        rows = table(row("CV-001", "interlock", "setting", "built", chk="dynamic", where="a.go:3"),
                     row("CV-002", "interlock", "cookie", "stale", chk="dynamic", where="c.go:1"))
        problems = check.compare(rows, {}, unresolved)
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any("b.go:9" in p for p in problems))
        self.assertTrue(any("CV-002" in p and "reports nothing" in p for p in problems))

    def test_a_dynamic_row_must_name_a_line(self):
        rows = table(row("CV-001", "interlock", "setting", "built", chk="dynamic", where="a.go"))
        self.assertTrue(any("path:line" in p for p in check.validate(rows, SECTIONS, False)))

    def test_outside_and_external_rows(self):
        rows = table(row("CV-001", "machine", "label", "a", chk="outside", where="scripts/server/no-such-script"),
                     row("CV-002", "machine", "label", "b", chk="outside", where="scripts/coverage"),
                     row("CV-003", "machine", "label", "c", chk="external", where="server repository"),
                     row("CV-004", "machine", "label", "d", chk="external", where="backbar-dev/interlock:deploy/auth.caddy"))
        problems = check.validate(rows, SECTIONS, False, {"machine": ROOT})
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any("CV-001" in p and "does not exist" in p for p in problems))
        self.assertTrue(any("CV-003" in p and "owner/repo:path" in p for p in problems))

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
        machine_rows = [r for r in rows if r["component"] == "machine"]
        self.assertEqual(check.validate(machine_rows, check.spec_sections(ROOT / check.SPEC), False,
                                        {"machine": ROOT}), [])
        self.assertEqual(check.validate(rows, check.spec_sections(ROOT / check.SPEC), False), [])

    def test_pin_is_one_commit_everywhere(self):
        pin = check.pinned_interlock(ROOT)
        self.assertRegex(pin, r"^[0-9a-f]{40}$")
        fixture = (ROOT / "scripts/containment/fixture/apps/auth/docker-compose.yml").read_text()
        self.assertIn(f"interlock:sha-{pin}@sha256:", fixture)


if __name__ == "__main__":
    unittest.main(verbosity=1)
