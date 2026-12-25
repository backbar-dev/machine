#!/usr/bin/env python3
"""Tests for scripts/server/backbar_report.py, the A11 report.

    python3 scripts/tests/test_backbar_report.py
    UPDATE_GOLDEN=1 python3 scripts/tests/test_backbar_report.py     rewrite the golden files

Three kinds of test:
- a golden text report and a golden JSON report for every valid example in
  spec/backbar-yaml/v1/examples/valid/ (each pair, or backbar.yaml alone),
  rendered with scripts/tests/fixtures/backbar-report/runtime.json;
- one test for each row of A11's table, which builds the case that raises
  the row and expects its line as the spec words it;
- tests that each protection a container goes without, and each unbacked
  folder, in every valid pair produces its line.
"""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import DEFAULT, patch

REPO = Path(__file__).resolve().parents[2]
VALID = REPO / "spec" / "backbar-yaml" / "v1" / "examples" / "valid"
GOLDEN = REPO / "scripts" / "tests" / "fixtures" / "backbar-report"
RUNTIME = GOLDEN / "runtime.json"
CLI = REPO / "scripts" / "server" / "backbar_report.py"
spec = importlib.util.spec_from_file_location("backbar_report", CLI)
br = importlib.util.module_from_spec(spec)
sys.modules["backbar_report"] = br
spec.loader.exec_module(br)
lib = br.lib


def pairs():
    """(name, backbar.yaml path, decisions path or None) for every valid example."""
    out = []
    for decl in sorted(VALID.glob("*.backbar.yaml")):
        name = decl.name[: -len(".backbar.yaml")]
        dec = VALID / f"{name}.backbar-decisions.yaml"
        out.append((name, decl, dec if dec.exists() else None))
    for dec in sorted((VALID / "two-copies").glob("*.backbar-decisions.yaml")):
        name = "two-copies-" + dec.name[: -len(".backbar-decisions.yaml")]
        out.append((name, VALID / "two-copies" / "requests.backbar.yaml", dec))
    return out


def example(name):
    d = lib.read_file(VALID / f"{name}.backbar.yaml")
    dec = VALID / f"{name}.backbar-decisions.yaml"
    return d, (lib.read_file(dec) if dec.exists() else None)


def lines(d, x, rt=None, row=None):
    rows = br.build_rows(d, x, rt or {})
    return [r.line for r in rows if row is None or r.row == row]


def edit(d, x, fn):
    d, x = copy.deepcopy(d), copy.deepcopy(x)
    fn(d, x)
    return d, x


def run(args):
    return subprocess.run([sys.executable, str(CLI), *map(str, args)], capture_output=True, text=True, timeout=60)


