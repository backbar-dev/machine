#!/usr/bin/env python3
"""Tests for scripts/webflow-key-watch.py, with fixture keys and no network.

    python3 scripts/tests/test_webflow_key_watch.py

Needs gpg (the check reads fingerprints with it). The fixture keys in
scripts/tests/fixtures/webflow/ are throwaway public keys, not GitHub's.
"""
import datetime as dt
import importlib.util
import pathlib
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
FIX = ROOT / "scripts/tests/fixtures/webflow"
spec = importlib.util.spec_from_file_location("wkw", ROOT / "scripts/webflow-key-watch.py")
wkw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wkw)

CURRENT = "F3FAB903D04182E6E2DFEFB60B0409DE2C9D1573"   # no expiry
SOON = "81611FFA2CD878C069FDA72D9E90F9B53F110C54"      # expires 2027-01-15
FAR = "DD76A857E8365EB82C5FB799356F3300A4AE2B9B"       # expires 2030-01-01
TODAY = dt.date(2026, 12, 8)

DEFAULTS = """\
deploy_trust_github_merges: true
# comment
deploy_github_webflow_fingerprints:
  - "%s"
  # a comment between entries
  - '%s'   # trailing comment
scaffold_drift_check: true
"""


def keys(name):
    return wkw.read_keys((FIX / name).read_bytes())


@unittest.skipUnless(shutil.which("gpg"), "gpg is needed")
class WebflowKeyWatch(unittest.TestCase):
    def test_fingerprints_are_read_from_armoured_keys(self):
        self.assertEqual([k["fpr"] for k in keys("current.asc")], [CURRENT])
        self.assertEqual([k["fpr"] for k in keys("multi.asc")], [CURRENT, SOON])
        self.assertIsNone(keys("current.asc")[0]["expires"])
        self.assertIsNotNone(keys("far.asc")[0]["expires"])

    def test_agreement_is_silent(self):
        self.assertEqual(wkw.evaluate(keys("current.asc"), [CURRENT], TODAY), [])
        self.assertEqual(wkw.evaluate(keys("far.asc"), [FAR], TODAY), [])

    def test_a_new_published_key_is_an_alert(self):
        alerts = wkw.evaluate(keys("multi.asc"), [CURRENT], TODAY)
        self.assertEqual(len(alerts), 1)
        self.assertIn(SOON, alerts[0])
        self.assertIn("does not list", alerts[0])

    def test_a_replaced_key_alerts_both_ways(self):
        alerts = wkw.evaluate(keys("far.asc"), [CURRENT], TODAY)
        self.assertEqual(len(alerts), 2)
        self.assertTrue(any(FAR in a and "does not list" in a for a in alerts))
        self.assertTrue(any(CURRENT in a and "no longer" in a for a in alerts))

    def test_expiry_within_60_days_alerts(self):
        alerts = wkw.evaluate(keys("soon.asc"), [SOON], TODAY)
        self.assertEqual(len(alerts), 1)
        self.assertIn("expires on 2027-01-15, in 38 days", alerts[0])

    def test_expiry_beyond_60_days_is_silent(self):
        self.assertEqual(wkw.evaluate(keys("soon.asc"), [SOON], dt.date(2026, 11, 1)), [])
        self.assertEqual(len(wkw.evaluate(keys("soon.asc"), [SOON], dt.date(2026, 11, 20))), 1)

    def test_an_expired_listed_key_alerts_and_an_expired_unlisted_key_does_not(self):
        late = dt.date(2027, 2, 1)
        alerts = wkw.evaluate(keys("multi.asc"), [CURRENT, SOON], late)
        self.assertTrue(any(SOON in a and "expired" in a for a in alerts))
        # The 2017 key is expired and deliberately unlisted: no alert for it.
        self.assertEqual(wkw.evaluate(keys("multi.asc"), [CURRENT], late), [])

    def test_a_revoked_listed_key_alerts(self):
        colons = "pub:r:255:22:AAAA:1:::::scSC:::::ed25519:::0:\nfpr:::::::::%s:\n" % CURRENT
        alerts = wkw.evaluate(wkw.parse_colons(colons), [CURRENT], TODAY)
        self.assertTrue(any("revoked" in a for a in alerts))
        self.assertTrue(any("no current key" in a for a in alerts))

    def test_subkey_fingerprints_are_not_primary_keys(self):
        colons = ("pub:-:255:22:AAAA:1::::::scSC:::::ed25519:::0:\nfpr:::::::::%s:\n"
                  "sub:-:255:18:BBBB:1:::::e::::::cv25519::\nfpr:::::::::%s:\n" % (CURRENT, SOON))
        self.assertEqual([k["fpr"] for k in wkw.parse_colons(colons)], [CURRENT])

    def test_listed_fingerprints_ignore_comments_and_other_keys(self):
        text = DEFAULTS % (CURRENT.lower(), SOON)
        self.assertEqual(wkw.listed_fingerprints(text), [CURRENT, SOON])

    def test_the_repository_default_is_readable(self):
        listed = wkw.listed_fingerprints(wkw.DEFAULTS.read_text())
        self.assertTrue(listed and all(len(f) == 40 for f in listed))

    def run_main(self, key_file, defaults_text, today="2026-12-08"):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "defaults.yml").write_text(defaults_text)
            out = d / "alerts.txt"
            rc = wkw.main(["--defaults", str(d / "defaults.yml"), "--key-file", str(key_file),
                           "--alerts-file", str(out), "--today", today])
            return rc, out.read_text() if out.exists() else ""

    def test_exit_status_and_alerts_file(self):
        rc, text = self.run_main(FIX / "current.asc", DEFAULTS % (CURRENT, CURRENT))
        self.assertEqual((rc, text), (0, ""))
        rc, text = self.run_main(FIX / "far.asc", DEFAULTS % (CURRENT, CURRENT))
        self.assertEqual(rc, 1)
        self.assertEqual(len(text.splitlines()), 2)

    def test_an_unreadable_key_file_is_a_warning_not_an_alert(self):
        with tempfile.TemporaryDirectory() as d:
            bad = pathlib.Path(d, "bad.gpg")
            bad.write_bytes(b"<html>not a key</html>")
            rc, _ = self.run_main(bad, DEFAULTS % (CURRENT, CURRENT))
            self.assertEqual(rc, 3)


if __name__ == "__main__":
    unittest.main()
