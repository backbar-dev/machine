#!/usr/bin/env python3
"""Tests for scripts/server/check-ownership.py (run: python3 scripts/tests/test_check_ownership.py).

Needs PyYAML. No network, and no secrets file is decrypted."""

import contextlib
import copy
import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "server", "check-ownership.py")
TEMPLATES = Path(HERE, "..", "..", "docs", "templates")
spec = importlib.util.spec_from_file_location("co", SCRIPT)
co = importlib.util.module_from_spec(spec)
spec.loader.exec_module(co)

TODAY = dt.date(2026, 12, 7)
VAULT = {
    "version": 1,
    "organisation": "Example Club",
    "vault": {"provider": "1Password", "name": "Backbar – Example", "shared_with": ["Chair", "IT volunteer"]},
    "reviewed": "2026-12-01",
    "items": {fid: {"vault": f"Backbar – {fid}"} for fid in co.FIXED_IDS},
}
VAULT["items"]["gateway-admin"]["totp"] = True
ACCOUNTS = {
    "accounts": [{
        "provider": "Anthropic", "purpose": "Summaries", "settings": ["ANTHROPIC_API_KEY"],
        "owner": "organisation", "paid_by": "organisation", "vault": "Backbar – Anthropic",
    }],
    "generated": ["SECRET_KEY"],
}
SOPS = "ANTHROPIC_API_KEY=ENC[AES256_GCM,data:xx]\nSECRET_KEY=ENC[AES256_GCM,data:yy]\nTZ=ENC[x]\nsops_version=3.9.0\n"