class Golden(unittest.TestCase):
    def test_parsed_but_refused_copy_has_no_report_or_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "apps" / "notices"
            folder.mkdir(parents=True)
            declaration = (VALID / "apex.backbar.yaml").read_text()
            (folder / lib.DECLARATION).write_text(declaration.replace("class: none", "class: personal"))
            (folder / lib.DECISIONS).write_bytes((VALID / "apex.backbar-decisions.yaml").read_bytes())

            copy = lib.check_copy(root, "notices", lib.Validator(lib.SPEC))
            self.assertEqual(copy.declaration["data"]["class"], "personal")
            self.assertIn("image", copy.decisions)
            self.assertFalse(copy.ok)
            self.assertEqual(br.release_copies(root, lib.SPEC),
                             [{"copy": "notices", "report": None, "image_digest": None}])

    def test_linked_apps_directory_has_no_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "other").mkdir()
            (root / "apps").symlink_to(root / "other", target_is_directory=True)
            self.assertIsNone(br.release_copies(root, lib.SPEC))

    def test_one_formatter_failure_leaves_the_next_copy_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("north", "south"):
                folder = root / "apps" / name
                folder.mkdir(parents=True)
                for filename in (lib.DECLARATION, lib.DECISIONS):
                    (folder / filename).write_bytes((VALID / f"root-opening.{filename}").read_bytes())
            err = io.StringIO()
            outcomes = [RuntimeError("formatter detail"), DEFAULT]
            with patch.object(br, "report", wraps=br.report, side_effect=outcomes), patch("sys.stderr", err):
                north, south = br.release_copies(root, lib.SPEC)
        self.assertEqual(north, {"copy": "north", "image_digest": None, "report": None})
        d, x = example("root-opening")
        self.assertEqual(south, {"copy": "south", "image_digest": x["image"].split("@")[1],
                                 "report": br.report(d, x, {}, "south")})
        self.assertEqual(err.getvalue(), "RuntimeError\n")

    def test_every_valid_example_has_a_golden_text_and_json_report(self):
        update = os.environ.get("UPDATE_GOLDEN")
        names = pairs()
        self.assertGreater(len(names), 30)
        for name, decl, dec in names:
            with self.subTest(example=name):
                files = [decl] + ([dec] if dec else [])
                for fmt, suffix in (("text", "txt"), ("json", "json")):
                    r = run([*files, "--runtime", RUNTIME, "--format", fmt, "--copy", name])
                    self.assertEqual(r.returncode, 0, r.stderr)
                    gold = GOLDEN / f"{name}.report.{suffix}"
                    if update:
                        gold.write_text(r.stdout, encoding="utf-8")
                    self.assertTrue(gold.exists(), f"{gold} is missing: run with UPDATE_GOLDEN=1")
                    self.assertEqual(r.stdout, gold.read_text(encoding="utf-8"))

    def test_no_stale_golden_file(self):
        have = {p.name.split(".report.")[0] for p in GOLDEN.glob("*.report.*")}
        self.assertEqual(have, {n for n, _, _ in pairs()})

    def test_json_is_stable_and_every_row_is_named(self):
        for name, decl, dec in pairs():
            r = run([decl, *([dec] if dec else []), "--runtime", RUNTIME, "--format", "json", "--copy", name])
            rep = json.loads(r.stdout)
            self.assertEqual(rep["report"], br.JSON_VERSION)
            for row in rep["rows"]:
                self.assertIn(row["row"], br.ROWS)
                base = {"row", "subject", "line", "mark", "partial", "known", "source"}
                self.assertLessEqual(base, set(row))
                self.assertLessEqual(set(row), base | {"request", "grant", "observed"})
                self.assertIn(row["mark"], br.MARKS)

    def reports(self, runtime=True):
        for name, decl, dec in pairs():
            args = [decl, *([dec] if dec else []), "--format", "json", "--copy", name]
            r = run(args + (["--runtime", RUNTIME] if runtime else []))
            self.assertEqual(r.returncode, 0, r.stderr)
            yield name, decl, dec, json.loads(r.stdout)

    def test_every_row_names_where_it_came_from(self):
        for name, _, _, rep in self.reports():
            for row in rep["server"] + rep["rows"]:
                with self.subTest(example=name, row=row["row"]):
                    self.assertTrue(row["source"])
                    self.assertLessEqual(set(row["source"]), {"backbar.yaml", "backbar-decisions.yaml", "runtime"})

    def test_observed_is_absent_without_a_runtime_file(self):
        for name, _, _, rep in self.reports(runtime=False):
            for row in rep["server"] + rep["rows"]:
                with self.subTest(example=name, row=row["row"]):
                    self.assertNotIn("observed", row)
        withfile = [row for _, _, _, rep in self.reports() for row in rep["rows"] if "observed" in row]
        self.assertTrue(withfile)

    def test_every_grant_of_every_pair_is_carried_by_a_row(self):
        carried = 0
        for name, _, dec, rep in self.reports():
            if not dec:
                continue
            seen = [g for row in rep["rows"] for g in (row.get("grant") or [])]
            for _, g in br.grant_entries(lib.read_file(dec)):
                with self.subTest(example=name, grant=g["kind"]):
                    carried += 1
                    self.assertIn(g, seen)
        self.assertGreater(carried, 50)

    def test_a_row_that_needs_a_grant_and_has_none_says_null(self):
        d, x = example("complete")
        nd, nx = edit(d, x, lambda d, x: x["grants"].pop("email"))
        row = [r for r in br.build_rows(nd, nx, {}) if r.row == "email"][0].as_json()
        self.assertIn("grant", row)
        self.assertIsNone(row["grant"])
        self.assertIn("backbar-decisions.yaml", row["source"])

    def test_every_request_is_drawn_from_backbar_yaml(self):
        def within(want, node):
            if isinstance(want, list):
                return isinstance(node, list) and all(any(within(w, n) for n in node) for w in want)
            if isinstance(want, dict):
                return isinstance(node, dict) and all(k in node and within(v, node[k]) for k, v in want.items())
            return want == node

        checked = 0
        for name, decl, _, rep in self.reports():
            d = lib.read_file(decl)
            for row in rep["rows"]:
                if "request" not in row:
                    continue
                req = dict(row["request"])
                scope = d
                if "service" in req:
                    wanted = req.pop("service")
                    scope = next(s for s in d["services"] if s["name"] == wanted)
                with self.subTest(example=name, row=row["row"]):
                    checked += 1
                    self.assertTrue(req)
                    self.assertTrue(within(req, scope), req)
        self.assertGreater(checked, 200)

    def test_each_grant_of_a_row_is_one_that_covers_that_row(self):
        kinds = {
            "health-information": {"data"}, "data-class": {"data"}, "not-backed-up": {"unbacked"},
            "trusts-every-container": {"third-party"}, "identity-source": {"third-party"},
            "within-the-site": {"third-party"}, "public-parts": {"public"}, "network-readers": {"network-readers"},
            "loopback": {"loopback"}, "emergency-cards": {"card-readers"}, "framing": {"framing", "public"}, "webhooks": {"webhook"},
            "outbound": {"outbound"}, "refused-outbound": {"outbound"}, "email": {"email"}, "login": {"third-party"},
            "directory": {"directory"}, "memory": {"memory"},
            "protections-without": {"relax"}, "who-may-reach": {"public", "webhook", "network-readers", "max-body",
                                                                "third-party"},
            "missing-feature": {"network-readers", "card-readers", "directory"},
            "browser": {"third-party", "browser-host", "inline-scripts", "inline-styles"},
        }
        checked = 0
        for name, _, _, rep in self.reports():
            for row in rep["rows"]:
                for g in row.get("grant") or []:
                    with self.subTest(example=name, row=row["row"], grant=g["kind"]):
                        checked += 1
                        self.assertIn(g["kind"], kinds.get(row["row"], set()))
                        paths = [r["path"] for r in row.get("request", {}).get("routes", [])]
                        if g["kind"] in ("public", "webhook", "max-body"):
                            self.assertIn(g["target"], paths)
                        if g["kind"] == "outbound":
                            hosts = [h["host"] for h in row["request"]["outbound"]] \
                                if isinstance(row["request"]["outbound"], list) else ["any"]
                            self.assertIn(g["target"], hosts)
                        if g["kind"] == "relax":
                            self.assertEqual(g["target"], row["request"].get("service", "web"))
                        if g["kind"] == "unbacked":
                            self.assertEqual(g["container"], row["request"].get("service", "web"))
                            self.assertEqual(g["target"], row["request"]["storage"][0]["path"])
        self.assertGreater(checked, 100)

    def test_a_protection_row_carries_only_the_relax_grant_that_covers_it(self):
        d, x = example("relax-granted-in-any-order")
        d, x = edit(d, x, lambda d, x: x["grants"].update(relax=[
            {"service": "db", "relax": ["root"], "why": "A"},
            {"service": "db", "relax": [], "capabilities": ["CHOWN"], "why": "B"}]))
        d["services"][0]["capabilities"] = ["CHOWN"]
        d["services"][0]["relax"] = ["root"]
        rows = [r.as_json() for r in br.build_rows(d, x, {}) if r.row == "protections-without"
                and r.request.get("service") == "db"]
        got = {tuple(r["request"].get("relax", r["request"].get("capabilities"))): [g["why"] for g in r["grant"]]
               for r in rows}
        self.assertEqual(got, {("root",): ["A"], ("CHOWN",): ["B"]})

    def test_matching_uses_service_identity_even_when_both_containers_display_as_web(self):
        d, x = example("relax-granted-in-any-order")
        service = d["services"][0]
        service["name"] = "web"
        x["services"]["web"] = x["services"].pop("db")
        x["grants"]["relax"][0].update(service="web", why="Service files")
        d["relax"] = ["root"]
        x["grants"]["relax"].append({"relax": ["root"], "why": "App files"})
        # Both containers can mount a distinct folder at the same path.
        d["storage"][0]["path"] = "/data/db"
        x["grants"]["unbacked"] = [
            {"service": target, "path": "/data/db", "why": reason}
            for target, reason in (("app", "App files"), ("web", "Service files"))]

        rows = br.build_rows(d, x, {})
        protections = len(service["relax"]) + len(service["capabilities"])
        for kind, count in (("not-backed-up", 1), ("protections-without", protections)):
            actual = [(r.request.get("service"), [g["why"] for g in r.grant]) for r in rows if r.row == kind]
            self.assertEqual(actual, [(None, ["App files"])] + [("web", ["Service files"])] * count)
        reasons = [r.line.split("Reason: ")[1] for r in rows if r.row == "not-backed-up"]
        self.assertEqual(reasons, ["App files", "Service files"])

        changed = edit(d, x, lambda d, x: x["grants"]["unbacked"][0].update(why="Rebuild app files."))
        self.assertEqual(br.pair_parts("catalogue", changed, (d, x)),
                         ["changes the grant no backup of /data/db of container web"])
        changed = edit(d, x, lambda d, x: x["grants"]["unbacked"][1].update(why="Rebuild service files."))
        self.assertEqual(br.pair_parts("catalogue", changed, (d, x)),
                         ["changes the grant no backup of /data/db of the service named web"])

        del service["storage"]
        x["grants"]["unbacked"].pop()
        rows = br.build_rows(d, x, {})
        self.assertEqual([r.request for r in rows if r.row == "nothing-kept"],
                         [{"service": "web", "image": service["image"]}])

    def test_exact_requests_of_representative_rows(self):
        d, x = example("complete")
        rows = {}
        for r in br.build_rows(d, x, {"verified": True}):
            rows.setdefault(r.row, []).append(r.as_json())
        self.assertEqual(rows["outbound"][0]["request"], {"outbound": d["outbound"]})
        self.assertEqual(rows["outbound"][0]["request"]["outbound"][0],
                         {"host": "api.bom.gov.au", "purpose": "the forecast on the ward board"})
        self.assertEqual(rows["data-class"][0]["request"], {"data": {"class": "personal"}})
        route = [r for r in rows["who-may-reach"] if r["request"]["routes"][0]["path"] == "/attachments/**"][0]
        self.assertEqual(route["request"], {"routes": [{"path": "/attachments/**", "methods": ["GET", "POST"],
                                                       "who": "user", "max_body": "20m"}]})
        self.assertEqual([g["kind"] for g in route["grant"]], ["max-body"])
        folder = [r for r in rows["storage-and-backup"] if r["request"]["storage"][0]["path"] == "/data"][0]
        self.assertEqual(folder["request"], {"storage": [{"path": "/data", "kind": "data", "backup": "sqlite"}]})

    def test_a_refused_file_gives_no_report(self):
        bad = REPO / "spec" / "backbar-yaml" / "v1" / "examples" / "invalid" / "missing-title.backbar.yaml"
        r = run([bad])
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")


