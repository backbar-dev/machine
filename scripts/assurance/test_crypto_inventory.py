#!/usr/bin/env python3
"""Tests for scripts/assurance/crypto_inventory.py: the committed page matches
the inventory, and an entry that breaks a rule is refused with a message that
names it.

Run: python3 scripts/assurance/test_crypto_inventory.py
"""
import importlib.util
import os
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("crypto_inventory", os.path.join(HERE, "crypto_inventory.py"))
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class CryptoInventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.inv = os.path.join(self.tmp, "crypto-inventory.yaml")
        self.page = os.path.join(self.tmp, "23.md")
        shutil.copy(ci.INVENTORY, self.inv)
        shutil.copy(ci.PAGE, self.page)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def edit(self, old, new, path=None):
        path = path or self.inv
        with open(path, encoding="utf-8") as f:
            s = f.read()
        self.assertIn(old, s)
        with open(path, "w", encoding="utf-8") as f:
            f.write(s.replace(old, new, 1))

    def refused(self, needle):
        with self.assertRaises(ci.InventoryError) as cm:
            ci.render(self.inv, self.page)
        self.assertIn(needle, str(cm.exception))

    def test_committed_page_is_current(self):
        current, page = ci.render()
        self.assertEqual(current, page)

    def test_counts_for_the_matrix(self):
        f = ci.fields(self.inv)
        total = int(f["crypto_total"])
        parts = sum(int(f[k]) for k in ("crypto_vulnerable", "crypto_hybrid", "crypto_symmetric", "crypto_na"))
        self.assertEqual(total, parts)
        self.assertGreater(int(f["crypto_vulnerable"]), 0)

    def test_unknown_status_refused(self):
        self.edit("pq_status: hybrid", "pq_status: quantum-ish")
        self.refused("pq_status 'quantum-ish' is not one of")

    def test_vulnerable_needs_replacement_and_blocker(self):
        self.edit("    replacement: ML-DSA certificates, or Merkle Tree Certificates, from a publicly trusted CA.\n", "")
        self.refused("tls-web-cert: a vulnerable entry, below ASD's target, must name its replacement")

    def test_verification_required(self):
        self.edit("    verified: Leaf key read from a production server's certificate with openssl x509, 2026-12-07.\n", "")
        self.refused("tls-web-cert: says neither how it was verified nor what was not")

    def test_missing_path_refused(self):
        self.edit("      - docker/caddy.base.yml", "      - docker/no-such-file.yml")
        self.refused("docker/no-such-file.yml does not exist")

    def test_unknown_repository_refused(self):
        self.edit("vps-app-kit:egress/egress.go", "somebody-else:egress.go")
        self.refused("'somebody-else' is not a known repository")

    def test_duplicate_id_refused(self):
        self.edit("id: tls-web-cert", "id: tls-web-kex")
        self.refused("tls-web-kex: listed twice")

    def test_overclaim_refused_in_inventory(self):
        self.edit("purpose: Encrypts every secret value committed under secrets/.",
                  "purpose: Makes the secrets quantum-safe.")
        self.refused("claims too much")

    def test_overclaim_refused_on_page(self):
        self.edit("## Summary", "## Summary\n\nThe platform is fully post-quantum.", self.page)
        self.refused("claims too much")

    def test_markers_required(self):
        self.edit("<!-- crypto:rest:end -->", "", self.page)
        self.refused("exactly one <!-- crypto:rest:begin -->")

    def test_stale_page_detected(self):
        self.edit("name: Encrypted swap", "name: Encrypted swap space")
        current, page = ci.render(self.inv, self.page)
        self.assertNotEqual(current, page)
        self.assertIn("#### Encrypted swap space", page)


if __name__ == "__main__":
    unittest.main()