class Repo(unittest.TestCase):
    """A throwaway server repo with vault.yaml, one app and its secrets."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.write_vault(VAULT)
        self.write_app("notes", ACCOUNTS, SOPS)

    def tearDown(self):
        self.tmp.cleanup()

    def write_vault(self, data):
        (self.repo / "vault.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))

    def write_app(self, app, accounts, sops):
        if accounts is not None:
            (self.repo / "apps" / app).mkdir(parents=True, exist_ok=True)
            (self.repo / "apps" / app / "accounts.yaml").write_text(yaml.safe_dump(accounts))
        if sops is not None:
            (self.repo / "secrets/apps" / app).mkdir(parents=True, exist_ok=True)
            (self.repo / "secrets/apps" / app / ".env.sops").write_text(sops)

    def run_check(self, days=30):
        return co.build(self.repo, TODAY, days)

    def codes(self):
        rep, _ = self.run_check()
        return sorted(f["code"] for f in rep.findings)

    def vault_with(self, fid=None, **changes):
        data = copy.deepcopy(VAULT)
        if fid:
            data["items"][fid].update(changes)
        else:
            data.update(changes)
        self.write_vault(data)

    def account_with(self, **changes):
        data = copy.deepcopy(ACCOUNTS)
        data["accounts"][0].update(changes)
        self.write_app("notes", data, None)


class Clean(Repo):
    def test_clean_estate(self):
        rep, register = self.run_check()
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.findings, [])
        self.assertEqual([f["id"] for f in register["fixed"]], co.FIXED_IDS)
        self.assertEqual(register["apps"]["notes"]["generated"], ["SECRET_KEY"])

    def test_templates_have_no_errors(self):
        shutil.copy(TEMPLATES / "vault.yaml", self.repo / "vault.yaml")
        shutil.copy(TEMPLATES / "accounts.yaml", self.repo / "apps/notes/accounts.yaml")
        rep, _ = self.run_check()
        self.assertEqual(rep.errors, [])


class VaultFile(Repo):
    def test_missing_vault_file(self):
        (self.repo / "vault.yaml").unlink()
        self.assertIn("no-vault-file", self.codes())

    def test_missing_fixed_item(self):
        data = copy.deepcopy(VAULT)
        del data["items"]["registrar"]
        self.write_vault(data)
        self.assertEqual(self.codes(), ["missing-vault-item"])

    def test_unknown_vault_reference(self):
        self.vault_with("dns", vault="unknown")
        self.assertEqual(self.codes(), ["missing-vault-item"])

    def test_not_used_needs_a_reason(self):
        self.vault_with("cloud-admin", vault="none")
        rep, _ = self.run_check()
        self.assertTrue(any("needs a reason" in e for e in rep.errors), rep.errors)
        self.vault_with("cloud-admin", vault="none", reason="No cloud services; backups go to the provider's storage")
        self.assertEqual(self.codes(), [])

    def test_an_app_account_is_not_a_fixed_item(self):
        data = copy.deepcopy(VAULT)
        data["items"]["anthropic"] = {"vault": "x"}
        self.write_vault(data)
        rep, _ = self.run_check()
        self.assertTrue(any("not one of the fixed items" in e for e in rep.errors), rep.errors)

    def test_vault_shared_with_one_person(self):
        data = copy.deepcopy(VAULT)
        data["vault"]["shared_with"] = ["IT volunteer"]
        self.write_vault(data)
        self.assertEqual(self.codes(), ["single-holder"])

    def test_gateway_totp(self):
        self.vault_with("gateway-admin", totp=False)
        self.assertEqual(self.codes(), ["no-totp"])

    def test_op_reference(self):
        self.vault_with("ntfy", op="op://Backbar – Example/ntfy alerts/password")
        self.assertEqual(self.codes(), [])
        self.vault_with("ntfy", op="1password: ntfy")
        rep, _ = self.run_check()
        self.assertTrue(any("op must be a reference" in e for e in rep.errors), rep.errors)

    def test_renewals(self):
        self.vault_with("registrar", renews="2026-12-01")
        self.assertIn("expired", self.codes())
        self.vault_with("registrar", renews="2026-12-20")
        self.assertIn("renewal-due", self.codes())
        self.vault_with("registrar", renews="2026-12-20", auto_renew=True)
        self.assertEqual(self.codes(), [])
        self.vault_with("registrar", renews="2026-12-10", auto_renew=True)
        self.assertIn("renewal-due", self.codes())
        self.vault_with("registrar", renews="next March")
        rep, _ = self.run_check()
        self.assertTrue(any("renews must be a date" in e for e in rep.errors), rep.errors)

    def test_review(self):
        data = copy.deepcopy(VAULT)
        del data["reviewed"]
        self.write_vault(data)
        self.assertEqual(self.codes(), ["not-reviewed"])
        self.vault_with(reviewed="2025-01-01")
        self.assertEqual(self.codes(), ["review-stale"])

    def test_unknown_fields(self):
        self.vault_with("dns", password="x")
        rep, _ = self.run_check()
        self.assertTrue(any("unknown field 'password'" in e for e in rep.errors), rep.errors)


class SecretValues(Repo):
    def test_credential_shapes_are_refused(self):
        for text in (
            "AKIA" + "ABCDEFGHIJKLMNOP",
            "ghp_" + "a" * 36,
            "github_pat_" + "A1b2" * 10,
            "AGE-SECRET-KEY-1" + "Q" * 58,
            "-----BEGIN OPENSSH PRIVATE KEY-----",
            "sk-ant-" + "api03-abcdefghijk",
            "tk_" + "a1" * 15,
            "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP",
            "the token is " + "Zx9" * 12,
        ):
            self.vault_with("dns", notes=text)
            rep, _ = self.run_check()
            self.assertTrue(any("looks like" in e for e in rep.errors), (text, rep.errors))
            self.assertFalse(any(text in e for e in rep.errors), "the value must not be printed")

    def test_a_value_in_an_app_file_is_refused(self):
        self.account_with(notes="ghp_" + "b" * 36)
        rep, _ = self.run_check()
        self.assertTrue(any("apps/notes/accounts.yaml" in e and "GitHub token" in e for e in rep.errors), rep.errors)

    def test_names_and_public_keys_are_allowed(self):
        for text in (
            "age15qe9v04zjz2pujznsdxcjwl2ged7py76pqn598kpcwzzhaw2wqdqgql0sa",
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKexampleexampleexampleexampleexample01",
            "AWS account 123456789012; secrets/apps/notes/.env.sops:NOTES_APP_FEED_TOKEN",
        ):
            self.vault_with("dns", notes=text)
            rep, _ = self.run_check()
            self.assertEqual(rep.errors, [], text)


class Apps(Repo):
    def test_undeclared_secret(self):
        self.write_app("notes", None, SOPS + "WEBHOOK_TOKEN=ENC[zz]\n")
        rep, _ = self.run_check()
        found = [f["message"] for f in rep.findings if f["code"] == "undeclared-secret"]
        self.assertEqual(len(found), 1, found)
        self.assertIn("WEBHOOK_TOKEN", found[0])

    def test_an_app_without_accounts_yaml(self):
        self.write_app("legacy", None, "DB_PASSWORD=ENC[x]\nPUBLIC_URL=ENC[y]\n")
        rep, register = self.run_check()
        self.assertEqual([f["code"] for f in rep.findings], ["undeclared-secret"])
        self.assertEqual(register["apps"]["legacy"], {"accounts": [], "generated": []})

    def test_a_trailing_star_covers_a_prefix(self):
        data = copy.deepcopy(ACCOUNTS)
        data["generated"] = ["SECRET_KEY", "FEED_TOKEN_*"]
        self.write_app("notes", data, SOPS + "FEED_TOKEN_A=ENC[1]\nFEED_TOKEN_B=ENC[2]\n")
        self.assertEqual(self.codes(), [])

    def test_no_vault_item(self):
        acct = copy.deepcopy(ACCOUNTS)
        del acct["accounts"][0]["vault"]
        self.write_app("notes", acct, None)
        self.assertEqual(self.codes(), ["no-vault-item"])

    def test_owned_or_paid_by_a_person(self):
        self.account_with(owner="person")
        self.assertEqual(self.codes(), ["held-by-person"])
        self.account_with(paid_by="person")
        self.assertEqual(self.codes(), ["held-by-person"])
        self.account_with(paid_by="unknown")
        self.assertEqual(self.codes(), ["unknown"])
        self.account_with(paid_by="free")
        self.assertEqual(self.codes(), [])

    def test_declared_setting_missing_from_secrets(self):
        self.account_with(settings=["ANTHROPIC_API_KEY", "ANTHROPIC_ORG"])
        self.assertEqual(self.codes(), ["missing-setting"])

    def test_required_fields_and_enums(self):
        acct = copy.deepcopy(ACCOUNTS)
        del acct["accounts"][0]["purpose"]
        self.write_app("notes", acct, None)
        rep, _ = self.run_check()
        self.assertTrue(any("'purpose' is missing" in e for e in rep.errors), rep.errors)
        self.account_with(owner="club")
        rep, _ = self.run_check()
        self.assertTrue(any("owner must be" in e for e in rep.errors), rep.errors)

    def test_setting_names(self):
        self.account_with(settings=["anthropic key"])
        rep, _ = self.run_check()
        self.assertTrue(any("settings must list setting names" in e for e in rep.errors), rep.errors)


class WiderRegister(Repo):
    """Every *.sops file under secrets/, the workflows' secrets and the domains."""

    HOST = "AWS_SECRET_ACCESS_KEY=ENC[a]\nNTFY_TOKEN=ENC[b]\nTZ=ENC[c]\nsops_version=3.9.0\n"

    def put(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def vault_adding(self, **extra):
        data = copy.deepcopy(VAULT)
        data.update(extra)
        self.write_vault(data)

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = co.main([str(self.repo), "--today", "2026-12-07", *argv])
        return status, out.getvalue()

    def messages(self, code):
        rep, _ = self.run_check()
        return [f["message"] for f in rep.findings if f["code"] == code]

    def test_other_sops_files_are_scanned(self):
        self.put("secrets/host/vars.env.sops", self.HOST)
        found = self.messages("undeclared-secret")
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("secrets/host/vars.env.sops sets AWS_SECRET_ACCESS_KEY" in m for m in found))
        self.assertFalse(any("TZ" in m for m in found))

    def test_declared_secrets_are_covered(self):
        self.put("secrets/host/vars.env.sops", self.HOST)
        self.vault_adding(secrets=[{"purpose": "Backups and alerts", "vault": "Backbar – AWS",
                                    "settings": ["AWS_SECRET_ACCESS_KEY", "NTFY_*"]}])
        self.assertEqual(self.codes(), [])

    def test_yaml_and_json_key_names_are_read_without_decrypting(self):
        self.put("secrets/extra/creds.yaml.sops",
                 "smtp:\n  password: ENC[AES256_GCM,data:aa]\n  host: ENC[x]\nsops:\n  mac: ENC[m]\n  version: 3.9.0\n")
        self.put("secrets/extra/creds.json.sops",
                 json.dumps({"api_token": "ENC[a]", "sops": {"mac": "ENC[m]", "version": "3.9.0"}}))
        found = " ".join(self.messages("undeclared-secret"))
        self.assertIn("creds.yaml.sops sets password", found)
        self.assertIn("creds.json.sops sets api_token", found)
        self.assertNotIn("mac", found)

    def test_a_whole_file_secret_is_named_by_path(self):
        self.put("secrets/apps/auth/config/oidc.pem.sops",
                 json.dumps({"data": "ENC[AES256_GCM,data:zz]", "sops": {"mac": "ENC[m]"}}))
        found = self.messages("undeclared-secret")
        self.assertEqual(len(found), 1)
        self.assertIn("secrets/apps/auth/config/oidc.pem.sops is a whole-file secret", found[0])
        self.vault_adding(secrets=[{"purpose": "OIDC signing key", "vault": "Backbar – Gateway",
                                    "files": ["secrets/apps/auth/config/*"]}])
        self.assertEqual(self.codes(), [])

    def test_an_app_env_file_is_still_judged_by_its_accounts_file(self):
        self.write_app("notes", None, SOPS + "WEBHOOK_TOKEN=ENC[zz]\n")
        self.vault_adding(secrets=[{"purpose": "Anything", "vault": "x", "settings": ["WEBHOOK_TOKEN"]}])
        self.assertIn("undeclared-secret", self.codes())

    def test_workflow_secrets(self):
        self.put(".github/workflows/ci.yml",
                 "jobs:\n  a:\n    steps:\n      - env:\n          T: ${{ secrets.RENOVATE_DISPATCH_TOKEN }}\n"
                 "          G: ${{ secrets.GITHUB_TOKEN }}\n          # ${{ secrets.COMMENTED }}\n"
                 "          H: ${{ secrets.GHCR_READ_TOKEN }}\n")
        found = self.messages("undeclared-workflow-secret")
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("RENOVATE_DISPATCH_TOKEN" in m for m in found))
        self.assertFalse(any("GITHUB_TOKEN" in m or "COMMENTED" in m for m in found))
        self.vault_adding(workflow_secrets=["RENOVATE_DISPATCH_TOKEN",
                                            {"name": "GHCR_READ_TOKEN", "vault": "Backbar – GHCR token"}])
        self.assertEqual(self.codes(), [])

    def test_workflow_secrets_without_a_vault_file(self):
        (self.repo / "vault.yaml").unlink()
        self.put(".github/workflows/ci.yml", "x: ${{ secrets.FOO }}\n")
        self.assertIn("undeclared-workflow-secret", self.codes())

    def test_the_switch_turns_the_secret_findings_into_errors(self):
        self.put("secrets/host/vars.env.sops", self.HOST)
        self.put(".github/workflows/ci.yml", "x: ${{ secrets.FOO }}\n")
        status, out = self.call()
        self.assertEqual(status, 0)
        status, out = self.call("--enforce-secret-register")
        self.assertEqual(status, 1)
        self.assertIn("check-ownership: error: secrets/host/vars.env.sops sets AWS_SECRET_ACCESS_KEY", out)
        self.assertIn("error: .github/workflows/ci.yml uses the secret FOO", out)
        self.assertIn("(--enforce-secret-register)", out)

    def test_the_switch_leaves_other_findings_alone(self):
        self.write_app("notes", None, SOPS)  # no accounts.yaml: ANTHROPIC_API_KEY undeclared
        self.account_with(owner="person")
        status, out = self.call("--enforce-secret-register")
        self.assertEqual(status, 0)
        self.assertIn("held-by-person", out)

    def test_domains(self):
        self.vault_adding(domains=["Example.com", {"name": "example.org.au", "renews": "2027-09-01"}])
        self.assertEqual(self.codes(), [])
        _, register = self.run_check()
        self.assertEqual(register["domains"], ["example.com", "example.org.au"])

    def test_an_au_domain_needs_a_renews_date(self):
        self.vault_adding(domains=["example.org.au"])
        self.assertEqual(self.codes(), ["domain-needs-renews"])

    def test_a_domain_renewal_is_judged_like_any_other(self):
        self.vault_adding(domains=[{"name": "example.org.au", "renews": "2026-12-20"}])
        self.assertEqual(self.codes(), ["renewal-due"])
        self.vault_adding(domains=[{"name": "example.org.au", "renews": "2026-12-01"}])
        self.assertEqual(self.codes(), ["expired"])

    def test_malformed_entries_are_errors(self):
        for field, value in (("domains", ["not a domain"]), ("domains", [{"name": "a.example", "colour": 1}]),
                             ("domains", "example.com"), ("secrets", [{"purpose": "x"}]),
                             ("secrets", [{"purpose": "x", "settings": ["has space"]}]),
                             ("workflow_secrets", ["lower-case"]), ("workflow_secrets", [{"vault": "x"}])):
            self.vault_adding(**{field: value})
            rep, _ = self.run_check()
            self.assertTrue(rep.errors, (field, value))


class CommandLine(Repo):
    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = co.main([str(self.repo), "--today", "2026-12-07", *argv])
        return status, out.getvalue()

    def test_findings_exit_zero_unless_strict(self):
        self.account_with(owner="person")
        self.assertEqual(self.call()[0], 0)
        self.assertEqual(self.call("--strict")[0], 1)

    def test_errors_exit_one(self):
        self.account_with(owner="club")
        self.assertEqual(self.call()[0], 1)

    def test_json_carries_the_register(self):
        status, out = self.call("--json")
        report = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(report["summary"]["accounts"], 1)
        self.assertEqual(report["register"]["apps"]["notes"]["accounts"][0]["vault"], "Backbar – Anthropic")

    def test_register_text(self):
        status, out = self.call("--register")
        self.assertEqual(status, 0)
        self.assertIn("recovery-age-key", out)
        self.assertIn("notes: Anthropic (Summaries)", out)

    def test_not_a_directory(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(co.main(["/nonexistent/repo"]), 2)


if __name__ == "__main__":
    unittest.main()