class EveryRow(unittest.TestCase):
    """One test for each row of A11's table."""

    def test_row_1_a_change_waiting(self):
        rows = br.server_rows({"waiting_change": ["adds the app requests", "grants email"]})
        self.assertEqual([r.line for r in rows], ["A change is waiting for your approval: adds the app requests; "
                                                  "grants email. Nothing in it is live yet."])
        self.assertEqual(rows[0].mark, "E")

    def test_row_2_no_administrator_key(self):
        rows = br.server_rows({"administrator_key": False})
        self.assertEqual([r.line for r in rows], ["No administrator signing key is listed, so this server accepts "
                                                  "no new app, grant or setting."])
        self.assertEqual(br.server_rows({"administrator_key": True}), [])

    def test_row_3_health_information_not_verified(self):
        d, x = example("services")
        self.assertEqual(lines(d, x, row="health-information"),
                         ["Holds health information without record-level checks. Reason: audit records name "
                          "patients"])
        self.assertEqual(lines(d, x, {"verified": True}, row="health-information"), [])
        self.assertEqual(lines(d, x, {"verified": True}, row="data-class"), ["Holds health information."])

    def test_row_4_a_missing_feature(self):
        d, x = example("complete")
        got = lines(d, x, {"missing_features": ["network_readers", "directory"]}, "missing-feature")
        self.assertEqual(got[0], "Running without network readers, which it depends on. Readers on a granted "
                                 "network are shown the sign-in page at: /board.")
        self.assertTrue(got[1].startswith("Running without the directory, which it depends on."))
        d, x = example("card-role-pages")
        self.assertEqual(lines(d, x, {"missing_features": ["cards"]}, "missing-feature"),
                         ["Running without emergency cards, which it depends on. Card holders are shown the "
                          "sign-in page at: /today."])

    def test_row_5_nothing_kept(self):
        d, x = example("redis-no-volume")
        self.assertEqual(lines(d, x, row="nothing-kept"), ["Container cache keeps nothing between restarts."])

    def test_row_6_data_not_backed_up(self):
        d, x = example("mongo-unbacked")
        self.assertEqual(lines(d, x, row="not-backed-up"),
                         ["The platform does not back up /data/db of container db. Reason: the catalogue is "
                          "rebuilt from the supplier's feed"])

    def test_row_7_a_product_that_trusts_every_container(self):
        d, x = example("trusted-header-product")
        self.assertEqual(lines(d, x, row="trusts-every-container"), [])
        d, x = edit(d, x, lambda d, x: (d["run"]["environment"].pop("GF_AUTH_PROXY_WHITELIST"),
                                        d.update(services=[{"name": "db", "image": "mongo:8.0"}])))
        self.assertEqual(lines(d, x, row="trusts-every-container"),
                         ["Every container of this copy can sign in to the product as any person."])

    def test_row_7_a_product_whose_setting_names_the_proxy_but_restricts_nothing(self):
        # Round 20, T1: a Gitea-like product names the proxy's address in a setting that governs only
        # X-Forwarded-For. Only a setting the platform knows restricts the trusted headers counts.
        rt = {"proxy_address": "10.232.1.2", "rendered_from_backbar_yaml": True, "verified": True}

        def gitea_like(d, x):
            env = d["run"]["environment"]
            env.pop("GF_AUTH_PROXY_WHITELIST")
            env["GITEA__SECURITY__REVERSE_PROXY_TRUSTED_PROXIES"] = "${BACKBAR_PROXY_ADDRESS}"
            d.update(services=[{"name": "db", "image": "mongo:8.0"}])
        d, x = edit(*example("trusted-header-product"), gitea_like)
        self.assertEqual(lines(d, x, rt, "trusts-every-container"),
                         ["Every container of this copy can sign in to the product as any person."])
        self.assertEqual(self.identity(d, x, rt), [])
        # Grafana's own setting, with a service beside it, still restricts the source.
        d, x = edit(*example("trusted-header-product"),
                    lambda d, x: d.update(services=[{"name": "db", "image": "mongo:8.0"}]))
        self.assertEqual(lines(d, x, rt, "trusts-every-container"), [])
        self.assertEqual([r.line for r in self.identity(d, x, rt)],
                         ["The app accepts the sign-in only from the proxy at 10.232.1.2."])

    def test_row_7_a_widened_proxy_address_restricts_nothing(self):
        rt = {"proxy_address": "10.232.1.2", "rendered_from_backbar_yaml": True, "verified": True}
        for value in ("${BACKBAR_PROXY_ADDRESS}/0", "${BACKBAR_PROXY_ADDRESS},0.0.0.0/0"):
            with self.subTest(value=value):
                d, x = edit(*example("trusted-header-product"),
                            lambda d, x: (d["run"]["environment"].update(GF_AUTH_PROXY_WHITELIST=value),
                                          d.update(services=[{"name": "db", "image": "mongo:8.0"}])))
                self.assertEqual(lines(d, x, rt, "trusts-every-container"),
                                 ["Every container of this copy can sign in to the product as any person."])
                self.assertEqual(self.identity(d, x, rt), [])
        d, x = edit(*example("trusted-header-product"),
                    lambda d, x: d["run"]["environment"].update(GF_AUTH_PROXY_WHITELIST=" ${BACKBAR_PROXY_ADDRESS} "))
        self.assertEqual([r.line for r in self.identity(d, x, rt)],
                         ["The app accepts the sign-in only from the proxy at 10.232.1.2."])

    def test_row_8_data_class(self):
        d, x = example("complete")
        self.assertEqual(lines(d, x, row="data-class"), ["Holds personal information."])

    def test_row_9_who_may_reach_it(self):
        d, x = example("complete")
        got = lines(d, x, row="who-may-reach")
        self.assertIn("/approvals/** is for the admin role, with GET, POST.", got)
        self.assertIn("/board is for everyone with the app's user role, with GET, also to readers from: person, "
                      "network.", got)
        d, x = example("third-party")
        self.assertEqual(lines(d, x, row="who-may-reach"),
                         ["Everyone with the staff role may reach the whole site; the product decides access "
                          "within it."])
        d, x = example("third-party-public")
        self.assertEqual(lines(d, x, row="who-may-reach"), ["The whole site is public."])

    def identity(self, d, x, rt):
        return [r for r in br.build_rows(d, x, rt) if r.row == "identity-source"]

    def test_row_10_where_identity_comes_from(self):
        d, x = example("complete")
        rows = self.identity(d, x, {"proxy_address": "10.232.1.2", "rendered_from_backbar_yaml": True})
        self.assertEqual(rows[0].line, "The app accepts the sign-in only from the proxy at 10.232.1.2.")
        self.assertEqual(rows[0].mark, "A")
        rows = self.identity(d, x, {"proxy_address": "10.232.1.2", "rendered_from_backbar_yaml": True, "verified": True})
        self.assertEqual(rows[0].mark, "E")

    def test_row_10_a_hand_wired_copy_has_no_line_and_that_is_the_default(self):
        d, x = example("complete")
        for rt in ({"proxy_address": "10.232.1.2", "verified": True},
                   {"proxy_address": "10.232.1.2", "verified": True, "rendered_from_backbar_yaml": False}):
            self.assertEqual(self.identity(d, x, rt), [])
        self.assertEqual(self.identity(d, x, {}), [])

    def test_row_10_a_product_with_its_own_check_of_the_proxy_has_the_line_marked_a(self):
        d, x = example("trusted-header-product")
        rows = self.identity(d, x, {"proxy_address": "10.232.1.2", "rendered_from_backbar_yaml": True, "verified": True})
        self.assertEqual([(r.line, r.mark) for r in rows],
                         [("The app accepts the sign-in only from the proxy at 10.232.1.2.", "A")])

    def test_row_10_has_no_line_where_the_proxy_is_not_the_sign_in(self):
        rt = {"proxy_address": "10.232.1.2", "rendered_from_backbar_yaml": True, "verified": True}
        for name in ("kuma", "third-party-own", "third-party", "third-party-public"):
            d, x = example(name)
            with self.subTest(example=name):
                self.assertEqual(self.identity(d, x, rt), [])
                self.assertEqual(self.identity(d, x, {}), [])
        # A header-reading product with no proxy address keeps only the "every container" line.
        d, x = example("trusted-header-product")
        d, x = edit(d, x, lambda d, x: (d["run"]["environment"].pop("GF_AUTH_PROXY_WHITELIST"),
                                        d.update(services=[{"name": "db", "image": "mongo:8.0"}])))
        self.assertEqual(self.identity(d, x, rt), [])
        self.assertEqual(lines(d, x, rt, "trusts-every-container"),
                         ["Every container of this copy can sign in to the product as any person."])

    def test_row_10_a_wholly_public_copy_has_no_line(self):
        d, x = example("complete")
        d, x = edit(d, x, lambda d, x: d.update(routes=[{"path": "/**", "methods": ["GET"], "who": "public"}]))
        self.assertEqual(self.identity(d, x, {"proxy_address": "10.232.1.2", "rendered_from_backbar_yaml": True}), [])

    def test_rows_11_and_12_within_the_site_and_record_access(self):
        d, x = example("third-party")
        self.assertEqual(lines(d, x, row="within-the-site"), ["Decides its own access within the site."])
        d, x = example("complete")
        self.assertEqual(lines(d, x, row="within-the-site"), ["Who may read each record is not checked."])
        rows = [r for r in br.build_rows(d, x, {"verified": True}) if r.row == "within-the-site"]
        self.assertEqual((rows[0].line, rows[0].mark), ("Who may read each record is checked.", "E"))

    def test_row_13_public_parts(self):
        d, x = example("third-party")
        self.assertEqual(lines(d, x, row="public-parts"),
                         ["These parts are public: /status/**, because the status page (/status/**). Only the "
                          "exact spelling of each path is public."])

        d["routes"].append({"path": "/status/**", "methods": ["OPTIONS"], "who": "public"})
        x["grants"]["public"].append({
            "path": "/status/**", "methods": ["OPTIONS"], "why": "the status page's browser preflight",
        })
        self.assertEqual(lib.check_pair(d, x), [])
        rows = {r.row: r.as_json() for r in br.build_rows(d, x, {})}
        public = rows["public-parts"]
        self.assertEqual(public["line"],
                         "These parts are public: /status/**, because the status page (/status/**, GET); "
                         "the status page's browser preflight (/status/**, OPTIONS). Only the exact spelling "
                         "of each path is public.")
        for row in (public, rows["framing"]):
            self.assertEqual([(g["methods"], g["why"]) for g in row["grant"]], [
                (["GET"], "the status page"),
                (["OPTIONS"], "the status page's browser preflight"),
            ])

        revised = copy.deepcopy(x)
        revised["grants"]["public"].reverse()
        self.assertEqual(br.pair_parts("demo", (d, revised), (d, x)),
                         ["changes the grant public /status/**"])
        revised["grants"]["public"].reverse()
        revised["grants"]["public"][0]["why"] = "current service status"
        self.assertEqual(br.pair_parts("demo", (d, revised), (d, x)),
                         ["changes the grant public /status/**"])

    def test_row_14_openings_for_a_role(self):
        d, x = example("role-opening")
        self.assertIn("/admin/team is open to everyone with the app's user role inside /admin, which needs the "
                      "admin role. Only the exact spelling is open.", lines(d, x, row="openings"))

    def test_row_15_network_readers(self):
        d, x = example("network-readers")
        self.assertEqual(lines(d, x, row="network-readers"),
                         ["Admits readers from these networks, on every route that admits network readers: "
                          "ward-4, ward-5."])

    def test_row_16_emergency_cards(self):
        d, x = example("card-role-pages")
        self.assertEqual(lines(d, x, row="emergency-cards"),
                         ["An emergency card with the role oncall reaches every page that role reaches in this "
                          "app, its forms included. A scan lands on: /today."])

    def test_row_17_framing(self):
        d, x = example("complete")
        self.assertEqual(lines(d, x, row="framing"), ["May be framed by: frontdesk."])
        d, x = example("defaults") if (VALID / "defaults.backbar-decisions.yaml").exists() else example("minimal")
        self.assertEqual(lines(d, x, row="framing"),
                         ["Cannot be framed by another site in browsers that send fetch metadata."])
        # Round 22, T1: a product keeps its own frame headers, and the proxy adds X-Frame-Options: DENY to
        # every answer that carries none, public parts included, so the product's policy decides wherever the
        # proxy lets a frame load through (A2.5, A9).
        def framing(d, x):
            return [(r.line, r.mark) for r in br.build_rows(d, x, {}) if r.row == "framing"]
        d, x = example("third-party")
        self.assertEqual(framing(d, x), [("Its sign-in parts cannot be framed by another site in browsers that send "
                                          "fetch metadata; its public parts may be framed wherever the product's own "
                                          "policy allows.", "E/A")])
        d, x = example("third-party-public")
        self.assertEqual(framing(d, x), [("May be framed wherever the product's own policy allows.", "A")])

    def test_row_18_webhooks(self):
        d, x = example("webhooks")
        paths = [r["path"] for r in d["routes"] if r["who"] == "webhook"]
        self.assertTrue(paths)
        for decisions in (x, None):
            rows = [r for r in br.build_rows(d, decisions, {}) if r.row == "webhooks"]
            self.assertEqual([(r.line, r.mark) for r in rows],
                             [(f"Accepts deliveries at {p}; the sender is not checked by the platform.", "A")
                              for p in paths])

    def test_row_19_outbound(self):
        d, x = example("complete")
        self.assertEqual(lines(d, x, row="outbound"), ["Container web reaches only: api.bom.gov.au."])
        d, x = example("two-postgres")
        d, x = edit(d, x, lambda d, x: d.update(outbound=[{"host": "a.example.org"}]))
        # Round 21, L2: a service with its own image has no outbound access (A5).
        self.assertEqual(lines(d, x, row="outbound"), ["Container web reaches only: a.example.org."])
        d2, x2 = example("services")
        d2, x2 = edit(d2, x2, lambda d, x: d.update(outbound=[{"host": "a.example.org"}]))
        self.assertEqual(lines(d2, x2, row="outbound"),
                         ["Containers web and nightly reach only: a.example.org."])
        d, x = edit(d, x, lambda d, x: d.update(outbound="any"))
        self.assertEqual(lines(d, x, row="outbound"),
                         ["Unrestricted network access, not seen by the platform."])

    def test_row_20_refused_outbound(self):
        d, x = example("complete")
        rows = [r for r in br.build_rows(d, x, {"refused_outbound_week": 7}) if r.row == "refused-outbound"]
        self.assertEqual(rows[0].line, "7 attempts to other names were refused this week at the egress proxy. A "
                                       "name the app could not look up is not counted.")
        self.assertTrue(rows[0].partial)

    def test_row_21_browser(self):
        d, x = example("complete")
        got = lines(d, x, row="browser")
        self.assertEqual(got[0], "Pages may load from: cdn.jsdelivr.net (script). A page can still send data "
                                 "elsewhere by navigating or through WebRTC.")
        self.assertIn("Inline script is allowed on every page of the app.", got)
        d, x = example("third-party")
        self.assertEqual(lines(d, x, row="browser"), ["Sets its own browser policy; not checked."])

    def test_product_browser_policy_cites_the_grant_and_preserves_separate_requests(self):
        d, x = example("trusted-header-product")

        def browser():
            self.assertEqual(lib.check_pair(d, x), [])
            row, = [r for r in br.build_rows(d, x, {}) if r.row == "browser"]
            self.assertEqual(row.mark, "A")
            return row.as_json()

        granted = browser()
        self.assertEqual(granted["source"], ["backbar-decisions.yaml"])
        self.assertNotIn("request", granted)
        self.assertEqual([g["kind"] for g in granted["grant"]], ["third-party"])

        host = {"host": "cdn.example.org", "use": ["script"]}
        d["browser"] = {"hosts": [host], "inline_scripts": True, "inline_styles": True}
        x["grants"]["browser"] = {"hosts": [dict(host, why="charts")],
                                  "inline_scripts": {"why": "loader"}, "inline_styles": {"why": "charts"}}
        requested = browser()
        self.assertEqual(requested["line"], granted["line"])
        self.assertEqual(requested["source"], ["backbar.yaml", "backbar-decisions.yaml"])
        self.assertEqual(requested["request"], {"browser": d["browser"]})
        self.assertEqual([g["kind"] for g in requested["grant"]],
                         ["third-party", "browser-host", "inline-scripts", "inline-styles"])

    def test_row_22_email(self):
        d, x = example("complete")
        self.assertEqual(lines(d, x, row="email"), ["Sends email: Tell a requester that the request was answered"])

    def test_row_22a_directory(self):
        # Round 23, T1: a granted directory that the running server offers has a line of its own.
        d, x = example("complete")
        rows = [r for r in br.build_rows(d, x, {}) if r.row == "directory"]
        self.assertEqual([(r.line, r.mark) for r in rows],
                         [("Reads the members of these groups even when nobody is signed in: volunteers.", "E")])
        self.assertEqual([g["target"] for g in rows[0].as_json()["grant"]], ["volunteers"])
        self.assertEqual(rows[0].line, br.DIRECTORY_LINE.format(groups="volunteers"))
        # The groups are the granted ones, joined as other lists are.
        d, x = edit(d, x, lambda d, x: (d["directory"].append({"group": "nurses"}),
                                        x["grants"]["directory"].append({"group": "nurses", "why": "w"})))
        self.assertEqual(lines(d, x, row="directory"),
                         ["Reads the members of these groups even when nobody is signed in: volunteers, nurses."])
        # A directory the running server lacks has only the missing-feature line.
        d, x = example("complete")
        self.assertEqual(lines(d, x, {"missing_features": ["directory"]}, "directory"), [])
        self.assertEqual(len(lines(d, x, {"missing_features": ["directory"]}, "missing-feature")), 1)
        # A copy with no directory grant has no line.
        d, x = example("minimal")
        self.assertEqual(lines(d, x, row="directory"), [])

    def test_row_23_retention(self):
        d, x = example("complete")
        self.assertEqual(lines(d, x, row="retention"), ["Says it keeps records for 730 days."])

    def test_row_24_storage_and_backup(self):
        d, x = example("complete")
        got = lines(d, x, row="storage-and-backup")
        self.assertIn("The SQLite databases in /data are copied each night, each at its own moment; a night with "
                      "none to copy is reported as a failure.", got)
        self.assertIn("The files in /uploads are copied each night, with any SQLite database in them copied "
                      "safely. Each database is copied at its own moment, so databases the app writes together "
                      "may not agree with each other in a copy.", got)
        d, x = example("two-postgres")
        self.assertIn("The database in /var/lib/postgresql/data of container db is dumped each night.",
                      lines(d, x, row="storage-and-backup"))

    def test_row_25_files_of_a_container_with_its_own_image(self):
        d, x = example("service-files")
        got = lines(d, x, row="own-image-files")
        self.assertTrue(got and all(l.endswith("The platform cannot tell whether another kind of database is "
                                               "kept there.") for l in got))
        self.assertIn("The files in /data of container store are copied each night while it runs, with any "
                      "SQLite database in them copied safely, each at its own moment. The platform cannot tell "
                      "whether another kind of database is kept there.", got)

    def test_row_25_a_service_that_runs_the_apps_image_gets_the_ordinary_line(self):
        d, x = example("service-files")
        d, x = edit(d, x, lambda d, x: d["services"][0].update(image="app"))
        self.assertEqual(lines(d, x, row="own-image-files"), [])
        self.assertIn("The files in /data are copied each night, with any SQLite database in them copied "
                      "safely. Each database is copied at its own moment, so databases the app writes together "
                      "may not agree with each other in a copy.", lines(d, x, row="storage-and-backup"))

    def test_row_26_health(self):
        d, x = example("health-path-only")
        self.assertEqual(lines(d, x, row="health"),
                         ["Docker runs any health check built into the app image. "
                          "The Go deploy engine waits until the app answers /healthz with a status below 500."])
        d, x = example("mongo-unbacked")
        d, x = edit(d, x, lambda d, x: d["services"][0].pop("health"))
        self.assertEqual(lines(d, x, row="health"), ["Docker runs any health check built into the image for container db."])

    def test_row_26a_memory_is_printed_in_mb_whatever_the_declared_unit(self):
        # Round 24, I1: each ceiling is converted to MiB and printed as MB.
        for size, phrase in (("256m", "256 MB"), ("16384k", "16 MB"), ("1g", "1024 MB"), ("2048m", "2048 MB"),
                             ("2g", "2048 MB"), ("16896k", "16.5 MB"), ("16385k", "16.01 MB"), ("16m", "16 MB")):
            with self.subTest(size=size):
                self.assertEqual(br.memory_phrase(size), phrase)
        d, x = example("services")
        d, x = edit(d, x, lambda d, x: d["services"][0].update(memory="1g"))
        x["grants"]["resources"]["services"]["db"] = "1g"
        rows = [r for r in br.build_rows(d, x, {}) if r.row == "memory"]
        self.assertEqual(rows[0].line, "Memory each container may use: web 256 MB, db 1024 MB, nightly 256 MB.")

    def test_row_26a_memory(self):
        # Round 23, L4: every container's ceiling, those at the default included.
        d, x = example("services")
        rows = [r for r in br.build_rows(d, x, {}) if r.row == "memory"]
        self.assertEqual([(r.line, r.mark) for r in rows],
                         [("Memory each container may use: web 256 MB, db 512 MB, nightly 256 MB.", "E")])
        self.assertEqual(rows[0].line, br.MEMORY_LINE.format(ceilings="web 256 MB, db 512 MB, nightly 256 MB"))
        self.assertEqual([(g["kind"], g["target"]) for g in rows[0].as_json()["grant"]], [("memory", "db")])
        d, x = example("minimal")
        rows = [r.as_json() for r in br.build_rows(d, x, {}) if r.row == "memory"]
        self.assertEqual([r["line"] for r in rows], ["Memory each container may use: web 256 MB."])
        self.assertNotIn("grant", rows[0])
        self.assertNotIn("request", rows[0])
        d, x = edit(d, x, lambda d, x: d.update(resources={"memory": "1g"}))
        self.assertEqual(lines(d, x, row="memory"), ["Memory each container may use: web 1024 MB."])

    def test_row_27_each_protection_a_container_goes_without(self):
        d, x = example("complete")
        d, x = edit(d, x, lambda d, x: d.update(relax=["root", "writable_root"], capabilities=list(br.CAPABILITY_LINES)))
        got = lines(d, x, row="protections-without")
        self.assertIn("Container web runs as root inside its own container. Only Docker's isolation separates it "
                      "from the server.", got)
        self.assertIn("Container web can write anywhere in its own file system, which the platform does not back "
                      "up.", got)
        self.assertEqual(set(br.CAPABILITY_LINES), set(lib.CAPABILITIES))
        for cap in br.CAPABILITY_LINES:
            self.assertIn(f"Container web {br.CAPABILITY_LINES[cap]}, and nothing outside its container.", got)
        self.assertEqual(len(got), 2 + len(br.CAPABILITY_LINES))
        self.assertEqual(lines(*example("complete"), row="protections-without"), [])

    def test_row_28_sign_in_service_limits(self):
        d, x = example("services")
        self.assertEqual(lines(d, x, {"elevated_access_limit": "8 hours"}, "sign-in-limits"),
                         ["The sign-in service ends an administrator's elevated access 8 hours after the last "
                          "second factor."])

    def test_row_29_login(self):
        d, x = example("third-party")
        self.assertEqual(lines(d, x, row="login"), ["Has its own sign-in."])

    def test_row_30_approval(self):
        d, x = example("complete")
        got = lines(d, x, {"approval": {"date": "2026-12-15", "image_updates_since": True}}, "approval")
        self.assertEqual(got, ["Its grants were approved with the administrator's key on 15 December 2026. "
                               "Updates to its image since then were accepted automatically."])
        got = lines(d, x, {"approval": {"date": "2026-12-15"}}, "approval")
        self.assertEqual(got, ["Its grants were approved with the administrator's key on 15 December 2026."])

    def test_row_31_cookies(self):
        d, x = example("minimal")
        rows = [r for r in br.build_rows(d, None, {}) if r.row == "cookies"]
        self.assertEqual(rows[0].line, "The app's cookies are kept to its own host. A cookie its own pages' "
                                       "script sets is not. Its cookies are low priority, so Chromium removes them "
                                       "before a sign-in cookie when one site holds too many. Firefox ignores the "
                                       "priority.")
        self.assertTrue(rows[0].partial)

    def test_the_declaration_written_by_the_administrator(self):
        d, x = example("complete")
        self.assertEqual(lines(d, x, {"declaration_written_by_administrator": True}, "declaration-writer"),
                         ["Its declaration was written by the server's administrator, not by the app's author."])


