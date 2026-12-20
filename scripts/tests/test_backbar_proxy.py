#!/usr/bin/env python3
"""Tests for scripts/server/backbarproxy.py, which writes a copy's Caddy site
from its backbar.yaml and backbar-decisions.yaml (A3, A9).

    python3 scripts/tests/test_backbar_proxy.py

The tests read the rendered text the way Caddy does: they find the owner
whose expression matches the raw request target, then the first handle in it
whose method and expression match, then the group handler that handle
records, and they read that handler's gate. Nothing here asks the renderer
which route it meant, so a fault in the text cannot hide behind the code
that wrote it. When docker is on PATH, the rendered bundle is also loaded by
the pinned Caddy (caddy validate).
"""
from __future__ import annotations

import copy as copylib
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "spec" / "backbar-yaml" / "v1" / "examples" / "valid"
CADDY = "caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0"


def load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / "server" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = load("backbarlib")
P = load("backbarproxy")
CEL = re.compile(r'\{http\.request\.orig_uri\}\.matches\("((?:[^"\\]|\\.)*)"\)')


def example(name):
    d = L.read_file(EXAMPLES / f"{name}.backbar.yaml")
    dp = EXAMPLES / f"{name}.backbar-decisions.yaml"
    x = L.read_file(dp) if dp.exists() else None
    if x is None:
        hooks = [{"path": r["path"], "methods": r["methods"], "check": {"header": "X-Hook-Token"}, "why": "w"}
                 for r in d["routes"] if r["who"] == "webhook"]
        x = {"grants": {"webhooks": hooks}} if hooks else None
    return d, x


def render(d, x, copy="copy"):
    assert not L.route_rules(d, x), L.route_rules(d, x)
    return P.site(L, copy, d, x, copy)[0]


class Site:
    """The rendered site, read as Caddy reads it."""

    def __init__(self, text):
        self.text = text
        self.lines = text.split("\n")
        self.owners = self._owners()
        self.groups = self._groups()

    def _owners(self):
        lines = self.lines
        start = next(i for i, l in enumerate(lines) if l.startswith("\t\t@backbar_reserved "))
        i = lines.index("\t\troute {", start) + 1
        owners = []
        while lines[i] != "\t\t}":
            m = re.match(r"^\t\t@o(\d+) expression `(.*)`$", lines[i])
            assert m, lines[i]
            exprs = CEL.findall(m.group(2))
            assert exprs and " || ".join(P.cel(e) for e in exprs) == m.group(2), m.group(2)
            i += 2
            if lines[i] == "\t\t\trespond 404":
                owners.append((exprs, "shadow", [], False))
                i += 2
                continue
            assert lines[i] == "\t\t\troute {"
            i += 1
            handles, has405 = [], False
            while lines[i] != "\t\t\t}":
                ms = rx = None
                if lines[i].startswith("\t\t\t\t@"):
                    i += 1
                    while lines[i] != "\t\t\t\t}":
                        s = lines[i].strip()
                        if s.startswith("method "):
                            ms = s.split()[1:]
                        else:
                            rx = CEL.findall(s)[0]
                        i += 1
                    i += 1
                i += 1
                s = lines[i].strip()
                if s == "respond 405":
                    has405 = True
                else:
                    handles.append((ms, rx, re.fullmatch(r"vars bb_g (g\d+)", s).group(1)))
                i += 2
            i += 2
            owners.append((exprs, "routes", handles, has405))
        return owners

    def _groups(self):
        out = {}
        for i, l in enumerate(self.lines):
            m = re.match(r"^\t\t@bb_(g\d+) vars bb_g g\d+$", l)
            if m:
                body = []
                for l2 in self.lines[i + 2:]:
                    if l2 == "\t\t}":
                        break
                    body.append(l2)
                out[m.group(1)] = "\n".join(body)
        return out

    def who(self, g):
        """Who the group's handler admits, read from its steps."""
        b = self.groups[g]
        if "\n\t\t\t\trespond 403\n" in b + "\n" and "reverse_proxy" not in b:
            return "platform"
        if "unsigned" in b:
            return "webhook"
        m = re.search(r'header_up X-Auth-Role "([^"]+)"', b)
        if m:
            readers = re.search(r'header_up X-Auth-Readers "([^"]+)"', b).group(1)
            return m.group(1) + ("" if readers == "person" else f" [{readers}]")
        assert "import strip_public" in b
        return "public"

    def answer(self, target, method):
        """What the site does with a request: 400 at the path rule, 404 for a
        webhook's other spellings, 405, the fallback, or the who of the route."""
        for name in ("backbar_path", "backbar_override"):
            line = next(l for l in self.lines if l.startswith(f"\t\t@{name} expression"))
            refused = False
            for part in re.findall(r'(!?)\{http\.request\.orig_uri\}\.matches\("((?:[^"\\]|\\.)*)"\)', line):
                hit = bool(re.search(part[1], target))
                refused = refused or (hit if not part[0] else not hit)
            if refused:
                return "400"
        for exprs, kind, handles, has405 in self.owners:
            if not any(re.search(e, target) for e in exprs):
                continue
            if kind == "shadow":
                return "404"
            for ms, rx, g in handles:
                if (ms is None or method in ms) and (rx is None or re.search(rx, target)):
                    return self.who(g)
            return "405" if has405 else "nothing"
        return "fallback"


