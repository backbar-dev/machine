#!/usr/bin/env python3
"""Tests for scripts/server/backbarlib.py and check-backbar.py, the reading
and checking of a copy's backbar.yaml and backbar-decisions.yaml.

    python3 scripts/tests/test_backbar_check.py

The shared examples in spec/backbar-yaml/v1/examples/ are the fixtures: every
valid example passes every check, and every invalid example marked
"# check: file" or "# check: tool" is refused by the check its "# breaks:"
line names; one marked file is refused from backbar.yaml alone (the schema
test, test_backbar_yaml_spec.py, covers the examples marked schema).
The unit tests cover the route-overlap rule, the strict reader, the grants
in both directions and the checks against a server repo.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "spec" / "backbar-yaml" / "v1" / "examples"
CLI = REPO / "scripts" / "server" / "check-backbar.py"
spec = importlib.util.spec_from_file_location("backbarlib", REPO / "scripts" / "server" / "backbarlib.py")
lib = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lib)

DIGEST = "sha256:" + "a" * 64

# Each invalid example marked for a tool, and a phrase of the refusal it must
# draw, so that an example cannot pass by failing for another reason.
TOOL_REFUSALS = {
    "pattern-case-overlap": "An address with capitals reserves its whole class (A3).",
    "post-user-in-post-folder": "/admin/x for user allows POST and admits more than /admin/** for admin",
    "post-public-in-post-folder": "/admin/x for public allows POST and admits more than /admin/** for admin",
    "route-pair-in-user-site": "/a for admin and /a for staff share one pattern, and neither admits everyone",
    "route-pair-in-public-folder": "/a/b for admin and /a/b for staff share one pattern, and neither admits everyone",
    "folder-pair-in-user-site": "/a/** for admin and /a/** for staff share one pattern, and neither admits everyone",
    "webhook-get-beside-role-post": ("the address of the webhook /hooks/verify carries another route, /hooks/verify for admin",
                                     "/hooks/verify for admin allows POST and admits more than /hooks/verify for webhook"),
    "card-page-on-other-role": "carries card_page, so its who must be user or a role with card: true",
    "card-role-without-pages": "roles: oncall has card: true, and a card can be made only for an app that declares",
    "duplicate-key": "the key 'title' appears twice",
    "method-twice": ("two routes for /x both allow POST",
                     "/x for user allows POST and admits more than /x for admin"),
    "pair-any-without-third-party": "the third-party form methods: [any]",
    "pair-card-without-grant": "asks for card readers",
    "pair-memory-above-default": "resources.memory: 1g, above the server's default",
    "pair-outbound-any-without-grant": "asks for outbound: any",
    "pair-public-method-widened": "the public route / with POST",
    "pair-public-without-grant": "the public route / with GET",
    "pair-service-without-pin": "pins no image for the service db",
    "pair-site-max-body-without-grant": "max_body 50m at /**",
    "pair-third-party-framable": "A third-party product cannot ask browser.framable in version 1",
    "third-party-framable": "A third-party product cannot ask browser.framable in version 1",
    "pair-inert-product": "grants third_party, which backbar.yaml does not ask for",
    "pair-stale-product": "grants third_party, which backbar.yaml does not ask for",
    "pair-stale-grant": "grants email, which backbar.yaml does not ask for",
    "postgres-backup-without-postgresql": "uses backup: postgres",
    "same-pattern-same-method": "two routes for /x both allow GET",
    "service-environment-undeclared-setting": "names ${DATABASE_PASSWORD}",
    "memory-below-16m": "resources.memory: 8m is below 16m",
    "postgres-default-db": "services: db runs PostgreSQL, so it must set POSTGRES_DB",
    "service-memory-below-16m": "memory: 15m, below 16m",
    "third-party-split": "whole-site rule is one route on /** with methods: [any]",
    "third-party-text-forms": "the third-party form login: own",
    "who-undeclared-role": "names the role approver, which roles does not declare",
    "method-override-across": "/notes/new for user allows POST and admits more than /notes/** for admin, which covers it",
    "method-override-readers": "/notes/today for user allows POST and admits more than /notes/today for user, which covers it",
    "method-override-who": "/sync/today for user allows POST and admits more than /sync/today for admin, which covers it",
    "override-through-stem": "/report, /report.json differ only in a suffix",
    "override-through-suffix": "/report, /report.json differ only in a suffix",
    "override-to-get": "/notes/today for user allows POST and admits more than /notes/today for admin, which covers it",
    "pair-relax-without-grant": "asks for relax for db, and backbar-decisions.yaml does not grant it",
    "pair-unbacked-without-grant": "asks for backup: none for /data of app, and backbar-decisions.yaml does not grant it",
    # A webhook inside a role's folder: the folder rule (round 19) and rule 3.
    "pair-webhook-check-app-override": ("the webhook /admin/hooks/import lies inside /admin/** for admin",
                                        "/admin/hooks/import for webhook allows POST and admits more than /admin/** for admin"),
    "post-through-opening": "/feedback for public allows POST and admits more than /** for user, which covers it",
    "report-pair-differs": "/report, /report.json differ only in a suffix",
    "suffix-cover-doublestar": "/a/b.json, /a/b/** differ only in a suffix",
    "suffix-cover-exact": "/report, /report.json differ only in a suffix",
    "suffix-siblings": "/report, /report.json differ only in a suffix",
    "third-party-webhook-post": ("the webhook /hooks/mirror lies inside /** for staff",
                                 "/hooks/mirror for webhook allows POST and admits more than /** for staff"),
    "webhook-in-post-folder": ("the webhook /hooks/mail lies inside /hooks/** for user",
                               "/hooks/mail for webhook allows POST and admits more than /hooks/** for user"),
    "webhook-in-get-folder": ("the webhook /hooks/mail lies inside /** for user",
                              "/hooks/mail for webhook allows POST and admits more than /** for user"),
    "webhook-override": ("the address of the webhook /notes/today carries another route, /notes/today for admin",
                         "/notes/today for webhook allows POST and admits more than /notes/today for admin, which covers it"),
    "two-postgres-folders": "has more than one backup: postgres folder",
    "relax-duplicate-grant": "grants relax for db 2 times",
    "pair-relax-stale": "grants relax for db, which backbar.yaml does not ask for",
    "pair-unbacked-stale": "unbacked for /var/lib/postgresql/data of db",
    "capability-without-root": "keeps capabilities without relax: [root]",
    "engine-files-backup": "uses backup: files, and its image lscr.io/linuxserver/mariadb:latest is a known database engine",
    "engine-sqlite-backup": "uses backup: sqlite, and its image mongo:8.0 is a known database engine",
    "engine-default-backup": "takes the default backup, files, and its image mariadb:11.4 is a known database engine",
    "storage-same-volume": "would be kept in volumes of the same name",
    "redis-cache-folder": "is a cache folder, and its image redis:7.4 is a known database engine",
    "opening-inside-looser-opening": "/admin/pub/team/** for user lies inside /admin/pub/** for public, an opening",
    "opening-own-address-other-methods": "/admin/team for user lies inside /admin/team/** for user, an opening",
    "route-inside-opening": "/admin/team/roster for user lies inside /admin/team/** for user, an opening",
}


def marked(path: Path) -> str:
    """The example's # check: marker, from its first line."""
    m = re.match(r"^# check: (schema|file|tool)$", path.read_text().split("\n", 1)[0])
    return m.group(1) if m else ""


def marked_tool(path: Path) -> bool:
    """Marked file or tool: a check refuses it, and the schema does not."""
    return marked(path) in ("file", "tool")


def pair_of(path: Path):
    stem = path.name[:-len(".backbar.yaml")]
    other = path.with_name(stem + ".backbar-decisions.yaml")
    return other if other.exists() else None


def load(text: str):
    return lib.load_yaml(textwrap.dedent(text))


BASE = """\
backbar: 1
name: notices
title: Notices
site: { health: { command: [CMD, /app, -healthcheck] } }
data: { class: none }
routes:
  - { path: /**, methods: [GET], who: user }
"""
BASE_DECISIONS = f"backbar-decisions: 1\nimage: ghcr.io/example-org/notices:main@{DIGEST}\n"