class NotKnownYet(unittest.TestCase):
    def test_each_row_that_needs_the_running_server_says_so_in_one_fixed_sentence(self):
        d, x = example("services")
        rows = [r for r in br.build_rows(d, x, {"rendered_from_backbar_yaml": True}) if not r.known]
        self.assertEqual({r.row for r in rows}, {"identity-source", "approval", "sign-in-limits"})
        d, x = example("complete")
        rows = [r for r in br.build_rows(d, x, {"rendered_from_backbar_yaml": True}) if not r.known]
        self.assertEqual({r.row for r in rows}, {"identity-source", "approval", "refused-outbound"})
        for r in rows:
            self.assertTrue(r.line.endswith(br.NOT_KNOWN))


class ProtectionsInEveryPair(unittest.TestCase):
    """Each refused or relaxed protection in a valid pair produces its line."""

    def test_every_relaxation_capability_and_unbacked_folder_of_every_pair_has_its_line(self):
        seen = 0
        for name, decl, dec in pairs():
            d = lib.read_file(decl)
            x = lib.read_file(dec) if dec else None
            got = lines(d, x)
            with self.subTest(example=name):
                for cname, c in br.containers(d):
                    c = c or d
                    if "root" in c.get("relax", []):
                        seen += 1
                        self.assertIn(f"Container {cname} runs as root inside its own container. Only Docker's "
                                      "isolation separates it from the server.", got)
                    if "writable_root" in c.get("relax", []):
                        seen += 1
                        self.assertIn(f"Container {cname} can write anywhere in its own file system, which the "
                                      "platform does not back up.", got)
                    for cap in c.get("capabilities", []):
                        seen += 1
                        self.assertIn(f"Container {cname} {br.CAPABILITY_LINES[cap]}, and nothing outside its "
                                      "container.", got)
                for u in (x or {}).get("grants", {}).get("unbacked", []):
                    seen += 1
                    svc = "web" if u["service"] == "app" else u["service"]
                    self.assertIn(f"The platform does not back up {u['path']} of container {svc}. "
                                  f"Reason: {u['why']}", got)
        self.assertGreater(seen, 0)

    def test_every_grant_of_every_pair_is_named_by_the_summary(self):
        for name, decl, dec in pairs():
            if not dec:
                continue
            with self.subTest(example=name):
                r = run(["--summary", decl, dec, "--copy", name])
                self.assertEqual(r.returncode, 0, r.stderr)
                keys = sorted(br.grant_items(lib.read_file(dec)))
                want = f"adds the app {name}" + (f"; grants {', '.join(keys)}" if keys else "")
                self.assertEqual(r.stdout, br.waiting_line([want.split("; grants ")[0]] + (
                    [f"grants {', '.join(keys)}"] if keys else [])) + "\n")