def site_of(routes, roles=(), hooks=None, grants=None):
    d = {"routes": routes, "roles": [{"name": r, "label": r.title(), **({"card": True} if c else {})} for r, c in roles],
         "site": {}}
    g = dict(grants or {})
    if hooks:
        g["webhooks"] = hooks
    return Site(render(d, {"grants": g}))


class Dispatch(unittest.TestCase):
    def test_every_valid_example_renders_with_the_path_rule_before_any_owner(self):
        n = 0
        for path in sorted(EXAMPLES.rglob("*.backbar.yaml")):
            name = path.name[:-len(".backbar.yaml")]
            if path.parent != EXAMPLES:
                continue
            d, x = example(name)
            text = render(d, x)
            lines = text.split("\n")
            first_owner = next(i for i, l in enumerate(lines) if l.startswith("\t\t@o1 "))
            for rule in ("respond @backbar_path 400", "respond @backbar_override 400"):
                self.assertLess(lines.index("\t\t" + rule), first_owner, name)
            self.assertIn("\t\trequest_header -X-HTTP-Method-Override", lines[:first_owner])
            # Every owner and route is matched by a case-sensitive expression on
            # the raw target, never by Caddy's path matcher, which folds case.
            for l in lines[first_owner:]:
                self.assertNotRegex(l.strip(), r"^(@\S+ )?path ", name)
            Site(text)
            n += 1
        self.assertGreater(n, 30)

    def test_a_guarded_opening_answers_405_and_only_its_exact_address(self):
        s = Site(render(*example("role-opening")))
        self.assertEqual(s.answer("/admin/team", "GET"), "user")
        self.assertEqual(s.answer("/admin/team", "HEAD"), "user")
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            self.assertEqual(s.answer("/admin/team", method), "405", method)
        for loose in ("/admin/Team", "/ADMIN/TEAM", "/admin/team/", "/admin/team.json", "/admin/teams"):
            self.assertEqual(s.answer(loose, "GET"), "admin", loose)
        self.assertEqual(s.answer("/admin/team/x", "GET"), "user")
        self.assertEqual(s.answer("/admin/team/x", "POST"), "405")
        self.assertEqual(s.answer("/admin/x", "POST"), "admin")
        self.assertEqual(s.answer("/elsewhere", "GET"), "user")
        self.assertEqual(s.answer("/elsewhere", "POST"), "405")

    def test_the_root_opening_answers_slash_alone(self):
        s = Site(render(*example("root-opening")))
        self.assertEqual(s.answer("/", "GET"), "public")
        self.assertEqual(s.answer("/?q=1", "GET"), "public")
        self.assertEqual(s.answer("/", "POST"), "405")
        self.assertEqual(s.answer("/index.html", "GET"), "user")
        self.assertEqual(s.answer("/x", "GET"), "user")

    def test_a_card_page_that_is_an_opening_answers_its_exact_spelling(self):
        s = Site(render(*example("card-page-opening")))
        self.assertEqual(s.answer("/admin/team", "GET"), "user [card,person]")
        for loose in ("/admin/TEAM", "/admin/team/", "/admin/team.json"):
            self.assertEqual(s.answer(loose, "GET"), "admin", loose)
        self.assertEqual(s.answer("/admin/team", "DELETE"), "405")

    def test_a_card_page_that_is_not_an_opening_answers_its_class(self):
        s = site_of([{"path": "/**", "methods": ["GET", "POST"], "who": "user"},
                     {"path": "/ward", "methods": ["GET"], "who": "nurse", "card_page": "Ward board"}],
                    roles=[("nurse", True)], grants={"readers": {"card": {"why": "w"}}})
        for spelling in ("/ward", "/WARD", "/ward/", "/Ward.json"):
            self.assertEqual(s.answer(spelling, "GET"), "nurse [card,person]", spelling)
        self.assertEqual(s.answer("/ward", "POST"), "405")
        self.assertEqual(s.answer("/x", "POST"), "user [card,person]")

    def test_an_opening_card_page_leaves_its_loose_spellings_to_the_folder(self):
        s = site_of([{"path": "/**", "methods": ["GET", "POST"], "who": "admin"},
                     {"path": "/ward", "methods": ["GET"], "who": "user", "card_page": "Ward board"}],
                    roles=[("admin", False)], grants={"readers": {"card": {"why": "w"}}})
        self.assertEqual(s.answer("/ward", "GET"), "user [card,person]")
        self.assertEqual(s.answer("/WARD", "GET"), "admin")
        self.assertEqual(s.answer("/ward/", "GET"), "admin")
        self.assertEqual(s.answer("/ward", "PUT"), "405")

    def test_a_printed_address_only_answers_to_the_exact_spelling(self):
        d, x = example("printed-link")
        site = Site(render(d, x))
        for target in ("/Q/Ab7", "/Q/Ab7?view=full"):
            self.assertEqual(site.answer(target, "GET"), "public")
            self.assertEqual(site.answer(target, "HEAD"), "public")
        self.assertEqual(site.answer("/Q/Ab7", "POST"), "405")
        for target in ("/q/Ab7", "/Q/ab7", "/Q/Ab7/", "/Q/Ab7.json", "/q/ab7.txt/?x=1"):
            self.assertEqual(site.answer(target, "GET"), "404", target)
        self.assertEqual(site.answer("/Q/Ab8", "GET"), "user")
        x["grants"]["public"][0]["path"] = "/q/ab7"
        self.assertTrue(L.check_pair(d, x))

    def test_a_protected_address_with_capitals_cannot_fall_through_to_a_public_folder(self):
        site = site_of([{"path": "/**", "methods": ["GET"], "who": "public"},
                        {"path": "/File/A.pdf", "methods": ["GET"], "who": "staff"}],
                       roles=[("staff", False)])
        self.assertEqual(site.answer("/File/A.pdf", "GET"), "staff")
        for target in ("/file/a.pdf", "/File/A", "/File/a.txt", "/File/A.pdf/", "/FILE/a.PDF?x=1"):
            self.assertEqual(site.answer(target, "GET"), "404", target)
        self.assertEqual(site.answer("/File/B.pdf", "GET"), "public")

    def test_a_webhook_owns_its_exact_spelling_and_every_other_spelling_is_refused(self):
        s = Site(render(*example("webhooks")))
        self.assertEqual(s.answer("/hooks/receipts", "POST"), "webhook")
        self.assertEqual(s.answer("/hooks/receipts", "GET"), "405")
        for other in ("/HOOKS/RECEIPTS", "/hooks/receipts.json", "/hooks/Receipts/"):
            self.assertEqual(s.answer(other, "POST"), "404", other)
        self.assertEqual(s.answer("/", "GET"), "user")

    def test_a_same_pattern_pair_answers_405_for_an_undeclared_method(self):
        s = site_of([{"path": "/items/x", "methods": ["GET"], "who": "user"},
                     {"path": "/items/x", "methods": ["PUT", "PATCH", "DELETE"], "who": "admin"},
                     {"path": "/**", "methods": ["GET"], "who": "user"}], roles=[("admin", False)])
        self.assertEqual(s.answer("/items/x", "GET"), "user")
        self.assertEqual(s.answer("/items/X", "DELETE"), "admin")
        for method in ("POST", "OPTIONS"):
            self.assertEqual(s.answer("/items/x", method), "405")
        s = site_of([{"path": "/docs/**", "methods": ["GET"], "who": "public"},
                     {"path": "/docs/**", "methods": ["POST"], "who": "user"}],
                    grants={"public": [{"path": "/docs/**", "methods": ["GET"], "why": "w"}]})
        self.assertEqual(s.answer("/docs/x", "GET"), "public")
        self.assertEqual(s.answer("/docs/x", "POST"), "user")
        self.assertEqual(s.answer("/docs/x", "DELETE"), "405")

    def test_a_product_route_with_any_comes_last_and_has_no_405(self):
        s = Site(render(*example("third-party")))
        self.assertEqual(s.answer("/x", "DELETE"), s.answer("/x", "GET"))
        self.assertNotIn("405", [s.answer("/x", m) for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")])

    def test_owners_are_tried_addresses_then_webhook_shadows_then_folders_deepest_first(self):
        routes = [{"path": "/a/**", "methods": ["GET"], "who": "user"},
                  {"path": "/a/b/**", "methods": ["GET"], "who": "user"},
                  {"path": "/hooks/mail", "methods": ["POST"], "who": "webhook"},
                  {"path": "/a/b/report", "methods": ["GET"], "who": "admin"},
                  {"path": "/", "methods": ["GET"], "who": "user"}]
        app = P.app_of(L, "c", {"routes": routes, "roles": [{"name": "admin", "label": "A"}], "site": {}},
                       {"grants": {"webhooks": [{"path": "/hooks/mail", "methods": ["POST"],
                                                 "check": {"header": "X-Hook-Token"}, "why": "w"}]}}, "c")
        order = [(p, k) for p, k, _ in P.dispatch(L, app["routes"])]
        self.assertEqual(order, [("/a/b/report", "routes"), ("/hooks/mail", "routes"), ("/", "routes"),
                                 ("/hooks/mail", "shadow"), ("/a/b/**", "routes"), ("/a/**", "routes")])


    def test_the_apps_own_x_frame_options_is_deleted_except_for_a_third_party_product(self):
        built = render(*example("minimal"))
        self.assertIn("header_down -X-Frame-Options", built)
        self.assertNotIn("header_down -X-Frame-Options", render(*example("third-party")))

    def test_a_product_is_never_framable_and_keeps_the_x_frame_options_default(self):
        # Only an app built for Backbar can be framable (owner, 17 December 2026). Even
        # a product whose files ask framable, which the file check refuses, is framed
        # by no copy, and keeps the DENY default (A2.5).
        d, x = example("third-party")
        d, x = copylib.deepcopy(d), copylib.deepcopy(x)
        d["browser"] = {"framable": True}
        x["grants"]["browser"] = {"framable": {"copies": ["frontdesk"], "why": "w"}}
        self.assertEqual(P.app_of(L, "pf", d, x, "pf")["framable_by"], [])
        self.assertEqual(P.app_of(L, "pf", d, x, "pf", framable_by=["frontdesk"])["framable_by"], [])
        text = P.site(L, "pf", d, x, "pf")[0]
        self.assertNotIn("# scaffold-framable", text)
        self.assertNotIn("header_down -X-Frame-Options", text)
        # The proxy's own error answers for a product carry DENY too (A2.5, A9).
        errors = text[text.index("handle_errors {"):]
        self.assertIn("header X-Frame-Options DENY", errors[:errors.index("}")])


class Webhooks(unittest.TestCase):
    def test_each_copy_and_path_has_a_secret_variable_of_its_own(self):
        pairs = [("a-b", "/c"), ("a", "/b/c"), ("a", "/b-c"), ("a", "/b_c"), ("a", "/b.c"), ("a", "/b~c"),
                 ("requests", "/hooks/a-b"), ("requests", "/hooks/a_b"), ("requests", "/hooks/a.b"),
                 ("requests", "/hooks/a~b"), ("requests", "/hooks/a/b"), ("requests-hooks", "/a"),
                 ("requests", "/hooks-a"), ("requests", "/hooks/A"), ("requests", "/hooks/a"),
                 ("requests", "/hooks/_CA"), ("requests", "/Hooks/a"), ("requests", "/hooks/CA")]
        names = [P.hook_variable(c, p) for c, p in pairs]
        self.assertEqual(len(set(names)), len(names), names)
        for n in names:
            self.assertRegex(n, r"^BACKBAR_WEBHOOK_[A-Z0-9_]+$")
        self.assertEqual(P.hook_variable("requests", "/hooks/mail"), "BACKBAR_WEBHOOK_REQUESTS_SHOOKS_SMAIL")

    def test_changing_only_a_capital_does_not_reuse_the_old_webhook_secret(self):
        d, x = example("webhooks")
        before = render(d, x, "pager")
        old = "BACKBAR_WEBHOOK_PAGER_SHOOKS_SRECEIPTS"
        new = "BACKBAR_WEBHOOK_PAGER_SHOOKS_S_CRECEIPTS"
        self.assertIn(old, before)
        self.assertNotIn(new, before)
        d["routes"][1]["path"] = x["grants"]["webhooks"][0]["path"] = "/hooks/Receipts"
        self.assertEqual(L.check_pair(d, x), [])
        after = render(d, x, "pager")
        self.assertIn(new, after)
        self.assertNotIn(old, after)

    def test_a_variable_longer_than_vps_secrets_render_accepts_is_refused(self):
        name = P.hook_variable("requests", "/" + "a" * (P.HOOK_VARIABLE_MAX - 32))
        self.assertLessEqual(len(name), P.HOOK_VARIABLE_MAX)
        with self.assertRaisesRegex(ValueError, "longer than 128 characters"):
            P.hook_variable("requests", "/hooks/" + "a" * P.HOOK_VARIABLE_MAX)

    def test_two_webhooks_that_would_share_a_variable_are_refused(self):
        d, x = example("webhook-checks")
        saved = P.hook_variable
        P.hook_variable = lambda copy, path: "BACKBAR_WEBHOOK_SAME"
        try:
            hooks = [r for r in d["routes"] if r["who"] == "webhook"]
            if len(hooks) < 2:
                self.skipTest("the example has one webhook")
            with self.assertRaisesRegex(ValueError, "share one secret variable"):
                P.site(L, "copy", d, x, "copy")
        finally:
            P.hook_variable = saved

    def test_a_clients_identity_headers_are_removed_before_any_route(self):
        lines = render(*example("webhooks")).split("\n")
        first_owner = next(i for i, l in enumerate(lines) if l.startswith("\t\t@o1 "))
        self.assertIn("\t\trequest_header -Remote-*", lines[:first_owner])
        # A9: every name holding _ or ., which CGI, WSGI and PHP read as Remote-User.
        self.assertIn("\t\trequest_header -*_*", lines[:first_owner])
        self.assertIn("\t\trequest_header -*.*", lines[:first_owner])


class Manifest(unittest.TestCase):
    """The copy's rows in the roles manifest (round 21, I2; A10.5)."""

    DECL = {"title": "Ward board", "routes": [{"path": "/**", "who": "user"}]}

    def grant_rows(self, decisions):
        out = P.manifest("board", self.DECL, "board", "apps/board/board.caddy", decisions)
        return [r for r in out.splitlines() if r.startswith("@network-grant")]

    def test_the_owners_networks_are_written_in_order(self):
        x = {"grants": {"readers": {"network": {"networks": ["ward-4", "ward-5"], "why": "x"}}}}
        self.assertEqual(self.grant_rows(x), ["@network-grant\tboard\tward-4,ward-5"])

    def test_a_card_role_is_a_role_a_card_may_hold_and_never_card_only(self):
        # Round 24, T1: @card-role keeps a role for cards and opens its routes
        # to every member, so oncall in card-role-pages reached every user.
        d = L.read_file(EXAMPLES / "card-role-pages.backbar.yaml")
        out = P.manifest(d["name"], d, d["name"], f"apps/{d['name']}/{d['name']}.caddy", {})
        self.assertIn(f"@card-may-hold\t{d['name']}\toncall\n", out)
        self.assertNotIn("@card-role", out)

    def test_a_copy_granted_no_network_has_an_empty_line(self):
        for x in ({}, {"grants": {}}, {"grants": {"readers": {"card": {"why": "x"}}}}, None):
            with self.subTest(x=x):
                self.assertEqual(self.grant_rows(x), ["@network-grant\tboard\t"])


class Directory(unittest.TestCase):
    """The directory is the live member feed: a scaffold-members marker in the
    copy's snippet, and no line in the roles manifest (A10.5)."""

    DECL = {"title": "Ward board", "routes": [{"path": "/**", "methods": ["GET"], "who": "user"}],
            "site": {}}

    def marker_rows(self, decisions):
        text, _ = P.site(L, "board", self.DECL, decisions, "board")
        return [r for r in text.splitlines() if "scaffold-members" in r]

    def test_the_granted_groups_are_written_in_order(self):
        x = {"grants": {"directory": [{"group": "volunteers", "why": "x"}, {"group": "ward-4_staff", "why": "{y}"}]}}
        self.assertEqual(self.marker_rows(x),
                         ["# scaffold-members: volunteers, ward-4_staff -- granted in backbar-decisions.yaml"])

    def test_a_copy_granted_no_group_has_no_marker(self):
        for x in ({}, {"grants": {}}, {"grants": {"directory": []}}, {"grants": {"email": {"why": "x"}}}):
            with self.subTest(x=x):
                self.assertEqual(self.marker_rows(x), [])

    def test_the_manifest_has_no_directory_line(self):
        x = {"grants": {"directory": [{"group": "volunteers", "why": "x"}]}}
        out = P.manifest("board", self.DECL, "board", "apps/board/board.caddy", x)
        self.assertNotIn("directory", out)
        self.assertEqual(out.splitlines()[-1], "@network-grant\tboard\t")


class Bundle(unittest.TestCase):
    """The snippet through render-backbar-compose.py and render-caddy-routes.sh."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "ansible").mkdir()
        (self.root / "ansible" / "inventory.yml").write_text("all:\n  vars:\n    provision_data_class: health\n")
        shutil.copytree(REPO / "docker/tests/fixtures/server-shapes/server1/apps/auth", self.root / "apps" / "auth")
        (self.root / "apps" / "frontdesk").mkdir(parents=True)
        (self.root / "apps" / "frontdesk" / "docker-compose.yml").write_text("services: {}\n")
        inc = ["include:", "  - apps/auth/docker-compose.yml"]
        for name, copy in (("complete", "requests"), ("card-page-opening", "handover")):
            d = self.root / "apps" / copy
            d.mkdir(parents=True)
            shutil.copy(EXAMPLES / f"{name}.backbar.yaml", d / "backbar.yaml")
            shutil.copy(EXAMPLES / f"{name}.backbar-decisions.yaml", d / "backbar-decisions.yaml")
            inc.append(f"  - apps/{copy}/docker-compose.yml")
        (self.root / "docker-compose.yml").write_text("\n".join(inc) + "\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_ok(self, *cmd):
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_a_product_gets_the_x_frame_options_default_in_the_bundle(self):
        # Round 22, T1 (A2.5, A9): a third-party product gets DENY wherever it
        # sends no X-Frame-Options.
        d = self.root / "apps" / "pf"
        d.mkdir(parents=True)
        shutil.copy(EXAMPLES / "third-party.backbar.yaml", d / "backbar.yaml")
        shutil.copy(EXAMPLES / "third-party.backbar-decisions.yaml", d / "backbar-decisions.yaml")
        with (self.root / "docker-compose.yml").open("a") as f:
            f.write("  - apps/pf/docker-compose.yml\n")
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        self.run_ok("bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root))
        bundle = (self.root / ".generated/caddy/apps.caddy").read_text()
        site = bundle[bundle.index("pf.{$DOMAIN} {"):]
        site = site[:site.index("\n}\n")]
        self.assertIn("header ?X-Frame-Options DENY", site)
        self.assertNotIn("header_down -X-Frame-Options", site)

    def test_the_copy_snippet_is_written_checked_and_bundled(self):
        compose = str(REPO / "scripts/server/render-backbar-compose.py")
        self.run_ok(sys.executable, compose, "--root", str(self.root))
        snippet = self.root / "apps/requests/requests.caddy"
        self.assertTrue(snippet.read_text().startswith(P.GENERATED + "\n"))
        self.run_ok(sys.executable, compose, "--root", str(self.root), "--check")
        snippet.write_text(snippet.read_text().replace("respond 405", "respond 404", 1))
        r = subprocess.run([sys.executable, compose, "--root", str(self.root), "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("apps/requests/requests.caddy differs", r.stderr)
        self.run_ok(sys.executable, compose, "--root", str(self.root))

        self.run_ok("bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root))
        bundle = (self.root / ".generated/caddy/apps.caddy").read_text()
        # The cookie rename is defined once for both copies.
        self.assertEqual(bundle.count("(backbar_cookies_rename) {"), 1)
        # The webhook's check header is left out of its site's access log.
        site = bundle[bundle.index("requests-north.{$DOMAIN} {"):]
        site = site[:site.index("\n}\n")]
        self.assertIn("request>headers>X-Hook-Token delete", site)
        # frame-ancestors alone decides for a copy that another copy may frame
        # (A2.5): no X-Frame-Options default there, and DENY on every other copy.
        self.assertIn("# scaffold-framable", (self.root / "apps/requests/requests.caddy").read_text())
        self.assertNotIn("header ?X-Frame-Options", site)
        other = bundle[bundle.index("handover-north.{$DOMAIN} {") if "handover-north.{$DOMAIN} {" in bundle else bundle.index("handover.{$DOMAIN} {"):]
        self.assertIn("header ?X-Frame-Options DENY", other[:other.index("\n}\n")])
        self.assertIn("vars scaffold_gateway auth:8080", site)
        roles = (self.root / ".generated/caddy/app-roles.tsv").read_text()
        self.assertIn("requests\tadmin\tApprover\trequests-north.{$DOMAIN}\n", roles)
        self.assertIn("@card-page\thandover\t/admin/team\tTeam\n", roles)
        self.assertIn("@path\thandover\t/admin/team\tuser\n", roles)
        self.assertIn("@card-may-hold\thandover\toncall\n", roles)
        self.assertNotIn("@card-role", roles)
        if shutil.which("docker") and subprocess.run(["docker", "info"], capture_output=True).returncode == 0:
            (self.root / "Caddyfile").write_text("{\n\tservers {\n\t\tstrict_sni_host on\n\t}\n}\n"
                                                 "import /etc/caddy/apps.caddy\n")
            r = subprocess.run(["docker", "run", "--rm", "-e", "DOMAIN=example.org", "-e", "VAR_5=example.org",
                                "-v", f"{self.root}/Caddyfile:/etc/caddy/Caddyfile:ro",
                                "-v", f"{self.root}/.generated/caddy/apps.caddy:/etc/caddy/apps.caddy:ro",
                                CADDY, "caddy", "validate", "--config", "/etc/caddy/Caddyfile"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])

    def test_a_second_snippet_in_a_copy_folder_is_refused(self):
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        forged = self.root / "apps/requests/extra.caddy"
        forged.write_text(P.GENERATED + "\nsecret.{$DOMAIN} {\n\treverse_proxy requests:8080 {\n"
                          "\t\timport strip_auth_cookie\n\t}\n}\n")
        r = subprocess.run(["bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root)],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("its only snippet is requests.caddy", r.stderr)
        r = subprocess.run(["bash", str(REPO / "docker/render-app-roles.sh"), str(self.root), str(self.root / "roles.tsv")],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        forged.unlink()
        # A hand-written <copy>.caddy in a copy's folder is refused as well.
        (self.root / "apps/requests/requests.caddy").write_text("requests-north.{$DOMAIN} {\n\trespond 200\n}\n")
        r = subprocess.run(["bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root)],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("must be the one render-backbar-compose.py writes", r.stderr)

    def test_a_linked_snippet_or_app_folder_is_refused_by_every_listing(self):
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "x.caddy").write_text("# scaffold-members: staff\n")
        for link, target in (("apps/requests/extra.caddy", "../../elsewhere/x.caddy"),
                             ("apps/auth/extra.caddy", "../../elsewhere/x.caddy"),
                             ("apps/linked", "../elsewhere")):
            (self.root / link).symlink_to(target)
            r = subprocess.run(["bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root)],
                               capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, link)
            self.assertIn("not a link", r.stderr)
            r = subprocess.run(["bash", str(REPO / "docker/render-app-roles.sh"), str(self.root),
                                str(self.root / "roles.tsv")], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, link)
            self.assertIn("not a link", r.stderr)
            if link != "apps/linked":
                r = subprocess.run([sys.executable, str(REPO / "scripts/server/check-app-declarations.py"),
                                    "--root", str(self.root), "--markers-only"], capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, link)
                self.assertIn("is not a regular file", r.stdout + r.stderr)
            (self.root / link).unlink()

    def test_each_copys_host_is_in_route_access_as_a_hand_written_apps_host_is(self):
        # route-access.tsv is the list of site hosts that DNS, the DNS check
        # and the deploy probes read, in the shell and in the Go engine. A
        # copy's gates are written out, not imported, so the table once had
        # no row for a copy at all.
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        self.run_ok("bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root))
        rows = [l.split("\t") for l in (self.root / ".generated/caddy/route-access.tsv").read_text().splitlines()
                if l and not l.startswith("#")]
        by_host = {}
        for host, kind, value in rows:
            by_host.setdefault(host, []).append((kind, value))
        self.assertEqual(sorted(by_host["requests-north.{$DOMAIN}"]), [
            ("public", "/ /calendar/feeds/**: public in backbar.yaml"),
            ("public", "/hooks/mail: webhook in backbar.yaml"),
            ("roles", "requests admin person"),
            ("roles", "requests user"),
            ("roles", "requests user person"),
        ])
        # handover has no public route, so the probes expect its sign-in redirect.
        self.assertEqual(sorted(by_host["handover.{$DOMAIN}"]), [
            ("roles", "handover admin person"),
            ("roles", "handover user"),
            ("roles", "handover user person"),
        ])
        # The probes' own reading of the table: requests-north is mixed and
        # handover is gated alone.
        probes = REPO / "ansible/roles/deploy-user/files/vps-deploy-probes"
        sites = re.search(r"^sites\(\) \{\n(.*?)\n\}\n", probes.read_text(), re.S | re.M).group(1)
        r = subprocess.run(["bash", "-c", f'table="$1"\nsites() {{\n{sites}\n}}\nsites', "_",
                            str(self.root / ".generated/caddy/route-access.tsv")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("requests-north.{$DOMAIN}\t1\t1", r.stdout.splitlines())
        self.assertIn("handover.{$DOMAIN}\t1\t0", r.stdout.splitlines())

    def test_the_apex_keeps_the_same_roles_and_framing_domain(self):
        dec = self.root / "apps/requests/backbar-decisions.yaml"
        dec.write_text(dec.read_text().replace("subdomain: requests-north", 'subdomain: "@"'))
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        self.run_ok("bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root))
        bundle = (self.root / ".generated/caddy/apps.caddy").read_text()
        self.assertIn("\n{$DOMAIN} {\n", bundle)
        self.assertNotIn("@.{$DOMAIN}", bundle)
        roles = (self.root / ".generated/caddy/app-roles.tsv").read_text()
        self.assertIn("requests\tuser\tUser\t{$DOMAIN}\n", roles)
        for field, directive in (("framable_by", "frame-ancestors"), ("frames", "frame-src")):
            app = {"browser": {}, "framable_by": [], "frames": []}
            app[field] = ["@", "second"]
            self.assertIn(directive + " 'self' https://{$DOMAIN} https://second.{$DOMAIN}", P.csp(app))

    def test_a_copy_has_one_set_of_rows_in_the_roles_manifest(self):
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        self.run_ok("bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root))
        roles = (self.root / ".generated/caddy/app-roles.tsv").read_text()
        self.assertEqual(roles.count("requests\tuser\tUser\t"), 1)
        self.assertEqual(roles.count("@label\trequests\t"), 1)

    def test_each_copy_writes_its_network_grant_into_the_roles_manifest(self):
        # Round 21, I2 (A10.5): one @network-grant line for every copy, empty
        # for a copy granted no network, in the form the sign-in service reads:
        # the keyword, the copy and the networks separated by commas, by TABs.
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        self.run_ok("bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root))
        rows = (self.root / ".generated/caddy/app-roles.tsv").read_text().splitlines()
        grants = [r for r in rows if r.startswith("@network-grant")]
        self.assertEqual(sorted(grants), ["@network-grant\thandover\t", "@network-grant\trequests\tward-4"])

    def test_a_directory_grant_renders_the_live_member_feed(self):
        # A10.5: a copy granted the directory is a member reader as any app
        # with a scaffold-members marker is. member-readers.tsv lists its
        # groups, the sign-in service reads that file as MEMBER_READERS_FILE,
        # and the copy alone shares a members network with the service.
        self.run_ok(sys.executable, str(REPO / "scripts/server/render-backbar-compose.py"), "--root", str(self.root))
        self.run_ok("bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root))
        gen = self.root / ".generated/caddy"
        readers = [r for r in (gen / "member-readers.tsv").read_text().splitlines() if not r.startswith("#")]
        self.assertEqual(readers, ["requests\tvolunteers"])
        self.assertNotIn("@directory-grant", (gen / "app-roles.tsv").read_text())
        import yaml
        nets = yaml.safe_load((gen / "networks.yml").read_text())
        self.assertEqual(nets["networks"]["requests_members"], {"internal": True})
        self.assertIn("requests_members", nets["services"]["requests"]["networks"])
        self.assertEqual(nets["services"]["auth"]["networks"]["requests_members"], {"aliases": ["auth-members"]})
        self.assertNotIn("handover_members", nets["networks"])

    def test_a_snippet_that_claims_backbar_yaml_without_one_is_refused(self):
        d = self.root / "apps" / "rogue"
        d.mkdir()
        (d / "rogue.caddy").write_text(P.GENERATED + "\nrogue.{$DOMAIN} {\n\trespond 200\n}\n")
        r = subprocess.run(["bash", str(REPO / "docker/render-caddy-routes.sh"), str(self.root)],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("has no backbar.yaml", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