class SharedExamples(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validator = lib.Validator()

    def test_every_valid_example_passes(self):
        paths = sorted((EXAMPLES / "valid").glob("*.backbar.yaml"))
        self.assertGreater(len(paths), 5)
        for path in paths:
            with self.subTest(example=path.name):
                c = lib.check_files(path, pair_of(path), self.validator)
                self.assertEqual(c.errors, [])

    def test_every_file_example_is_judged_from_backbar_yaml_alone(self):
        # A file example's verdict needs no decisions file, as Circuit reads it:
        # a valid one passes the checks of backbar.yaml alone, and an invalid
        # one is refused by them.
        for folder, want in (("valid", False), ("invalid", True)):
            for path in sorted((EXAMPLES / folder).rglob("*.backbar.yaml")):
                if marked(path) != "file":
                    continue
                with self.subTest(example=f"{folder}/{path.name}"):
                    try:
                        d = lib.read_file(path)
                    except lib.Refused:
                        self.assertTrue(want, path.name)
                        continue
                    self.assertEqual(self.validator.validate(d, "backbar"), [], path.name)
                    errors = lib.check_declaration(d) + lib.route_rules(d, None)
                    self.assertEqual(bool(errors), want, errors)

    def test_a_second_copy_of_one_declaration_passes(self):
        folder = EXAMPLES / "valid" / "two-copies"
        for copy in ("north", "south"):
            with self.subTest(copy=copy):
                c = lib.check_files(folder / "requests.backbar.yaml", folder / f"{copy}.backbar-decisions.yaml",
                                    self.validator)
                self.assertEqual(c.errors, [])

    def test_every_tool_example_is_refused_for_its_own_rule(self):
        names = set()
        for path in sorted((EXAMPLES / "invalid").glob("*.yaml")):
            if not marked_tool(path) or path.name.endswith(".backbar-decisions.yaml"):
                continue
            stem = path.name[:-len(".backbar.yaml")]
            names.add(stem)
            with self.subTest(example=path.name):
                self.assertIn(stem, TOOL_REFUSALS, f"{path.name}: add the refusal it must draw to TOOL_REFUSALS")
                c = lib.check_files(path, pair_of(path), self.validator)
                # The example breaks one rule, so it draws that error alone;
                # a webhook inside a role's folder breaks rules 1 and 3.
                want = TOOL_REFUSALS[stem]
                want = want if isinstance(want, tuple) else (want,)
                self.assertEqual(len(c.errors), len(want), c.errors)
                for w, e in zip(want, c.errors):
                    self.assertIn(w, e)
                if marked(path) == "file":
                    # Refused from backbar.yaml alone, as Circuit refuses it.
                    try:
                        d = lib.read_file(path)
                    except lib.Refused:
                        continue
                    self.assertNotEqual(lib.check_declaration(d) + lib.route_rules(d, None), [], path.name)
        # Every decisions file marked for a tool is one half of a pair.
        for path in sorted((EXAMPLES / "invalid").glob("*.backbar-decisions.yaml")):
            if marked_tool(path):
                self.assertIn(path.name[:-len(".backbar-decisions.yaml")], names, path.name)
        self.assertEqual(set(TOOL_REFUSALS), names, "TOOL_REFUSALS names an example that is gone")

    def test_deploy_migration_is_refused_whatever_its_value(self):
        says = "Remove deploy.migration from backbar.yaml and delete deploy if it is empty."
        for value in ("none", "compatible", "incompatible", "maybe", None, ["none"]):
            errors = self.validator.validate({**load(BASE), "deploy": {"migration": value}}, "backbar")
            self.assertEqual(errors, [says])
        errors = self.validator.validate({**load(BASE), "deploy": {"migration": "none", "strategy": "recreate"}}, "backbar")
        block = ("Remove the deploy block from backbar.yaml. "
                 "The server owner chooses deploy.strategy in backbar-decisions.yaml.")
        self.assertEqual(errors, [says, block])
        for other in ({}, None, "migration", {"strategy": "recreate"}):
            errors = self.validator.validate({**load(BASE), "deploy": other}, "backbar")
            self.assertEqual(errors, [block], other)
        errors = self.validator.validate({**load(BASE), "datta": {}, "deploy": {}}, "backbar")
        self.assertEqual(errors, ["$: unknown key 'datta'", block])
        mixed = {"migration": None, "strategy": "recreate"}
        errors = self.validator.validate({**load(BASE), "deploy": mixed, "datta": {}}, "backbar")
        self.assertEqual(errors, [says, "$: unknown key 'datta'", block])

    def test_every_schema_example_fails_this_validator(self):
        for path in sorted((EXAMPLES / "invalid").glob("*.yaml")):
            if marked(path) != "schema":
                continue
            kind = "decisions" if path.name.endswith(".backbar-decisions.yaml") else "backbar"
            with self.subTest(example=path.name):
                try:
                    data = lib.load_yaml(path.read_text())
                except lib.Refused:
                    continue
                errors = self.validator.validate(data, kind)
                self.assertNotEqual(errors, [])
                # One rule: every error lies on one path or on the paths that
                # hold it, as an anyOf or a not reports one cause.
                paths = sorted({e.split(": ", 1)[0] for e in errors}, key=len)
                self.assertTrue(all(paths[-1].startswith(q) for q in paths), errors)


class Reading(unittest.TestCase):
    def test_deep_nesting_is_refused_before_parsing_and_quickly(self):
        # R-1: PyYAML takes quadratic time on nested [ or {, so the reader
        # refuses deep nesting before it parses (the review's deep.py input,
        # up to the 256 KiB cap).
        import time
        half = (lib.MAX_FILE - 8) // 2
        for text, why in (("a: " + "[" * 20000 + "]" * 20000 + "\n", "more than 32 deep"),
                          ("a: " + "{" * half + "}" * half + "\n", "more than 32 deep"),
                          ("a: " + "[1]," * 5000 + "\n", "brackets"),
                          ("a:\n" + "".join(" " * i + f"k{i}:\n" for i in range(0, 200, 2)), "indented"),
                          # R-3: a ] in a quote, a comment or a block scalar does not hide real nesting.
                          ('title: "' + "]" * 1365 + '"\na: ' + "[" * 1365 + "]" * 1365 + "\n", "more than 32 deep"),
                          ("# " + "]" * 1365 + "\na: " + "[" * 1365 + "]" * 1365 + "\n", "more than 32 deep"),
                          ("title: |\n  " + "]" * 1365 + "\na: " + "[" * 1365 + "]" * 1365 + "\n", "more than 32 deep")):
            with self.subTest(why=why, size=len(text)):
                start = time.monotonic()
                with self.assertRaises(lib.Refused) as cm:
                    lib.load_yaml(text)
                self.assertIn(why, str(cm.exception))
                self.assertLess(time.monotonic() - start, 1.0)
        # Nesting within the limit still reads.
        value = lib.load_yaml("a: " + "[" * 32 + "]" * 32 + "\n")["a"]
        for _ in range(31):
            value = value[0]
        self.assertEqual(value, [])

    def test_refuses_anchors_tags_numbers_and_second_documents(self):
        for text, why in (("a: &x 1\nb: *x\n", "anchor"), ("a: !!str 1\n", "tag"),
                          ("a: 0755\n", "plain decimal"), ("a: 1\n---\nb: 2\n", "more than one"),
                          ("a: 1\na: 2\n", "appears twice"), ("1: a\n", "not text")):
            with self.subTest(text=text):
                with self.assertRaises(lib.Refused) as cm:
                    lib.load_yaml(text)
                self.assertIn(why, str(cm.exception))

    def test_refuses_values_that_cannot_be_plain_data(self):
        for text, why in (("a: " + "9" * 5000 + "\n", "plain decimal"), ("a: [2026-01-01, 2026-01-01]\n", "a date"),
                          ("a: 1.5\n", "decimal number"), ("a: { <<: { b: 1 } }\n", "merge key"),
                          ("a: 1\r\nb: 2\r\n", "line endings")):
            with self.subTest(text=text[:30]):
                with self.assertRaises(lib.Refused) as cm:
                    lib.load_yaml(text)
                self.assertIn(why, str(cm.exception))

    def test_no_text_holds_a_control_or_bidirectional_character(self):
        for text in ('name: "admin\\n"\n', 'path: "/**\\n"\n', 'routes: [{ path: "/x\\t" }]\n',
                     '"KEY\\n": 1\n', 'image: "x@sha256:a\\n"\n'):
            with self.subTest(text=text):
                with self.assertRaises(lib.Refused):
                    lib.load_yaml(text)
        # A2.6: free text is one line too, with no control character, line
        # or paragraph separator, bidirectional control or lone surrogate.
        for text in ('title: "two\\nlines"\n', 'why: "a\\tb"\n', 'title: "a\\u2028b"\n', 'title: "a\\u202eb"\n',
                     'title: "a\\x85b"\n', 'roles: [{ label: "x\\u2066y" }]\n', 'title: "No\\ud800tices"\n'):
            with self.subTest(text=text):
                with self.assertRaises(lib.Refused):
                    lib.load_yaml(text)
        self.assertEqual(lib.load_yaml('title: "Équipe des urgences — rota"\n'), {"title": "Équipe des urgences — rota"})

    def test_a_schema_pattern_ends_at_the_end_of_the_string(self):
        # ECMA-262's $ never matches before a final newline; Python's does.
        v = lib.Validator()
        decl = load(BASE)
        for where, value in ((("site", "subdomain"), "notices\n"), (("name",), "notices\n")):
            with self.subTest(where=where):
                d = load(BASE)
                node = d
                for k in where[:-1]:
                    node = node[k]
                node[where[-1]] = value
                self.assertTrue(v.validate(d, "backbar"))
        self.assertEqual(v.validate(decl, "backbar"), [])
        self.assertTrue(lib.ecma_pattern("^a$").search("a"))
        self.assertFalse(lib.ecma_pattern("^a$").search("a\n"))
        self.assertTrue(lib.ecma_pattern("^[$]x$").search("$x"))

    def test_validator_refuses_an_unknown_keyword(self):
        with self.assertRaises(ValueError):
            lib.Validator().check_keywords({"type": "object", "minProperties": 1})


class Patterns(unittest.TestCase):
    def rule(self, routes, x=None):
        return lib.route_rules({"routes": routes}, x)

    def routes(self, rows):
        return [{"path": p, "methods": m, "who": w} for p, m, w in rows]

    def refused(self, rows, x=None):
        return bool(self.rule(self.routes(rows), x))

    def test_classes_meet_segment_by_segment_by_stem_in_any_case(self):
        meet = (("/report", "/report.json"), ("/report", "/REPORT"), ("/a/**", "/a.json"), ("/a/**", "/a/b/c"),
                ("/**", "/"), ("/.all.csv", "/.all"), ("/api/v1.2", "/api/v1.3"), ("/a/**", "/a/b/**"))
        apart = (("/a/b", "/b/b"), ("/report", "/reports"), ("/a/b", "/a"), ("/", "/a"), ("/a/**", "/b"),
                 ("/.all", "/all"), ("/a/**", "/ab/**"))
        for p, q in meet:
            with self.subTest(meet=(p, q)):
                self.assertTrue(lib.classes_meet(p, q) and lib.classes_meet(q, p))
        for p, q in apart:
            with self.subTest(apart=(p, q)):
                self.assertFalse(lib.classes_meet(p, q) or lib.classes_meet(q, p))

    def test_a_role_changes_only_at_a_folder_or_an_address(self):
        # Revision 17, as render17.file_check states rule 1; a webhook counts as public.
        refused = {
            "an admin folder inside a staff folder": [("/staff/**", ["GET"], "staff"), ("/staff/admin/**", ["GET"], "admin")],
            "a staff address inside an admin folder": [("/admin/**", ["GET"], "admin"), ("/admin/rota", ["GET"], "staff")],
        }
        allowed = {
            "folder inside folder": [("/**", ["GET"], "user"), ("/admin/**", ["GET"], "admin"), ("/static/**", ["GET"], "public")],
            "an address opening": [("/admin/**", ["GET"], "admin"), ("/admin/help", ["GET"], "public")],
            "a role address opening": [("/admin/**", ["GET"], "admin"), ("/admin/team", ["GET"], "user")],
            "a role folder opening": [("/admin/**", ["GET"], "admin"), ("/admin/team/**", ["GET"], "user")],
            "an address that admits no more": [("/**", ["GET"], "public"), ("/exports/.all.csv", ["GET"], "admin")],
            "a stricter folder": [("/**", ["GET"], "user"), ("/admin/**", ["GET"], "admin")],
            "the approval in its own folder": [("/requests/**", ["GET", "POST"], "user"),
                                               ("/approvals/**", ["POST"], "admin")],
            "a webhook beside the role folders": [("/app/**", ["GET"], "user"), ("/hooks/mail", ["POST"], "webhook")],
            "a webhook inside a public folder": [("/**", ["GET"], "public"), ("/hooks/in", ["POST"], "webhook")],
        }
        for name, rows in refused.items():
            with self.subTest(refused=name):
                self.assertTrue(any("(A3, rule 1)" in e for e in self.rule(self.routes(rows))))
        for name, rows in allowed.items():
            with self.subTest(allowed=name):
                self.assertEqual(self.rule(self.routes(rows)), [])

    def test_a_webhook_sits_only_in_a_public_folder_or_outside_every_folder(self):
        # Round 19, W1: a POST to a webhook can name, through _method, any
        # action the framework keeps on its path, whatever the folder allows.
        refused = {
            "inside a user folder that allows only POST": [("/hooks/**", ["POST"], "user"), ("/hooks/mail", ["POST"], "webhook")],
            "inside the user site": [("/**", ["GET", "POST"], "user"), ("/hooks/mail", ["POST"], "webhook")],
            "inside an admin folder": [("/admin/**", ["POST"], "admin"), ("/admin/hooks/import", ["POST"], "webhook")],
            "inside a platform folder": [("/ops/**", ["POST"], "platform"), ("/ops/hook", ["POST"], "webhook")],
        }
        for name, rows in refused.items():
            with self.subTest(refused=name):
                got = self.rule(self.routes(rows))
                self.assertTrue(any("sits only inside a public folder or outside every folder" in e for e in got), got)
        allowed = {
            "inside a public folder": [("/**", ["GET"], "public"), ("/hooks/mail", ["POST"], "webhook")],
            "inside a public POST folder": [("/hooks/**", ["POST"], "public"), ("/hooks/mail", ["POST"], "webhook")],
            "beside the role folders": [("/app/**", ["GET", "POST"], "user"), ("/hooks/mail", ["POST"], "webhook")],
        }
        for name, rows in allowed.items():
            with self.subTest(allowed=name):
                self.assertEqual(self.rule(self.routes(rows)), [])

    def test_routes_on_one_pattern_are_comparable(self):
        # Owner, 16 December 2026: rule 1 also covers two routes on one
        # address or folder; one must admit everyone the other admits.
        refused = {
            "two roles on an address in a user site": [("/**", ["GET", "PUT"], "user"), ("/a", ["GET"], "admin"),
                                                       ("/a", ["PUT"], "staff")],
            "two roles on an address in a public folder": [("/a/**", ["PUT"], "public"), ("/a/b", ["GET"], "admin"),
                                                           ("/a/b", ["PUT"], "staff")],
            "two roles on one folder": [("/**", ["GET", "PUT"], "user"), ("/a/**", ["GET"], "admin"),
                                        ("/a/**", ["PUT"], "staff")],
        }
        allowed = {
            "a public and a role route on one address": [("/**", ["GET"], "public"), ("/a", ["GET"], "user"),
                                                         ("/a", ["POST"], "admin")],
            "user and a role on one address": [("/a", ["GET"], "user"), ("/a", ["DELETE"], "admin")],
        }
        for label, rows in refused.items():
            with self.subTest(label):
                self.assertTrue(any("share one pattern" in e for e in self.rule(self.routes(rows))), label)
        for label, rows in allowed.items():
            with self.subTest(label):
                self.assertEqual(self.rule(self.routes(rows)), [], label)

    def test_a_post_is_no_more_open_than_any_route_around_it(self):
        # Repair 4 (owner, 16 December 2026): every route around a POST route
        # counts, whatever its methods, and a webhook admits only its senders.
        for who in ("user", "public"):
            with self.subTest(who=who):
                errs = self.rule(self.routes([("/admin/**", ["POST"], "admin"), ("/admin/x", ["POST"], who)]))
                self.assertTrue(any("(A3, rule 3)" in e for e in errs), errs)
        # A POST route inside a looser folder, and the reviewer's case of a
        # webhook that allows GET inside a public folder that allows POST, are
        # accepted: a POST to the webhook's address is answered 405 there.
        for rows in ([("/**", ["GET", "POST"], "user"), ("/admin/**", ["POST"], "admin")],
                     [("/hooks/**", ["GET", "POST"], "public"), ("/hooks/verify", ["GET"], "webhook")]):
            with self.subTest(rows=rows):
                self.assertEqual(self.rule(self.routes(rows)), [])

    def test_the_spec_keeps_a_wrong_method_at_its_pattern(self):
        # Rule 3 leaves the reviewer's case to this rule of dispatch: a wrong
        # method is answered 405 and never falls through to another pattern.
        text = (REPO / "spec/backbar-yaml/v1/README.md").read_text()
        self.assertIn("A wrong method is answered 405, to anyone, and never falls through to another pattern.", text)

    def test_a_webhook_address_carries_no_other_route(self):
        # Owner, 16 December 2026: a webhook that allows GET beside a POST
        # route for a role could be reached with _method=GET without passing
        # the app's sender check.
        for rows in ([("/hooks/verify", ["GET"], "webhook"), ("/hooks/verify", ["POST"], "admin")],
                     [("/hooks/mail", ["GET"], "webhook"), ("/hooks/mail", ["POST"], "webhook")],
                     [("/hooks/mail", ["POST"], "webhook"), ("/hooks/mail", ["GET"], "public")]):
            with self.subTest(rows=rows):
                self.assertTrue(any("carries no other route" in e for e in self.rule(self.routes(rows))))
        # A webhook alone on its address, beside the site, is accepted.
        self.assertEqual(self.rule(self.routes([("/**", ["GET"], "public"), ("/hooks/verify", ["GET", "POST"], "webhook")])), [])

    def test_an_opening_contains_no_route(self):
        # Rule 4 of revision 17: the round 17 break's S1 shape, a public
        # folder inside a user opening, and an address inside an opening.
        s1 = [("/**", ["GET"], "public"), ("/admin/**", ["GET", "POST"], "admin"), ("/admin/pub/**", ["GET"], "public"),
              ("/admin/pub/team/**", ["GET"], "user")]
        refused = {
            "S1": s1,
            "S1 with the team's address": s1 + [("/admin/pub/team", ["GET"], "user")],
            "S1 without the site": s1[1:],
            "a public folder inside a user opening": [("/**", ["GET"], "user"), ("/admin/**", ["GET"], "admin"),
                                                      ("/admin/team/**", ["GET"], "user"),
                                                      ("/admin/team/pub/**", ["GET"], "public")],
            "the opening's own address with other methods": [("/admin/**", ["GET"], "admin"),
                                                             ("/admin/team/**", ["GET"], "user"),
                                                             ("/admin/team", ["GET", "OPTIONS"], "user")],
            "an address of the same rule inside the opening": [("/admin/**", ["GET"], "admin"),
                                                               ("/admin/team/**", ["GET"], "user"),
                                                               ("/admin/team/roster", ["GET"], "user")],
        }
        for name, rows in refused.items():
            with self.subTest(refused=name):
                got = self.rule(self.routes(rows))
                self.assertTrue(got and all("(A3, rule 4)" in e for e in got), got)
        allowed = {
            "a user folder inside a public folder that is no opening": [("/**", ["GET"], "public"),
                                                                        ("/members/**", ["GET"], "user"),
                                                                        ("/members/list", ["GET"], "user")],
            "an opening inside a stricter folder alone": [("/admin/**", ["GET"], "admin"), ("/admin/help", ["GET"], "public")],
            "a role folder opening with nothing inside": [("/admin/**", ["GET"], "admin"), ("/admin/team/**", ["GET"], "user")],
            "the opening folder's own address with its rule and methods": [("/admin/**", ["GET"], "admin"),
                                                                            ("/admin/team/**", ["GET"], "user"),
                                                                            ("/admin/team", ["GET"], "user")],
        }
        for name, rows in allowed.items():
            with self.subTest(allowed=name):
                self.assertEqual(self.rule(self.routes(rows)), [])

    def test_names_that_differ_only_in_a_suffix_share_one_rule(self):
        for rows in ([("/report", ["GET"], "user"), ("/report.json", ["GET"], "admin")],
                     [("/admin/**", ["GET"], "admin"), ("/admin.json", ["GET"], "user")],
                     [("/r/report.csv", ["GET"], "user"), ("/r/report.json", ["GET"], "admin")]):
            with self.subTest(rows=rows):
                self.assertTrue(any("(A3, rule 2)" in e for e in self.rule(self.routes(rows))))
        self.assertEqual(self.rule(self.routes([("/report", ["GET"], "editor"), ("/report.json", ["GET"], "editor")])), [])
        self.assertEqual(self.rule(self.routes([("/a/report", ["GET"], "user"), ("/b/report.json", ["GET"], "admin")])), [])

    def test_a_post_is_no_more_open_than_the_route_around_it(self):
        refused = {
            "public POST in a user folder": [("/**", ["GET"], "user"), ("/feedback", ["POST"], "public")],
            "user POST beside admin GET": [("/notes/today", ["POST"], "user"), ("/notes/today", ["GET"], "admin")],
            "user POST inside an admin folder": [("/notes/today", ["POST"], "user"), ("/notes/**", ["GET", "DELETE"], "admin")],
            "a product's webhook inside [any]": [("/**", ["any"], "staff"), ("/hooks/in", ["POST"], "webhook")],
        }
        allowed = {
            "admin POST inside a user folder": [("/**", ["GET", "POST"], "user"), ("/admin/approve", ["POST"], "admin")],
            "public GET beside role POST": [("/feed", ["GET"], "public"), ("/feed", ["POST"], "admin")],
            "a platform POST": [("/x", ["POST"], "platform"), ("/x", ["GET"], "admin")],
            "a POST-only folder": [("/hooks/**", ["POST"], "webhook"), ("/hooks/a", ["POST"], "webhook")],
        }
        hooks = {"grants": {"webhooks": [{"path": p, "methods": ["POST"], "check": "app", "why": "x"}
                                         for p in ("/hooks/in", "/hooks/**", "/hooks/a")]}}
        for name, rows in refused.items():
            with self.subTest(refused=name):
                self.assertTrue(any("(A3, rule 3)" in e for e in self.rule(self.routes(rows), hooks)))
        for name, rows in allowed.items():
            with self.subTest(allowed=name):
                self.assertFalse(any("(A3, rule 3)" in e for e in self.rule(self.routes(rows), hooks)))

    def test_an_address_is_stricter_or_an_opening_and_never_crossed(self):
        # Inside a folder an address may admit no more than the folder, or
        # everyone the folder admits; one admitting neither is refused.
        stricter = [("/**", ["GET"], "public"), ("/report", ["GET"], "admin")]
        opening = [("/**", ["GET"], "admin"), ("/report", ["GET"], "public")]
        crossed = [("/**", ["GET"], "user"), ("/hooks/in", ["POST"], "webhook")]
        self.assertEqual([self.refused(r) for r in (stricter, opening, crossed)], [False, False, True])
        # One address with two rules is refused unless one admits the other's people.
        self.assertTrue(self.refused([("/x", ["GET"], "user"), ("/x", ["POST"], "webhook")]))

    def test_app_webhooks_with_a_shared_stem_have_one_rule(self):
        paths = ["/hooks", "/hooks.json"]
        decisions = {"grants": {"webhooks": [
            {"path": path, "methods": ["POST"], "check": "app", "why": "deliveries"}
            for path in paths]}}
        for ordered in (paths, paths[::-1]):
            with self.subTest(paths=ordered):
                routes = self.routes([(path, ["POST"], "webhook") for path in ordered])
                self.assertEqual(self.rule(routes, decisions), [])
                self.assertEqual(lib.openings(routes, decisions), [False, False])

    def test_the_break_rounds_copies(self):
        # Round 15 and 16's folder copy and product copy are accepted.
        fold = [("/**", ["GET"], "public"), ("/admin/**", ["GET", "POST"], "admin"), ("/admin/help", ["GET"], "public"),
                ("/admin/pub/**", ["GET"], "public"), ("/report", ["GET"], "admin"), ("/exports/**", ["GET"], "admin"),
                ("/hooks/mail", ["POST"], "webhook")]
        self.assertEqual(self.rule(self.routes(fold), {"grants": {"webhooks": [
            {"path": "/hooks/mail", "methods": ["POST"], "check": "app", "why": "x"}]}}), [])
        tpa = [("/**", ["any"], "user"), ("/admin/**", ["any"], "admin"), ("/status/**", ["GET"], "public")]
        self.assertEqual(self.rule(self.routes(tpa), {"grants": {"third_party": {"why": "x"}}}), [])

    def test_three_hundred_routes_are_checked_quickly(self):
        import time
        shapes = {
            "pages": [(f"/l{i}/m{i}.e{i}", ["GET"], ("user", "admin", "editor")[i % 3]) for i in range(299)]
            + [("/**", ["GET"], "public")],
            "folders": [(f"/a{i}/**", ["GET", "POST"], ("user", "admin")[i % 2]) for i in range(150)]
            + [(f"/a{i}/x", ["GET"], "user") for i in range(150)],
            "nested": [("/" + "/".join(["d"] * (i % 15 + 1)) + f"/f{i}/**", ["GET"], "user") for i in range(300)],
        }
        for name, rows in shapes.items():
            with self.subTest(shape=name):
                start = time.monotonic()
                self.rule(self.routes(rows))
                self.assertLess(time.monotonic() - start, 10)

    def test_a_readers_list_must_include_person(self):
        # J4: [network] alone would refuse the people A3 says the route admits.
        d = load(BASE + "  - { path: /board, methods: [GET], who: user, readers: [network] }\n")
        self.assertTrue(any("readers without person" in e for e in lib.check_declaration(d)))
        d = load(BASE + "  - { path: /board, methods: [GET], who: user, readers: [person, network] }\n")
        self.assertFalse(any("readers without person" in e for e in lib.check_declaration(d)))

    def test_one_pattern_may_differ_by_method_and_who(self):
        routes = [{"path": "/feed", "methods": ["GET"], "who": "public"},
                  {"path": "/feed", "methods": ["POST"], "who": "admin"}]
        self.assertEqual(lib.check_routes(routes), [])

    def test_any_includes_every_method(self):
        routes = [{"path": "/**", "methods": ["any"], "who": "user"},
                  {"path": "/**", "methods": ["GET"], "who": "public"}]
        self.assertTrue(any("both allow GET" in e for e in lib.check_routes(routes)))

    def test_too_many_routes_are_refused(self):
        routes = [{"path": f"/r{i}", "methods": ["GET"], "who": "user"} for i in range(lib.MAX_ROUTES + 1)]
        d = load(BASE)
        d["routes"] = routes
        self.assertTrue(any("at most" in e for e in lib.check_declaration(d)))


class Grants(unittest.TestCase):
    def pair(self, extra_decl="", extra_dec=""):
        return lib.check_pair(load(BASE + extra_decl), load(BASE_DECISIONS + extra_dec))

    def test_a_plain_copy_needs_no_grant(self):
        self.assertEqual(self.pair(), [])

    def test_webhook_grant_matches_the_declared_path_and_methods(self):
        decl = load(BASE)
        decl["routes"] = [{"path": "/hooks/receipts", "methods": ["GET", "POST"], "who": "webhook"}]
        grant = {"path": "/hooks/receipts", "methods": ["GET", "POST"], "check": "app", "why": "receipts"}
        decisions = {"grants": {"webhooks": [grant]}}
        self.assertEqual(lib.check_pair(decl, decisions), [])

        grant["methods"] = ["GET", "PUT"]
        errors = lib.check_pair(decl, decisions)
        self.assertIn("the webhook route /hooks/receipts with POST", errors[0])
        self.assertIn("check: app", errors[0])
        self.assertIn("grants webhooks for /hooks/receipts with PUT", errors[1])

        grant.update(path="/hooks/Receipts", methods=["GET", "POST"])
        errors = lib.check_pair(decl, decisions)
        self.assertTrue(any("the webhook route /hooks/receipts with POST" in e for e in errors), errors)
        self.assertTrue(any("grants webhooks for /hooks/Receipts with POST" in e for e in errors), errors)

    def test_direct_checks_refuse_a_webhook_grant_without_check_app(self):
        decl = load(BASE)
        decl["routes"] = [{"path": "/hooks/receipts", "methods": ["POST"], "who": "webhook"}]
        grant = {"path": "/hooks/receipts", "methods": ["POST"], "why": "receipts"}
        for fields in ({}, {"check": {"header": "X-Hook-Token"}}, {"check": "other"}):
            with self.subTest(check=fields):
                decisions = {"grants": {"webhooks": [dict(grant, **fields)]}}
                errors = lib.check_pair(decl, decisions)
                self.assertTrue(any("must name check: app" in e for e in errors), errors)
                self.assertTrue(any("does not grant it" in e for e in errors), errors)
                self.assertIn("must name check: app", lib.route_rules(decl, decisions)[0])
                with self.assertRaisesRegex(lib.Refused, "must name check: app"):
                    lib.openings(decl["routes"], decisions)

    def test_a_tier_of_its_own_names_a_declared_service(self):
        # A7: a service may have the data tier; a name that backbar.yaml does
        # not declare as a service is refused, and the schema refuses app,
        # the web service, which Caddy reaches.
        svc = "services:\n  - { name: cache, image: redis:7-alpine }\n"
        pin = "services: { cache: redis:7-alpine@" + DIGEST + " }\n"
        self.assertEqual(self.pair(svc, pin + "deploy: { tiers: { cache: data } }\n"), [])
        out = self.pair(svc, pin + "deploy: { tiers: { db: data } }\n")
        self.assertTrue(any("declares no service of that name" in e for e in out), out)
        errors = lib.Validator().validate(load(BASE_DECISIONS + "deploy: { tiers: { app: data } }\n"), "decisions")
        self.assertNotEqual(errors, [])

    def test_two_folders_that_share_a_volume_name_are_refused(self):
        # A2.2: the renderer names a volume from its folder, so /app/.tmp and
        # /app/tmp, or /Data and /data, would share one; the check refuses
        # them, so the check and the render agree.
        for a, b in (("/app/.tmp", "/app/tmp"), ("/Data", "/data"), ("/a-b", "/a_b")):
            with self.subTest(a=a, b=b):
                d = load(BASE + f"storage:\n  - {{ path: {a}, kind: data }}\n  - {{ path: {b}, kind: cache }}\n")
                out = lib.check_declaration(d)
                self.assertTrue(any("volumes of the same name" in e for e in out), out)
        d = load(BASE + "storage:\n  - { path: /app/.tmp, kind: temp }\n  - { path: /app/tmp, kind: cache }\n")
        self.assertFalse(any("volumes of the same name" in e for e in lib.check_declaration(d)))

    def test_tz_is_a_zone_name(self):
        # A6: TZ in an environment is a time-zone name, in the form the
        # server's own zone takes.
        v = lib.Validator()
        for tz, ok in (("Australia/Perth", True), ("UTC", True), ("America/Argentina/Buenos_Aires", True),
                       ("Etc/GMT+10", False), (":/etc/shadow", False), ("../../etc/passwd", False),
                       ("Australia/Perth\nX=1", False), ("", False),
                       ("A" * 64, True), ("A" * 65, False), ("A" * 200000, False)):
            with self.subTest(tz=tz):
                d = load(BASE)
                d["run"] = {"environment": {"TZ": tz}}
                self.assertEqual(v.validate(d, "backbar") == [], ok)

    def test_each_stale_grant_is_refused(self):
        for grant, phrase in (("grants: { data: { class: personal, why: x } }", "data:"),
                              ("grants: { resources: { memory: 512m, why: x } }", "resources.memory"),
                              ("grants: { browser: { hosts: [{ host: cdn.example.org, use: [script], why: x }] } }",
                               "browser host cdn.example.org"),
                              ("grants: { directory: [{ group: staff, why: x }] }", "directory group staff"),
                              ("grants: { readers: { network: { networks: [ward-4], why: x } } }", "readers.network"),
                              ("services: { db: postgres:16@" + DIGEST + " }", "a pin for the service db")):
            with self.subTest(grant=grant):
                out = self.pair(extra_dec=grant + "\n")
                self.assertTrue(any("stale" in e and phrase in e for e in out), out)

    def test_product_treatment_needs_a_declaration_form_from_a4(self):
        grant = "grants: { third_party: { why: x } }\n"
        for extra in ("", "browser: { framable: false }\n"):
            with self.subTest(extra=extra):
                out = self.pair(extra, grant)
                self.assertEqual(len(out), 1, out)
                self.assertIn("grants third_party, which backbar.yaml does not ask for", out[0])
        # A specific route lets a product use a single A4 form without
        # also needing the whole-site rule.
        for form in ("login: own", "websocket: true", "max_body: 10m", "outbound: any"):
            with self.subTest(form=form):
                d = load(BASE.replace("path: /**", "path: /") + form + "\n")
                x = load(BASE_DECISIONS + grant)
                if form == "outbound: any":
                    x["grants"]["outbound"] = {"any": True, "why": "x"}
                self.assertEqual(lib.check_declaration(d), [])
                self.assertEqual(lib.check_pair(d, x), [])

    def test_inert_site_defaults_do_not_justify_a_product_grant(self):
        grant = load(BASE_DECISIONS + "grants: { third_party: { why: x } }\n")
        base = BASE.replace("path: /**", "path: /")
        for extra, route in (
                ("websocket: false", ""),
                ("max_body: 1k", ""),
                ("max_body: 1m", ""),
                ("max_body: 1000k", ""),
                ("websocket: true", ", websocket: true"),
                ("max_body: 2m", ", max_body: 3m")):
            with self.subTest(extra=extra, route=route):
                d = load(base.replace("who: user", "who: user" + route) + extra + "\n")
                self.assertEqual(lib.check_declaration(d), [])
                out = lib.check_pair(d, grant)
                self.assertEqual(len(out), 1, out)
                self.assertIn("grants third_party, which backbar.yaml does not ask for", out[0])
                # Site-wide keys remain reserved to products even when inert.
                self.assertTrue(lib.check_pair(d, load(BASE_DECISIONS)))
        post = load(base.replace("[GET]", "[POST]") + "websocket: true\n")
        self.assertEqual(lib.check_declaration(post), [])
        self.assertIn("grants third_party", " ".join(lib.check_pair(post, grant)))
        for extra in ("max_body: 1001k", "websocket: false\nlogin: own"):
            self.assertEqual(lib.check_pair(load(base + extra + "\n"), grant), [])

    def test_only_routes_the_product_can_serve_count(self):
        grant = load(BASE_DECISIONS + "grants: { third_party: { why: x } }\n")
        for path, who in (("/reserved", "platform"), ("/report", "user")):
            for form in ("websocket", "max_body", "any"):
                with self.subTest(path=path, form=form):
                    d = load(BASE)
                    # /report.json owns the whole stem before /report, even on a 405.
                    d["routes"] = [
                        {"path": path, "who": who, "methods": ["any" if form == "any" else "GET"]},
                        {"path": "/report.json", "who": "user", "methods": ["GET"],
                         "websocket": True, "max_body": "1m"}]
                    if form != "any":
                        d[form] = True if form == "websocket" else "2m"
                    self.assertEqual(lib.check_declaration(d) + lib.route_rules(d, grant), [])
                    out = lib.check_pair(d, grant)
                    self.assertEqual(len(out), 1, out)
                    self.assertIn("grants third_party", out[0])
                    d["routes"][0].update(path="/other", who="user")
                    self.assertEqual(lib.check_pair(d, grant), [])

    def test_only_a_change_to_an_applicable_route_counts(self):
        d = load(BASE)
        d["routes"] = [{"path": "/hooks", "methods": ["POST"], "who": "webhook"}]
        x = load(BASE_DECISIONS)
        x["grants"] = {"third_party": {"why": "x"}, "webhooks": [
            {"path": "/hooks", "methods": ["POST"], "check": "app", "why": "signed"}]}
        d["websocket"] = True  # The site setting does not apply to webhooks.
        d["max_body"] = "256k"
        self.assertEqual(lib.check_declaration(d), [])
        out = lib.check_pair(d, x)
        self.assertEqual(len(out), 1, out)
        self.assertIn("grants third_party", out[0])
        d["max_body"] = "257k"
        self.assertEqual(lib.check_pair(d, x), [])

    def test_a_third_party_product_may_not_ask_framable(self):
        # Owner, 17 December 2026: framing for third-party products is not in version 1 (A2.5).
        tp = "third_party: { why: x }"
        for decl, dec in (("browser: { framable: true }\n",
                           f"grants: {{ {tp}, browser: {{ framable: {{ copies: [frontdesk], why: x }} }} }}\n"),
                          ("browser: { framable: true }\n", f"grants: {{ {tp} }}\n"),
                          ("", f"grants: {{ {tp}, browser: {{ framable: {{ copies: [frontdesk], why: x }} }} }}\n")):
            with self.subTest(decl=decl, dec=dec):
                out = self.pair(decl, dec)
                self.assertEqual(len([e for e in out if "cannot ask browser.framable in version 1" in e]), 1, out)
                self.assertFalse(any("browser.framable" in e and ("stale" in e or "does not grant" in e)
                                     for e in out), out)
        # A form of A4 with framable is refused from backbar.yaml alone, and the
        # pair does not report it a second time, with the grant or without it.
        for form in ("routes:\n  - { path: /**, methods: [any], who: user }\n", "login: own\n",
                     "outbound: any\n", "websocket: true\n", "max_body: 10m\n"):
            decl = BASE.split("routes:")[0] + (form if form.startswith("routes:") else
                                               BASE[BASE.index("routes:"):] + form)
            d = load(decl + "browser: { framable: true }\n")
            with self.subTest(form=form):
                self.assertEqual([e for e in lib.check_declaration(d) if "browser.framable" in e],
                                 [lib.FRAMABLE_PRODUCT])
                for grants in (f"grants: {{ {tp} }}\n",
                               f"grants: {{ {tp}, browser: {{ framable: {{ copies: [frontdesk], why: x }} }} }}\n",
                               ""):
                    out = lib.check_pair(d, load(BASE_DECISIONS + grants))
                    self.assertFalse(any("browser.framable" in e for e in out), out)
        # GET alone, or framable: false, leaves the file to the pair.
        self.assertEqual(lib.check_declaration(load(BASE + "browser: { framable: true }\n")), [])
        self.assertEqual(lib.check_declaration(load(BASE.replace("[GET]", "[any]") + "browser: { framable: false }\n")), [])
        # An app built for Backbar keeps framable.
        self.assertEqual(self.pair("browser: { framable: true }\n",
                                   "grants: { browser: { framable: { copies: [frontdesk], why: x } } }\n"), [])

    def test_run_environment_may_not_shadow_a_setting(self):
        d = load(BASE + "settings: [{ name: API_KEY, secret: true, required: true }]\n"
                        "run: { environment: { API_KEY: fixed } }\n")
        self.assertTrue(any("run.environment sets API_KEY" in e for e in lib.check_declaration(d)))

    def test_a_grant_is_spelt_as_its_ask(self):
        decl = load(BASE.replace("class: none", "class: personal"))
        out = lib.check_pair(decl, load(BASE_DECISIONS + "grants: { data: { class: health, why: x } }\n"))
        self.assertTrue(any("must be the same" in e for e in out), out)

    def test_relax_and_unbacked_folders_are_granted_as_asked(self):
        svc = ("storage: [{ path: /c, kind: data, backup: none }]\nservices:\n  - { name: db, image: mongo:8.0, "
               "health: { command: [CMD, true] }, relax: [root], capabilities: [CHOWN] }\n")
        pin = 'services: { db: "mongo:8.0@sha256:' + "1" * 64 + '" }\n'
        grants = ("grants:\n  relax: [{ service: db, relax: [root], capabilities: [CHOWN], why: x }]\n"
                  "  unbacked: [{ service: app, path: /c, why: x }]\n")
        self.assertEqual(self.pair(svc, pin + grants), [])
        out = self.pair(svc, pin + grants.replace("[CHOWN]", "[CHOWN, KILL]"))
        self.assertTrue(any("asks for relax for db" in e for e in out), out)
        out = self.pair(svc, pin)
        self.assertTrue(any("backup: none for /c of app" in e for e in out), out)
        out = self.pair("", grants)
        self.assertTrue(any("stale" in e and "relax" in e for e in out), out)
        self.assertTrue(any("stale" in e and "unbacked" in e for e in out), out)

    def test_the_web_services_relax_is_granted_with_no_service(self):
        web = "relax: [root]\ncapabilities: [CHOWN, SETUID, SETGID]\n"
        given = "grants:\n  relax: [{ relax: [root], capabilities: [SETGID, SETUID, CHOWN], why: x }]\n"
        self.assertEqual(self.pair(web, given), [])
        out = self.pair(web)
        self.assertTrue(any("asks for relax for the web service" in e for e in out), out)
        out = self.pair("", given)
        self.assertTrue(any("grants relax for the web service" in e and "stale" in e for e in out), out)
        out = self.pair(web, given.replace("[root], cap", "[root, writable_root], cap"))
        self.assertTrue(any("asks for relax for the web service" in e for e in out), out)

    def test_a_products_main_container_follows_the_engine_rules(self):
        # Round 21, I1: A4 counts a product's main container as a container
        # with its own image, so A2.2's engine rules apply to the image pinned.
        couch = f"image: couchdb:3.4@{DIGEST}\n"
        dec = f"backbar-decisions: 1\n{couch}"
        unbacked = "grants: { unbacked: [{ service: app, path: /opt/couchdb/data, why: x }] }\n"
        for entry, phrase in (("{ path: /opt/couchdb/data, kind: data }", "takes the default backup, files"),
                              ("{ path: /opt/couchdb/data, kind: data, backup: files }", "uses backup: files"),
                              ("{ path: /opt/couchdb/data, kind: data, backup: sqlite }", "uses backup: sqlite"),
                              ("{ path: /opt/couchdb/data, kind: cache }", "is a cache folder")):
            with self.subTest(entry=entry):
                out = lib.check_pair(load(BASE + f"storage: [{entry}]\n"), load(dec))
                self.assertTrue(any(phrase in e and "the app's image couchdb:3.4 is a known database engine" in e
                                    for e in out), out)
        ok = load(BASE + "storage: [{ path: /opt/couchdb/data, kind: data, backup: none }]\n")
        self.assertEqual(lib.check_pair(ok, load(dec + unbacked)), [])
        # An image that is no engine keeps its files as before.
        files = load(BASE + "storage: [{ path: /data, kind: data }]\n")
        self.assertEqual(lib.check_pair(files, load(BASE_DECISIONS)), [])

    def test_a_relax_grant_is_one_set_for_each_service(self):
        svc = ("services:\n  - { name: db, image: mongo:8.0, health: { command: [CMD, true] }, "
               "relax: [root, writable_root], capabilities: [CHOWN, KILL] }\n")
        pin = 'services: { db: "mongo:8.0@sha256:' + "1" * 64 + '" }\n'
        same = "grants:\n  relax: [{ service: db, relax: [writable_root, root], capabilities: [KILL, CHOWN], why: x }]\n"
        self.assertEqual(self.pair(svc, pin + same), [])
        twice = ("grants:\n  relax:\n    - { service: db, relax: [root, writable_root], capabilities: [CHOWN, KILL], why: x }\n"
                 "    - { service: db, relax: [root], why: y }\n")
        out = self.pair(svc, pin + twice)
        self.assertEqual(len(out), 1, out)
        self.assertIn("grants relax for db 2 times", out[0])
        unbacked = "storage: [{ path: /c, kind: data, backup: none }]\n"
        out = self.pair(unbacked, "grants:\n  unbacked: [{ service: app, path: /c, why: x }, { service: app, path: /c, why: y }]\n")
        self.assertTrue(any("grants unbacked for /c of app 2 times" in e for e in out), out)

    def test_the_proxy_address_is_the_one_platform_setting_a_value_may_name(self):
        d = load(BASE + 'run: { environment: { TRUSTED: "${BACKBAR_PROXY_ADDRESS}" } }\n')
        self.assertEqual(lib.check_declaration(d), [])
        d = load(BASE + 'run: { environment: { MAIL: "${SMTP_PASSWORD}" } }\n')
        self.assertTrue(any("${SMTP_PASSWORD}" in e for e in lib.check_declaration(d)))

    def test_memory_within_the_default_needs_no_grant(self):
        self.assertEqual(self.pair(extra_decl="resources: { memory: 256m }\n"), [])
        self.assertNotEqual(self.pair(extra_decl="resources: { memory: 257m }\n"), [])

    def test_a_service_above_the_default_memory_needs_its_grant(self):
        decl = BASE + "services: [{ name: worker, image: app, memory: 512m }]\n"
        out = lib.check_pair(load(decl), load(BASE_DECISIONS))
        self.assertTrue(any("resources: { services: { worker: 512m }, why: ... }" in e for e in out), out)
        given = "grants: { resources: { services: { worker: 512m }, why: x } }\n"
        self.assertEqual(lib.check_pair(load(decl), load(BASE_DECISIONS + given)), [])
        other = "grants: { resources: { services: { worker: 1g }, why: x } }\n"
        self.assertNotEqual(lib.check_pair(load(decl), load(BASE_DECISIONS + other)), [])
        stale = "grants: { resources: { services: { worker: 512m, cron: 512m }, why: x } }\n"
        out = lib.check_pair(load(decl), load(BASE_DECISIONS + stale))
        self.assertTrue(any("stale" in e and "resources.services.cron" in e for e in out), out)

    def test_a_memory_size_is_binary(self):
        self.assertEqual(lib.memory_bytes("16m"), 16_777_216)
        self.assertEqual(lib.memory_bytes("1k"), 1024)
        self.assertEqual(lib.memory_bytes("1g"), 1_073_741_824)
        # 262144k is 256m exactly, so it needs no grant.
        self.assertEqual(self.pair(extra_decl="resources: { memory: 262144k }\n"), [])

    def test_a_pin_must_name_the_declared_image(self):
        decl = BASE + "services: [{ name: db, image: postgres:16-alpine }]\n"
        good = lib.check_pair(load(decl), load(BASE_DECISIONS + f"services: {{ db: postgres:16-alpine@{DIGEST} }}\n"))
        self.assertEqual(good, [])
        bad = lib.check_pair(load(decl), load(BASE_DECISIONS + f"services: {{ db: postgres:17@{DIGEST} }}\n"))
        self.assertTrue(any("must name the same image" in e for e in bad), bad)

    def test_max_body_at_ten_megabytes_needs_no_grant(self):
        decl = BASE.replace("who: user }", "who: user, max_body: 10m }")
        self.assertEqual(lib.check_pair(load(decl), load(BASE_DECISIONS)), [])


class Services(unittest.TestCase):
    """The service rules of A2.2 and A5, on check_declaration alone (the
    schema keys of revision 11, such as health, come with #30)."""
    PG = 'image: postgres:16-alpine, storage: [{ path: /var/lib/postgresql/data, kind: data, backup: postgres }]'

    def errors(self, services, extra=""):
        d = load(BASE + "settings: [{ name: DATABASE_PASSWORD, secret: true, required: true }]\n" + extra
                 + ("services:\n" + "".join(f"  - {{ {s} }}\n" for s in services) if services else ""))
        return lib.check_declaration(d)

    def test_cards_need_a_card_role_and_a_card_page(self):
        # A3 of revision 17: a card page is on a card role's or user's
        # address, and a card role belongs to an app with a card page.
        def check(roles, routes):
            return lib.check_declaration(load(BASE.replace("routes:\n  - { path: /**, methods: [GET], who: user }\n", "")
                                              + f"roles: {roles}\nroutes:\n" + "".join(f"  - {r}\n" for r in routes)))
        oncall = "[{ name: oncall, label: On call, card: true }, { name: clerk, label: Clerk }]"
        self.assertEqual(check(oncall, ['{ path: /today, methods: [GET], who: oncall, card_page: "Today" }']), [])
        self.assertEqual(check(oncall, ['{ path: /today, methods: [GET], who: user, card_page: "Today" }']), [])
        out = check(oncall, ['{ path: /today, methods: [GET], who: clerk, card_page: "Today" }'])
        self.assertTrue(any("carries card_page, so its who must be user or a role with card: true" in e for e in out), out)
        out = check(oncall, ['{ path: /today, methods: [GET], who: oncall }'])
        self.assertTrue(any("roles: oncall has card: true, and a card can be made only" in e for e in out), out)

    def test_a_postgresql_service_with_its_own_database_passes(self):
        self.assertEqual(self.errors([f"name: db, {self.PG}, environment: {{ POSTGRES_DB: records }}"]), [])
        self.assertEqual(self.errors([f"name: db, {self.PG}, environment: {{ POSTGRES_DB: {'a' * 34} }}"]), [])
        self.assertEqual(self.errors([f"name: db, {self.PG}, environment: {{ POSTGRES_DB: _a1, POSTGRES_USER: app_1 }}"]), [])

    def test_a_postgresql_service_names_a_database_of_its_own(self):
        for env, phrase in (("{}", "must set POSTGRES_DB"), ("{ POSTGRES_DB: postgres }", "database postgres"),
                            ("{ POSTGRES_DB: template1 }", "database template1"),
                            ('{ POSTGRES_DB: "${DATABASE_PASSWORD}" }', "must set POSTGRES_DB"),
                            ('{ POSTGRES_DB: "-fx" }', "must set POSTGRES_DB"),
                            ('{ POSTGRES_DB: records, POSTGRES_USER: "a b" }', "must set POSTGRES_DB"),
                            ("{ POSTGRES_DB: Records }", "must set POSTGRES_DB"),
                            ("{ POSTGRES_DB: records, POSTGRES_USER: App }", "must set POSTGRES_DB"),
                            ("{ POSTGRES_DB: " + "a" * 64 + " }", "must set POSTGRES_DB"),
                            ("{ POSTGRES_DB: " + "a" * 35 + " }", "must set POSTGRES_DB")):
            with self.subTest(env=env):
                out = self.errors([f"name: db, {self.PG}, environment: {env}"])
                self.assertTrue(any(phrase in e for e in out), out)

    def test_each_postgresql_service_is_dumped_on_its_own(self):
        self.assertEqual(self.errors([f"name: db, {self.PG}, environment: {{ POSTGRES_DB: a }}",
                                      f"name: db2, {self.PG}, environment: {{ POSTGRES_DB: b }}"]), [])
        d = load(BASE + "storage: [{ path: /data, kind: data, backup: postgres }]\n")
        self.assertTrue(any("the app's own folders use files, sqlite or none" in e for e in lib.check_declaration(d)))

    def test_any_image_may_keep_data_unbacked_and_files_only_off_an_engine(self):
        for image in ("mysql:8", "mongo:7", "redis:7-alpine", "docker.io/bitnami/valkey:8", "minio/minio:latest"):
            with self.subTest(image=image):
                self.assertEqual(self.errors([f"name: kv, image: {image}, "
                                              "storage: [{ path: /data, kind: data, backup: none }]"]), [])
        for image in ("minio/minio:latest", "ghcr.io/example-org/store:1"):
            for entry in ("{ path: /data, kind: data, backup: files }", "{ path: /data, kind: data }"):
                with self.subTest(image=image, entry=entry):
                    self.assertEqual(self.errors([f"name: kv, image: {image}, storage: [{entry}]"]), [])

    def test_a_service_keeps_sqlite_and_postgres_folders_as_the_rules_say(self):
        # Revision 17: sqlite is allowed on a folder of any container whose image is no engine.
        self.assertEqual(self.errors(["name: store, image: minio/minio:latest, "
                                      "storage: [{ path: /data, kind: data, backup: sqlite }]"]), [])
        out = self.errors(["name: kv, image: mongo:8.0, storage: [{ path: /data, kind: data, backup: sqlite }]"])
        self.assertTrue(any("uses backup: sqlite, and its image mongo:8.0 is a known database engine" in e for e in out), out)
        self.assertEqual(self.errors(["name: worker, image: app, command: [/app/w]"],
                                     extra="storage: [{ path: /data, kind: data, backup: sqlite }]\n"), [])
        out = self.errors([f"name: db, {self.PG.replace(']', ', { path: /srv/b, kind: data, backup: postgres }]')}, "
                           "environment: { POSTGRES_DB: a }"])
        self.assertEqual(len(out), 1, out)
        self.assertIn("more than one backup: postgres folder", out[0])

    # The round 18 break's 21 images that run a database engine, and two that do not.
    ENGINE_IMAGES = (
        "mariadb:11.4", "docker.io/library/postgres:16", "pgvector/pgvector:pg16", "ankane/pgvector",
        "ghcr.io/immich-app/postgres:14", "lscr.io/linuxserver/mariadb:latest", "linuxserver/mariadb",
        "mysql/mysql-server:8.0", "container-registry.oracle.com/mysql/community-server:9.1",
        "public.ecr.aws/docker/library/postgres:16", "registry-1.docker.io/library/mariadb:11",
        "index.docker.io/library/redis:7", "localhost:5000/postgres:16", "quay.io/mongodb/mongodb-community-server:7.0-ubi9",
        "mongodb/mongodb-enterprise-server:7.0", "redis/redis-stack:latest", "eqalpha/keydb",
        "docker.dragonflydb.io/dragonflydb/dragonfly", "apache/couchdb:3", "cockroachdb/cockroach:v24.1",
        "bitnami/postgresql-repmgr:16")

    def test_a_known_database_engine_never_keeps_plain_files(self):
        self.assertEqual(len(self.ENGINE_IMAGES), 21)
        for image in self.ENGINE_IMAGES:
            with self.subTest(image=image):
                out = self.errors([f"name: db, image: {image}, health: {{ command: [CMD, true] }}, "
                                   "storage: [{ path: /data, kind: data, backup: files }]"])
                self.assertTrue(any("is a known database engine" in e for e in out), out)
        for image in ("ghcr.io/example-org/mariadb:1", "percona/percona-server-mongodb:7.0"):
            out = self.errors([f"name: db, image: {image}, health: {{ command: [CMD, true] }}, "
                               "storage: [{ path: /data, kind: data, backup: files }]"])
            self.assertTrue(any("is a known database engine" in e for e in out), (image, out))
        for image in ("minio/minio:latest", "nginx:1.27", "ghcr.io/example-org/store:1"):
            with self.subTest(image=image):
                self.assertEqual(self.errors([f"name: store, image: {image}, health: {{ command: [CMD, true] }}, "
                                              "storage: [{ path: /data, kind: data, backup: files }]"]), [])

    def test_an_engine_states_its_backup_and_keeps_no_cache(self):
        # A2.2 of revision 17: files and sqlite, written or by default, never
        # apply to an engine; an engine declares a data folder and no cache.
        cases = (
            ("files by default", "storage: [{ path: /data, kind: data }]", "takes the default backup, files"),
            ("files written", "storage: [{ path: /data, kind: data, backup: files }]", "uses backup: files"),
            ("a cache folder", "storage: [{ path: /data, kind: cache }]", "is a cache folder"),
        )
        for name, rest, phrase in cases:
            with self.subTest(case=name):
                out = self.errors([f"name: kv, image: redis:7.4, {rest}"])
                self.assertEqual(len(out), 1, out)
                self.assertIn(phrase, out[0])
        self.assertEqual(self.errors(["name: kv, image: redis:7.4, storage: [{ path: /data, kind: data, backup: none }]"]), [])
        # An engine with no data folder keeps nothing, which is allowed.
        self.assertEqual(self.errors(["name: kv, image: redis:7.4, command: [redis-server]"]), [])
        self.assertEqual(self.errors(["name: kv, image: redis:7.4, storage: [{ path: /tmp, kind: temp }]"]), [])
        d = load(BASE + "services:\n  - { name: kv, image: redis:7.4, storage: [{ path: /data, kind: data, backup: none, "
                 "database: false }] }\n")
        self.assertTrue(lib.Validator().validate(d, "backbar"))   # revision 17 removes database

    def test_a_container_keeps_only_the_seven_capabilities_and_only_with_root(self):
        base = "name: db, image: ghcr.io/example-org/worker:1, health: { command: [CMD, true] }"
        self.assertEqual(self.errors([base + ", relax: [root], capabilities: [CHOWN, SETUID, SETGID]"]), [])
        out = self.errors([base + ", capabilities: [CHOWN]"])
        self.assertTrue(any("without relax: [root]" in e for e in out), out)
        out = self.errors([base + ", relax: [writable_root], capabilities: [CHOWN]"])
        self.assertTrue(any("without relax: [root]" in e for e in out), out)
        d = load(BASE + "services:\n  - { " + base + ", relax: [root], capabilities: [DAC_READ_SEARCH] }\n")
        self.assertTrue(lib.Validator().validate(d, "backbar"))
        self.assertTrue(any("may keep only" in e for e in lib.check_declaration(d)))
        d = load(BASE + "services:\n  - { " + base + ", relax: [no_health] }\n")
        self.assertTrue(lib.Validator().validate(d, "backbar"))   # revision 17 removes no_health
        # The web service, at the top level (A4, A5).
        self.assertEqual(self.errors([], extra="relax: [root]\ncapabilities: [CHOWN]\n"), [])
        out = self.errors([], extra="capabilities: [CHOWN]\n")
        self.assertTrue(any("the web service keeps capabilities without relax: [root]" in e for e in out), out)
        # A service that runs the app's image shares the web service's.
        out = self.errors(["name: w, image: app, command: [/w], health: { command: [CMD, true] }, relax: [root]"])
        self.assertTrue(any("runs the app's image" in e for e in out), out)

    def test_a_service_may_leave_out_its_health(self):
        # Revision 17: Docker then runs no check, and the deploy waits for the container to run (A5).
        self.assertEqual(self.errors(["name: nightly, image: app, command: [/app/nightly]"]), [])
        self.assertEqual(self.errors(["name: store, image: minio/minio:latest, "
                                      "storage: [{ path: /data, kind: data }]"]), [])
        self.assertEqual(self.errors(["name: nightly, image: app, command: [/app/nightly], "
                                      "health: { command: [CMD, /app/nightly, --check] }"]), [])

    def test_a_ceiling_below_16m_is_refused(self):
        out = self.errors(["name: w, image: app, memory: 8m, health: { command: [CMD, true] }"],
                          extra="resources: { memory: 16383k }\n")
        self.assertTrue(any("resources.memory: 16383k is below 16m" in e for e in out), out)
        self.assertTrue(any("memory: 8m, below 16m" in e for e in out), out)

    def test_run_environment_names_only_declared_settings(self):
        ok = 'run: { environment: { DB_URL: "postgres://app:${DATABASE_PASSWORD}@db/records" } }\n'
        self.assertEqual(self.errors([f"name: db, {self.PG}, environment: {{ POSTGRES_DB: records }}"], ok), [])
        out = self.errors([f"name: db, {self.PG}, environment: {{ POSTGRES_DB: records }}"],
                          ok.replace("DATABASE_PASSWORD", "OTHER"))
        self.assertTrue(any("run.environment names ${OTHER}" in e for e in out), out)


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "apps").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_service_name_cannot_be_mistaken_for_a_volume_helper(self):
        schema = json.loads((lib.SPEC / "backbar.schema.json").read_text())["$defs"]["serviceName"]
        self.assertEqual(schema["not"]["pattern"], rf"^(app|files)$|--|(^|-){lib.UID_INIT_SUFFIX.removeprefix('-')}$")
        declaration = self.root / "backbar.yaml"
        for name in ("uid-init", "worker-uid-init", "worker-init", "fluid-init", "uid-initial", "job-uid-init-x", "init"):
            with self.subTest(name=name):
                declaration.write_text(BASE + f"services:\n  - {{ name: {name}, image: app, command: [/job] }}\n")
                errors = lib.check_files(declaration, None).errors
                service = f"notices--{name}"
                self.assertEqual(bool(errors), name in ("uid-init", "worker-uid-init"), errors)
                self.assertEqual(bool(errors), bool(lib.SCAFFOLD_NAME.match(service)))
                self.assertEqual(bool(errors), lib.uid_owner(service) is not None)

    def test_app_name_matches_the_declaration(self):
        schema = json.loads((lib.SPEC / "backbar.schema.json").read_text())["$defs"]["appName"]
        self.assertEqual(schema["pattern"], lib.APP_NAME.pattern)
        self.assertEqual(schema["not"]["pattern"], lib.FORBIDDEN_APP.pattern)
        allowed = ("a", "a" * 63, "deploy", "deployment", "egress2", "init", "rota-uid", "rota-init-x")
        refused = ("", "A", "a" * 64, "two--parts", "trailing-", "x\n", "egress", "egress-mail",
                   "auth", "auth-ui", "caddy", "caddy-ui", "deploy-x", "ci-smoke", "rota-init", "rota-uid-init")
        for name in allowed + refused:
            with self.subTest(name=name):
                errors = lib.check_server(self.root, name, load(BASE), {"subdomain": "internal-test"})
                self.assertEqual(bool(errors), name in refused, errors)

    def copy(self, name, decl=BASE, dec=BASE_DECISIONS):
        d = self.root / "apps" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "backbar.yaml").write_text(decl)
        (d / "backbar-decisions.yaml").write_text(dec)
        (d / "docker-compose.yml").write_text("services: {}\n")

    def errors(self, name):
        return lib.check_copy(self.root, name).errors

    def allow_local(self, name, port=18090, target=None):
        self.copy(name, dec=BASE_DECISIONS + "grants:\n"
                  f"  loopback: {{ copy: {target or name}, port: {port}, why: the server sends notices }}\n")

    def test_a_local_port_names_the_copy_and_only_one_copy_holds_one(self):
        self.allow_local("notices", target="other")
        self.assertTrue(any("must name this copy" in e for e in self.errors("notices")))
        self.allow_local("notices")
        self.assertEqual(self.errors("notices"), [])
        self.allow_local("other", 18091)
        for name in ("notices", "other"):
            self.assertTrue(any("Only one copy" in e for e in self.errors(name)))
        self.copy("other")
        self.assertEqual(self.errors("notices"), [])

    def test_a_loopback_grant_has_no_choice_of_host_protocol_or_destination(self):
        self.allow_local("notices")
        decisions = self.root / "apps/notices/backbar-decisions.yaml"
        original = decisions.read_text()
        for replacement in ("1024", "65535", "1023", "65536", "true", '"18090"', "18090, host: 0.0.0.0",
                            "18090, protocol: udp", "18090, service: other", "18090, target: 3000"):
            with self.subTest(replacement=replacement):
                decisions.write_text(original.replace("18090", replacement))
                self.assertEqual(not self.errors("notices"), replacement in ("1024", "65535"))
        for missing in ("copy: notices, ", "port: 18090, ", ", why: the server sends notices"):
            decisions.write_text(original.replace(missing, ""))
            self.assertTrue(self.errors("notices"))
        self.copy("notices", decl=BASE + "loopback: { copy: notices, port: 18090, why: test }\n")
        self.assertTrue(self.errors("notices"))

    def test_local_port_must_be_free_on_the_server(self):
        self.allow_local("notices")
        old = self.root / "apps/old"
        old.mkdir()
        legacy = old / "docker-compose.yml"
        for binding in ('"18090:3000"', '"127.0.0.1:18090:3000/tcp"', '"18089-18092:3000-3003"',
                        '{target: 3000, published: "18090", protocol: tcp}', '"${PUBLISH}:3000"'):
            with self.subTest(binding=binding):
                legacy.write_text(f"services:\n  old:\n    ports: [{binding}]\n")
                self.assertTrue(any("18090" in e for e in self.errors("notices")))
        legacy.write_text('services: {old: {ports: ["18090:99/udp", "18091:18090", 18090]}}\n')
        self.assertEqual(self.errors("notices"), [])
        (self.root / "docker-compose.yml").write_text('services: {old: {ports: ["18090:99"]}}\n')
        self.assertTrue(any("18090" in e for e in self.errors("notices")))

    def test_the_local_port_is_checked_in_extra_compose_files(self):
        self.allow_local("notices")
        old = self.root / "apps/old"
        old.mkdir()
        (old / "docker-compose.yml").write_text("services: {}\n")
        (old / "other.yaml").write_text('services: {other: {ports: ["18090:80"]}}\n')
        (self.root / "docker-compose.yml").write_text(
            "include:\n  - apps/old/docker-compose.yml\n  - apps/old/other.yaml\n")
        self.assertTrue(any("old/other.yaml" in e for e in self.errors("notices")))

    def test_a_lone_copy_passes(self):
        self.copy("notices")
        self.assertEqual(self.errors("notices"), [])

    def test_a_subdomain_in_use_is_refused(self):
        # A copy's subdomain is its name unless the tool writes another (A7).
        self.copy("notices")
        self.copy("notices-two")
        self.assertEqual(self.errors("notices-two"), [])
        self.copy("notices-two", dec=BASE_DECISIONS + "subdomain: notices\n")
        self.assertTrue(any("already served by apps/notices" in e for e in self.errors("notices-two")))
        self.copy("notices-two", dec=BASE_DECISIONS + "subdomain: notices-north\n")
        self.assertEqual(self.errors("notices-two"), [])

    def test_only_one_site_can_occupy_the_apex(self):
        apex = BASE_DECISIONS + 'subdomain: "@"\n'
        self.copy("notices", dec=apex)
        self.assertEqual(self.errors("notices"), [])
        self.copy("second", dec=apex)
        self.assertTrue(any("already served by apps/notices" in e for e in self.errors("second")))
        self.copy("second")
        self.assertEqual(self.errors("notices"), [])

        folder = self.root / "apps" / "board"
        folder.mkdir()
        for addresses in ("{$DOMAIN}", "https://{$DOMAIN}:443", "www.{$DOMAIN}, {$DOMAIN}",
                          "www.{$DOMAIN} {$DOMAIN}", '"{$DOMAIN}"', "`{$DOMAIN}`",
                          "{$DOMAIN},\nwww.{$DOMAIN}", "https://{$DOMAIN}/", "https://{$DOMAIN}/news/*",
                          "https://{$DOMAIN:example.org}/news/*", "https://{$DOMAIN}:{$HTTPS_PORT:443}/news/*",
                          "https://{$DOMAIN:example.org}:{$PORT}/news/*",
                          "{$DOMAIN}/news/*\n", "{$DOMAIN}/news/*, \\\n    www.{$DOMAIN}",
                          "{$SCHEME:https://}{$DOMAIN}/news/*", "{$DOMAIN}{$PORT::443}/news/*",
                          "https://[{$DOMAIN}]:443/news/*", "{$DOMAIN}\\  \n",
                          '"{$DOMAIN} /news/*"', '"https:// {$DOMAIN}/news/*"', '"{$DOMAIN} :443/news/*"'):
            with self.subTest(addresses=addresses):
                (folder / "board.caddy").write_text("  " + addresses + " { # a site\n\trespond 404\n}\n")
                self.assertTrue(any("already served by apps/board" in e for e in self.errors("notices")))
        (folder / "board.caddy").write_text("other.{$DOMAIN} {\n\trespond 404\n}\n")
        self.assertEqual(self.errors("notices"), [])

    def test_a_server_with_an_apex_copy_needs_explicit_site_headers(self):
        self.copy("front", dec=BASE_DECISIONS + 'subdomain: "@"\n')
        self.copy("notices")
        folder = self.root / "apps" / "board"
        folder.mkdir()
        site = folder / "board.caddy"
        for address, args in (("{$DOMAIN}/news/*", ""), ("{args[0]}", " {$DOMAIN}/news/*")):
            with self.subTest(address=address):
                site.write_text("(old) {\n    " + address + " {\n        respond 200\n    }\n}\n"
                                "import old" + args + "\n")
                self.assertTrue(any("top-level import" in e and "board.caddy" in e for e in self.errors("front")))
                self.assertEqual(self.errors("notices"), [])
        site.write_text("<<SITE\n{$DOMAIN}/news/*\nSITE {\n    respond 200\n}\n")
        self.assertTrue(any("top-level heredoc" in e and "board.caddy" in e for e in self.errors("front")))
        self.assertEqual(self.errors("notices"), [])
        site.write_text("board.{$DOMAIN} {\n    respond <<BODY\n{$DOMAIN}/news/*\nBODY\n}\n")
        self.assertEqual(self.errors("front"), [])
        # A site can still import its handlers and guard.
        site.write_text("(old) {\n    respond 200\n}\nboard.{$DOMAIN} {\n    import old\n}\n")
        self.assertEqual(self.errors("front"), [])

    def test_sites_in_the_mounted_caddyfile_also_own_their_addresses(self):
        self.copy("front", dec=BASE_DECISIONS + 'subdomain: "@"\n')
        self.copy("notices")
        root = self.root / "Caddyfile"
        root.write_text("{\n    admin off\n}\n{$DOMAIN}/news/* {\n    respond 404\n}\n")
        self.assertTrue(any("already served by Caddyfile" in e for e in self.errors("front")))
        self.assertEqual(self.errors("notices"), [])
        root.write_text("notices.{$DOMAIN} {\n    respond 404\n}\n")
        self.assertTrue(any("already served by Caddyfile" in e for e in self.errors("notices")))
        self.assertEqual(self.errors("front"), [])
        root.write_text("import archive\n")
        self.assertTrue(any("Caddyfile: a top-level import" in e for e in self.errors("front")))

    def test_a_redirect_destination_in_an_import_is_not_a_site_header(self):
        self.copy("notices")
        folder = self.root / "apps" / "board"
        folder.mkdir()
        snippet = folder / "board.caddy"
        for join in (" ", " \\\n    "):
            snippet.write_text("(old) {\n    board.{$DOMAIN} {\n        redir {args[0]}{uri}\n    }\n}\n"
                               "import old" + join + "https://notices.{$DOMAIN}\n")
            self.assertEqual(self.errors("notices"), [])
            snippet.write_text(snippet.read_text() + "notices.{$DOMAIN} {\n    respond 404\n}\n")
            self.assertTrue(any("already served by apps/board" in e for e in self.errors("notices")))

    def test_an_upstream_address_is_not_another_site(self):
        self.copy("notices")
        self.copy("front", dec=BASE_DECISIONS + 'subdomain: "@"\n')
        folder = self.root / "apps" / "board"
        folder.mkdir()
        site = folder / "board.caddy"
        for address in ("{$DOMAIN}", "notices.{$DOMAIN}", "notices.{$DOMAIN:example.org}:{$PORT:443}"):
            with self.subTest(address=address):
                site.write_text("board.{$DOMAIN} {\n"
                                "    reverse_proxy https://" + address + " {\n"
                                "        import strip_public\n    }\n}\n")
                self.assertEqual(self.errors("notices"), [])
                self.assertEqual(self.errors("front"), [])
        site.write_text(site.read_text() + "Notices.{$DOMAIN:example.org}:{$PORT:443} {\n    respond 404\n}\n")
        self.assertTrue(any("already served by apps/board" in e for e in self.errors("notices")))

    def test_hashes_in_a_response_or_address_leave_later_sites_visible(self):
        snippet = ('preview.{$DOMAIN} {\n'
                   '    respond `{"colour":"#336699","caption":"a # b"}`\n'
                   '}\n'
                   '  {$DOMAIN} { # The second site\n    respond 404\n}\n'
                   'notices.{$DOMAIN} {\n    respond 404\n}\n'
                   'news.{$DOMAIN}/news#section {\n    respond 404\n}\n'
                   '{$SCHEME:https}://events.{$DOMAIN}:{$PORT:443} {\n    respond 404\n}\n')
        self.assertEqual(list(lib.snippet_sites(snippet)), ["preview", "@", "notices", "news", "events"])

    def test_response_text_cannot_hide_a_later_site(self):
        # Literal braces inside a response belong to its content. The
        # renderer also accepts responses covering more than one line.
        for reply in ('"open {"', '"open \\" {"', '`first\n{\nsecond`',
                      '<<BODY\nfirst\n{\nsecond\nBODY',
                      '<<BODY\n{ "hello": 42}\nBODY# response'):
            for site in ("{$DOMAIN}", "notices.{$DOMAIN}"):
                with self.subTest(reply=reply, site=site):
                    snippet = ('other.{$DOMAIN} {\n    respond ' + reply + '\n}\n'
                               + site + '/news/* {\n    respond "close }"\n}\n')
                    self.assertEqual(list(lib.snippet_sites(snippet)),
                                     ["other", "@" if site == "{$DOMAIN}" else "notices"])

    def test_a_continued_quoted_line_does_not_open_a_site_block(self):
        snippet = ('other.{$DOMAIN} {\n    respond "Example \\\n{ hello }"\n}\n'
                   '{$DOMAIN}/news/* {\n    respond 404\n}\n')
        self.assertEqual(list(lib.snippet_sites(snippet)), ["other", "@"])

    def test_site_headers_can_span_lines_and_use_defaults(self):
        for header in ("{$DOMAIN}/news/*\n{", "{$DOMAIN}\\\n{", '"  {$DOMAIN}/news/*  " {',
                       "{$SCHEME:https://}{$DOMAIN}/news/* {", "{$DOMAIN}{$PORT::443}/news/* {",
                       "{$SCHEME}://{$DOMAIN}/news/* {", "{$DOMAIN:example.org}\n    {"):
            with self.subTest(header=header):
                self.assertEqual(list(lib.snippet_sites(header + "\n    respond 404\n}\n")), ["@"])
        for join in (",\n", " \\\n", ", \\\n", "\\\n", ",\\\n"):
            with self.subTest(join=join):
                snippet = ("{$DOMAIN}" + join + "    www.{$DOMAIN}\n{\n"
                           "    reverse_proxy https://other.{$DOMAIN}\n}\n")
                self.assertEqual(list(lib.snippet_sites(snippet)), ["@", "www"])

    def test_site_host_is_independent_of_scheme_port_and_path(self):
        for name, expected in (("{$DOMAIN}", "@"), ("News.{$DOMAIN}", "news")):
            for address in (name, "[" + name + "]", "https://[" + name + "]:443/old/*",
                            "http://" + name + ":8080/news", '" [' + name + '] "'):
                for end in (" ", "\\  ", "\\\t", "\\ # continued\n"):
                    with self.subTest(address=address, end=end):
                        snippet = address + end + "{\n    respond 404\n}\n"
                        self.assertEqual(list(lib.snippet_sites(snippet)), [expected])
        self.assertEqual(list(lib.snippet_sites("other.example/{$DOMAIN} {\n    respond 404\n}\n")), [])

    def test_quoted_addresses_keep_their_comma_and_path(self):
        for quote in ('"', '`'):
            with self.subTest(quote=quote):
                site = (quote + "{$DOMAIN}," + quote + "\n" +
                        quote + "old.{$DOMAIN}" + quote + ",\n" +
                        quote + "news.{$DOMAIN}/a # b" + quote + " { # Comment\n    respond 404\n}\n")
                self.assertEqual(list(lib.snippet_sites(site)), ["@", "old", "news"])

    def test_a_subdomain_a_snippet_serves_is_refused(self):
        (self.root / "apps" / "board").mkdir()
        (self.root / "apps" / "board" / "board.caddy").write_text("notices.{$DOMAIN} {\n\treverse_proxy board:80\n}\n")
        self.copy("notices")
        self.assertTrue(any("already served by apps/board" in e for e in self.errors("notices")))

    def test_the_server_ceiling_wins(self):
        (self.root / "ansible").mkdir()
        (self.root / "ansible" / "inventory.yml").write_text("all:\n  vars:\n    provision_data_class: personal\n")
        decl = BASE.replace("class: none", "class: health")
        self.copy("notices", decl, BASE_DECISIONS + "grants: { data: { class: health, why: x } }\n")
        self.assertTrue(any("The server's ceiling wins" in e for e in self.errors("notices")))

    def test_an_unknown_server_class_holds_a_copy_above_none(self):
        decl = BASE.replace("class: none", "class: personal")
        self.copy("notices", decl, BASE_DECISIONS + "grants: { data: { class: personal, why: x } }\n")
        self.assertTrue(any("cannot be read" in e for e in self.errors("notices")))
        (self.root / "ansible").mkdir()
        inv = self.root / "ansible" / "inventory.yml"
        inv.write_text("a:\n  provision_data_class: personal\nb:\n  provision_data_class: health\n")
        self.assertTrue(any("cannot be read" in e for e in self.errors("notices")))
        inv.write_text("all:\n  vars:\n    provision_data_class: personal\n")
        self.assertEqual(self.errors("notices"), [])
        self.copy("notices")  # class none needs no ceiling
        inv.unlink()
        self.assertEqual(self.errors("notices"), [])

    def test_another_apps_service_may_not_use_the_copys_names(self):
        self.copy("notices")
        (self.root / "apps" / "board").mkdir()
        (self.root / "apps" / "board" / "docker-compose.yml").write_text("services:\n  notices--db: {}\n")
        self.assertTrue(any("declares the service notices--db" in e for e in self.errors("notices")))

    def test_a_reserved_or_malformed_copy_name_is_refused(self):
        for name in ("auth-x", "egress-a", "deploy-records", "Notices", "a--b"):
            with self.subTest(name=name):
                self.copy(name, dec=BASE_DECISIONS + f"subdomain: s{len(name)}\n")
                self.assertTrue(any("name" in e for e in self.errors(name)), self.errors(name))

    def test_framing_copies_must_exist(self):
        decl = BASE + "browser: { framable: true }\n"
        dec = BASE_DECISIONS + "grants: { browser: { framable: { copies: [frontdesk], why: x } } }\n"
        self.copy("notices", decl, dec)
        self.assertTrue(any("which this server does not have" in e for e in self.errors("notices")))
        self.copy("frontdesk", dec=BASE_DECISIONS + "subdomain: frontdesk\n")
        self.assertEqual(self.errors("notices"), [])

    def test_a_copy_without_decisions_is_refused(self):
        self.copy("notices")
        (self.root / "apps" / "notices" / "backbar-decisions.yaml").unlink()
        self.assertTrue(any("no backbar-decisions.yaml" in e for e in self.errors("notices")))

    def test_an_unexpected_failure_refuses_the_copy(self):
        self.copy("notices")
        real = lib.check_server
        lib.check_server = lambda *a: 1 / 0
        try:
            errors = self.errors("notices")
        finally:
            lib.check_server = real
        self.assertTrue(any("could not be checked (ZeroDivisionError" in e for e in errors), errors)

    def test_a_local_declaration_is_identified_by_its_filename(self):
        self.copy("notices")
        run = subprocess.run([sys.executable, str(CLI), "--files", "backbar.yaml"],
                             cwd=self.root / "apps" / "notices", capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "check-backbar: backbar.yaml: OK")

    def test_the_command_line(self):
        self.copy("notices")
        run = subprocess.run([sys.executable, str(CLI), "--root", str(self.root)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.copy("notices", BASE + "email: { purpose: x }\n")
        run = subprocess.run([sys.executable, str(CLI), "--root", str(self.root)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("refused: notices: backbar.yaml asks for email", run.stdout)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