class SummaryKinds(unittest.TestCase):
    """A7.1 lists what is widening. Each kind has a pair that differs only in it, and its exact phrase."""

    def parts(self, name, fn):
        d, x = example(name)
        nd, nx = edit(d, x, fn)
        return br.pair_parts(name, (nd, nx), (d, x))

    def test_a_local_port_names_the_copy_in_the_report(self):
        args = [VALID / f"local-publishers.backbar{part}.yaml" for part in ("", "-decisions")]
        self.assertIn("Copy local-publishers:", run(args).stdout)
        wrong = run([*args, "--copy", "other"])
        self.assertEqual(wrong.returncode, 1)
        self.assertIn("grants.loopback", wrong.stderr)

    def test_the_local_port_and_its_reason_are_widening_changes(self):
        name = "local-publishers"
        d, x = example(name)
        local = next(r for r in br.build_rows(d, x, {}) if r.row == "loopback").as_json()
        self.assertEqual(local["source"], ["backbar-decisions.yaml"])
        self.assertNotIn("request", local)
        self.assertEqual(local["grant"], [{"kind": "loopback", "target": name, "port": 18090,
                                          "why": "the server sends alerts"}])
        self.assertIn("127.0.0.1:18090", local["line"])
        self.assertIn("the server sends alerts", local["line"])
        self.assertIn("without passing through", local["line"])
        pair = edit(d, x, lambda d, x: x.pop("grants"))
        self.assertEqual(br.pair_parts(name, (d, x), pair), ["grants local port"])
        self.assertEqual(br.pair_parts(name, pair, (d, x)), ["removes the grant local port"])
        for key, value in (("copy", "other"), ("port", 18091), ("why", "a new reason")):
            changed = self.parts(name, lambda d, x: x["grants"]["loopback"].update({key: value}))
            self.assertEqual(changed, ["changes the grant local port"])

    def test_a_digest_alone_is_routine_and_names_nothing(self):
        def fn(d, x):
            x["image"] = x["image"][:-4] + "0000"
        self.assertEqual(self.parts("complete", fn), [])

    def test_nothing_that_widens_prints_nothing(self):
        d, x = example("complete")
        self.assertEqual(br.summary("requests", (d, x), (d, x)), "")
        with tempfile.TemporaryDirectory() as t:
            old = Path(t) / "backbar-decisions.yaml"
            old.write_text(VALID.joinpath("complete.backbar-decisions.yaml").read_text())
            new = Path(t) / "new" / "backbar-decisions.yaml"
            new.parent.mkdir()
            text = old.read_text()
            digest = text.split("sha256:")[1][:64]
            new.write_text(text.replace(digest, "0" * 64))
            decl = VALID / "complete.backbar.yaml"
            r = run(["--summary", decl, new, "--previous", decl, old])
            self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_a_new_copy(self):
        d, x = example("network-readers")
        self.assertEqual(br.pair_parts("wardboard", (d, x), None),
                         ["adds the app wardboard", "grants data class, network readers"])

    def test_a_removed_copy(self):
        d, x = example("network-readers")
        self.assertEqual(br.pair_parts("wardboard", None, (d, x)), ["removes the app wardboard"])

    def test_a_new_tag_or_repository(self):
        def fn(d, x):
            x["image"] = x["image"].replace(":main@", ":next@")
        self.assertEqual(self.parts("complete", fn), ["a new tag or repository for an image"])

    def test_a_new_service_tag(self):
        def fn(d, x):
            x["services"]["db"] = x["services"]["db"].replace("mongo:8.0@", "mongo:8.1@")
        self.assertEqual(self.parts("mongo-unbacked", fn), ["a new tag or repository for an image"])

    def test_subdomain(self):
        self.assertEqual(self.parts("complete", lambda d, x: x.update(subdomain="requests-south")), ["subdomain"])

    def test_deploy(self):
        self.assertEqual(self.parts("complete", lambda d, x: x.update(deploy={"strategy": "blue-green"})),
                         ["deploy"])

    def test_a_route_change(self):
        def fn(d, x):
            d["routes"][1]["methods"] = ["GET"]
        self.assertEqual(self.parts("complete", fn), ["a change to the routes in backbar.yaml"])

    def test_another_change_to_backbar_yaml(self):
        self.assertEqual(self.parts("complete", lambda d, x: d.update(title="Equipment")),
                         ["a change to backbar.yaml"])

    def test_a_grant_added(self):
        def fn(d, x):
            x["grants"]["directory"].append({"group": "porters", "why": "the list"})
        self.assertEqual(self.parts("complete", fn), ["grants the directory group porters"])

    def test_a_grant_changed_by_its_reason_alone(self):
        def fn(d, x):
            x["grants"]["email"]["why"] = "another reason"
        self.assertEqual(self.parts("complete", fn), ["changes the grant email"])

    def test_a_grant_removed(self):
        def fn(d, x):
            del x["grants"]["directory"]
        self.assertEqual(self.parts("complete", fn), ["removes the grant the directory group volunteers"])

    def test_a_lower_memory_ceiling_is_a_change_to_the_declaration(self):
        d, x = example("container-settings")
        for container in ("web", "worker"):
            with self.subTest(container=container):
                new = copy.deepcopy(d)
                target = new["resources"] if container == "web" else new["services"][0]
                target["memory"] = "128m"
                self.assertEqual(br.pair_parts("catalogue", (new, x), (d, x)), ["a change to backbar.yaml"])
                self.assertEqual(br.pair_parts("catalogue", (d, x), (new, x)), ["a raised memory ceiling"])

    def test_the_app_and_a_service_named_web_can_change_memory_independently(self):
        def pair(app, service):
            d, x = example("container-settings")
            d["resources"]["memory"] = app
            d["services"][0].update(name="web", memory=service)
            grant = {"memory": app, "why": "The two exports run at the same time."}
            if service != "256m":
                grant["services"] = {"web": service}
            x.setdefault("grants", {})["resources"] = grant
            return d, x

        old = pair("512m", "512m")
        self.assertEqual(br.pair_parts("catalogue", pair("1g", "512m"), old), ["a raised memory ceiling"])
        self.assertEqual(br.pair_parts("catalogue", pair("512m", "1g"), old), ["a raised memory ceiling"])
        mixed = ["a raised memory ceiling", "changes the grant memory", "a change to backbar.yaml"]
        a, b = pair("1g", "512m"), pair("512m", "1g")
        self.assertEqual(br.pair_parts("catalogue", a, b), mixed)
        self.assertEqual(br.pair_parts("catalogue", b, a), mixed)
        self.assertEqual(br.pair_parts("catalogue", pair("1g", "256m"), old), mixed)

    def test_a_raised_memory_ceiling(self):
        def fn(d, x):
            d["resources"]["memory"] = "1g"
            x["grants"]["resources"]["memory"] = "1g"
        self.assertEqual(self.parts("complete", fn), ["a raised memory ceiling"])

    def test_migrating_a_webhook_still_changes_its_grant(self):
        d, x = example("webhook-app-stems")
        old = copy.deepcopy(x)
        old["grants"]["webhooks"][0]["check"] = {"header": "X-Hook-Token"}
        self.assertEqual(br.pair_parts("relay", (d, x), (d, old)), ["changes the grant deliveries at /hooks"])

    def test_a_reason_changed_on_the_first_of_two_webhook_grants_at_one_path(self):
        d, x = example("webhooks")
        path = "/hooks/receipts"
        next(r for r in d["routes"] if r["path"] == path)["methods"] = ["GET", "POST"]
        x["grants"]["webhooks"].insert(0, {"path": path, "methods": ["GET"], "check": "app", "why": "status"})
        old = copy.deepcopy(x)
        x["grants"]["webhooks"][0]["why"] = "delivery status"
        self.assertEqual(br.pair_parts("pager", (d, x), (d, old)), ["changes the grant deliveries at /hooks/receipts"])

    def test_app_and_service_named_web_have_separate_capabilities_and_grants(self):
        d, x = example("container-settings")
        d.update(relax=["root"], capabilities=["CHOWN"])
        d["services"][0].update(name="web", relax=["root"])
        x["services"]["web"] = x["services"].pop("cache")
        x["deploy"]["tiers"] = {"web": "data"}
        x["grants"] = {"relax": [
            {"relax": ["root"], "capabilities": ["CHOWN"], "why": "Set the owner of the app files."},
            {"service": "web", "relax": ["root"], "why": "Start the service."},
        ]}

        nd, nx = copy.deepcopy((d, x))
        nd["services"][0]["capabilities"] = ["CHOWN"]
        nx["grants"]["relax"][1]["capabilities"] = ["CHOWN"]
        self.assertEqual(br.pair_parts("catalogue", (nd, nx), (d, x)),
                         ["added capabilities: CHOWN of the service named web"])
        changed = edit(d, x, lambda d, x: x["grants"]["relax"][0].update(why="Set the owner of the exports."))
        self.assertEqual(br.pair_parts("catalogue", changed, (d, x)),
                         ["changes the grant web going without root"])

    def test_added_capabilities(self):
        d, x = example("relax-granted-in-any-order")
        nd, nx = copy.deepcopy(d), copy.deepcopy(x)
        entry = next(e for e in nx["grants"]["relax"] if e.get("capabilities"))
        entry["capabilities"] = entry["capabilities"] + ["KILL"]
        nd["services"][0]["capabilities"] = nd["services"][0].get("capabilities", []) + ["KILL"]
        got = br.pair_parts("c", (nd, nx), (d, x))
        self.assertEqual(got, ["added capabilities: KILL of " + entry.get("service", "web")])

    def test_the_other_kinds_of_a_server_repository(self):
        with tempfile.TemporaryDirectory() as t:
            old, new = Path(t) / "old", Path(t) / "new"
            for root in (old, new):
                (root / "apps" / "requests").mkdir(parents=True)
                (root / "secrets" / "apps").mkdir(parents=True)
                for f in ("backbar.yaml", "backbar-decisions.yaml"):
                    (root / "apps" / "requests" / f).write_text(
                        (VALID / f"complete.{f}").read_text())
                (root / "backbar-server.yaml").write_text("a: 1\n")
                (root / "secrets" / "apps" / "x.sops").write_text("one")
                (root / "README.md").write_text("one")
            self.assertEqual(br.tree_parts(old, new), [])
            (new / "backbar-server.yaml").write_text("a: 2\n")
            self.assertEqual(br.tree_parts(old, new), ["a change to backbar-server.yaml"])
            (new / "backbar-server.yaml").write_text("a: 1\n")
            (new / "secrets" / "apps" / "x.sops").write_text("two")
            self.assertEqual(br.tree_parts(old, new), ["a change to secrets"])
            (new / "secrets" / "apps" / "x.sops").write_text("one")
            (new / "README.md").write_text("two")
            self.assertEqual(br.tree_parts(old, new), ["a change to README.md"])
            (new / "README.md").write_text("one")
            # Each other file is named by its path (round 20, L4); a path the line cannot carry plainly is not.
            (new / ".generated" / "caddy").mkdir(parents=True)
            (new / ".generated" / "caddy" / "apps.caddy").write_text("x")
            (new / "odd; name.txt").write_text("x")
            self.assertEqual(br.tree_parts(old, new), ["a change to .generated/caddy/apps.caddy",
                                                       "a change to another file"])
            import shutil
            shutil.rmtree(new / ".generated")
            (new / "odd; name.txt").unlink()
            # At most three paths, each of at most 120 characters, are named; the rest are "another file", once.
            for n in ("a.txt", "b.txt", "c.txt", "d.txt", "e" * 121):
                (new / n).write_text("x")
            self.assertEqual(br.tree_parts(old, new), ["a change to a.txt", "a change to b.txt", "a change to c.txt",
                                                       "a change to another file"])
            for n in ("a.txt", "b.txt", "c.txt", "d.txt"):
                (new / n).unlink()
            self.assertEqual(br.tree_parts(old, new), ["a change to another file"])
            (new / ("e" * 121)).unlink()
            shutil.copytree(new / "apps" / "requests", new / "apps" / "second")
            self.assertEqual(br.tree_parts(old, new)[0], "adds the app second")
            shutil.rmtree(new / "apps" / "second")
            shutil.rmtree(new / "apps" / "requests")
            self.assertEqual(br.tree_parts(old, new), ["removes the app requests"])
            r = run(["--summary", "--old-root", old, "--new-root", new])
            self.assertEqual(r.stdout, "A change is waiting for your approval: removes the app requests. "
                                       "Nothing in it is live yet.\n")

    def test_the_command_line_names_a_later_pair_in_full(self):
        new_decl, new_dec = VALID / "complete.backbar.yaml", VALID / "complete.backbar-decisions.yaml"
        with tempfile.TemporaryDirectory() as t:
            old_decl, old_dec = Path(t) / "backbar.yaml", Path(t) / "backbar-decisions.yaml"
            old_decl.write_text("".join(l for l in new_decl.read_text().splitlines(True) if not l.startswith("email:")))
            old_dec.write_text("".join(l for l in new_dec.read_text().splitlines(True)
                                       if not l.startswith("  email:")))
            r = run(["--summary", new_decl, new_dec, "--previous", old_decl, old_dec])
            self.assertEqual(r.stdout, "A change is waiting for your approval: grants email; a change to "
                                       "backbar.yaml. Nothing in it is live yet.\n", r.stderr)
            r = run(["--summary", old_decl, old_dec, "--previous", new_decl, new_dec])
            self.assertEqual(r.stdout, "A change is waiting for your approval: removes the grant email; a "
                                       "change to backbar.yaml. Nothing in it is live yet.\n", r.stderr)


if __name__ == "__main__":
    unittest.main()
