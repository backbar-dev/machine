#!/usr/bin/env python3
"""Tests for scripts/domain-expiry-watch.py, with recorded RDAP replies and no network.

    python3 scripts/tests/test_domain_expiry_watch.py

The fixtures in scripts/tests/fixtures/rdap/ were recorded from rdap.org on
2026-12-08 (names changed, trimmed to the events). The .org.au reply has no
expiration event, which is what auDA publishes.
"""
import datetime as dt
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
FIX = ROOT / "scripts/tests/fixtures/rdap"
spec = importlib.util.spec_from_file_location("dew", ROOT / "scripts/domain-expiry-watch.py")
dew = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dew)

TODAY = dt.date(2026, 12, 8)


def fixture(name):
    return (FIX / f"{name}.json").read_bytes()


def getter(table):
    """A fake HTTP get: NAME -> (status, body) or an exception to raise."""
    def get(url):
        v = table[url.rsplit("/", 1)[1]]
        if isinstance(v, Exception):
            raise v
        return v
    return get


def doms(*items):
    return dew.load_domains({"domains": list(items)})


class DomainExpiryWatch(unittest.TestCase):
    def test_recorded_replies(self):
        get = getter({"example.com": (200, fixture("example.com")), "example.org": (200, fixture("example.org")),
                      "example.org.au": (200, fixture("example.org.au"))})
        self.assertEqual(dew.lookup("example.com", get), ("ok", dt.date(2027, 8, 13)))
        self.assertEqual(dew.lookup("example.org", get), ("ok", dt.date(2027, 7, 22)))
        self.assertEqual(dew.lookup("example.org.au", get), ("unpublished", None))

    def test_far_expiry_is_silent(self):
        get = getter({"example.com": (200, fixture("example.com"))})
        self.assertEqual(dew.evaluate(doms("example.com"), {}, TODAY, get), ([], [], {}))

    def test_expiry_within_60_days_alerts(self):
        get = getter({"example.com": (200, fixture("example.com"))})
        alerts, _, _ = dew.evaluate(doms("example.com"), {}, dt.date(2027, 6, 20), get)
        self.assertEqual(len(alerts), 1)
        self.assertIn("expires on 2027-08-13, in 54 days", alerts[0])
        self.assertEqual(dew.evaluate(doms("example.com"), {}, dt.date(2027, 6, 10), get)[0], [])

    def test_a_passed_expiry_alerts(self):
        get = getter({"example.com": (200, fixture("example.com"))})
        alerts, _, _ = dew.evaluate(doms("example.com"), {}, dt.date(2027, 9, 1), get)
        self.assertIn("expired on 2027-08-13", alerts[0])

    def test_au_without_a_renews_date_asks_for_one(self):
        get = getter({"example.org.au": (200, fixture("example.org.au"))})
        alerts, _, _ = dew.evaluate(doms("example.org.au"), {}, TODAY, get)
        self.assertEqual(len(alerts), 1)
        self.assertIn("expiry not published", alerts[0])
        self.assertIn("renews:", alerts[0])

    def test_au_uses_the_renews_date(self):
        get = getter({"example.org.au": (200, fixture("example.org.au"))})
        far = doms({"name": "example.org.au", "renews": "2027-09-01"})
        self.assertEqual(dew.evaluate(far, {}, TODAY, get)[0], [])
        near = doms({"name": "example.org.au", "renews": "2027-01-20"})
        alerts, _, _ = dew.evaluate(near, {}, TODAY, get)
        self.assertIn("expires on 2027-01-20, in 43 days", alerts[0])
        self.assertIn("renews: date", alerts[0])
        past = doms({"name": "example.org.au", "renews": "2026-11-30"})
        self.assertIn("expired on 2026-11-30", dew.evaluate(past, {}, TODAY, get)[0][0])

    def test_the_registry_date_wins_over_a_stale_renews_date(self):
        get = getter({"example.com": (200, fixture("example.com"))})
        stale = doms({"name": "example.com", "renews": "2026-12-15"})
        self.assertEqual(dew.evaluate(stale, {}, TODAY, get)[0], [])

    def test_no_rdap_server_is_unpublished(self):
        get = getter({"example.zz": (404, b"{}")})
        self.assertEqual(dew.lookup("example.zz", get), ("unpublished", None))

    def test_unreachable_is_a_warning_until_it_repeats_for_7_days(self):
        down = {"example.com": OSError("timed out")}
        alerts, warnings, state = dew.evaluate(doms("example.com"), {}, TODAY, getter(down))
        self.assertEqual((alerts, len(warnings), state), ([], 1, {"example.com": "2026-12-08"}))
        alerts, warnings, state = dew.evaluate(doms("example.com"), state, dt.date(2026, 12, 14), getter(down))
        self.assertEqual((alerts, len(warnings)), ([], 1))
        self.assertEqual(state, {"example.com": "2026-12-08"})
        alerts, warnings, state = dew.evaluate(doms("example.com"), state, dt.date(2026, 12, 15), getter(down))
        self.assertEqual((len(alerts), warnings), (1, []))
        self.assertIn("unreachable since 2026-12-08", alerts[0])

    def test_a_success_clears_the_state(self):
        get = getter({"example.com": (200, fixture("example.com"))})
        _, _, state = dew.evaluate(doms("example.com"), {"example.com": "2026-12-01"}, TODAY, get)
        self.assertEqual(state, {})

    def test_server_errors_and_junk_count_as_unreachable(self):
        for reply in ((503, b""), (429, b""), (200, b"<html>")):
            self.assertEqual(dew.lookup("example.com", getter({"example.com": reply}))[0], "unreachable")

    def test_domain_list_validation(self):
        self.assertEqual(doms("Example.COM")[0]["name"], "example.com")
        for bad in ("not a domain", "localhost", 5, {"renews": "2027-01-01"}, {"name": "a.example", "renews": "soon"}):
            with self.assertRaises(ValueError):
                doms(bad)
        self.assertEqual(dew.load_domains({}), [])

    def test_main_end_to_end_with_state_file(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "v.yaml").write_text(yaml.safe_dump({"domains": [{"name": "example.org.au"}]}))
            get = getter({"example.org.au": (200, fixture("example.org.au"))})
            rc = dew.main(["--file", str(d / "v.yaml"), "--state", str(d / "s.json"),
                           "--alerts-file", str(d / "a.txt"), "--today", "2026-12-08"], get)
            self.assertEqual(rc, 1)
            self.assertIn("expiry not published", (d / "a.txt").read_text())
            self.assertEqual(json.loads((d / "s.json").read_text()), {})

    def test_main_rejects_an_unreadable_file(self):
        self.assertEqual(dew.main(["--file", "/nonexistent/vault.yaml"]), 2)


if __name__ == "__main__":
    unittest.main()
