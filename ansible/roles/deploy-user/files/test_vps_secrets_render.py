#!/usr/bin/env python3
"""Tests for vps-secrets-render. Run: python3 ansible/roles/deploy-user/files/test_vps_secrets_render.py

By default a stand-in for sops is used, which "decrypts" stdin by dropping its
first line and its sops_ metadata lines (and fails, quoting the input on
stderr as real sops does for a malformed file, if the input contains FAIL). If real `sops` and
`age-keygen` are on PATH, a round-trip test with real encryption runs as well;
CI installs the pinned release for that.
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import io
import importlib.util
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "vps-secrets-render")
ME = pwd.getpwuid(os.getuid()).pw_name

loader = importlib.machinery.SourceFileLoader("vps_secrets_render", SCRIPT)
spec = importlib.util.spec_from_loader("vps_secrets_render", loader)
render = importlib.util.module_from_spec(spec)
loader.exec_module(render)

STUB = textwrap.dedent("""\
    #!/usr/bin/env python3
    import base64, json, sys
    assert sys.argv[-1] == "/dev/stdin", sys.argv
    data = sys.stdin.buffer.read()
    if b"FAIL" in data:
        sys.stderr.write("invalid dotenv input line: " + data.decode() + "\\n")
        sys.exit(1)
    if "binary" in sys.argv:
        # The stand-in for a binary-type file keeps the plaintext base64 in
        # the data field, where real sops keeps the ciphertext.
        enc = json.loads(data)["data"]
        sys.stdout.buffer.write(base64.b64decode(enc.split("data:", 1)[1].split(",", 1)[0]))
        sys.exit(0)
    body = data.split(b"\\n", 1)[1]
    sys.stdout.buffer.write(b"".join(l for l in body.splitlines(True) if not l.startswith(b"sops_")))
    """)
META = "sops_mac=ENC[AES256_GCM,data:x,iv:y,tag:z,type:str]\nsops_version=3.13.3\n"
FILE_META = {
    "mac": "ENC[AES256_GCM,data:x,iv:y,tag:z,type:str]",
    "version": "3.13.3",
    "lastmodified": "2026-11-04T00:00:00Z",
    "age": [{"recipient": "age1test", "enc": "-----BEGIN AGE ENCRYPTED FILE-----\nx\n-----END AGE ENCRYPTED FILE-----\n"}],
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "apps", "planka"))
        os.makedirs(os.path.join(self.repo, "backup", "services"))
        self.key = os.path.join(self.tmp, "key.txt")
        with open(self.key, "w") as f:
            f.write("AGE-SECRET-KEY-1TEST\n")
        self.sops = os.path.join(self.tmp, "sops")
        with open(self.sops, "w") as f:
            f.write(STUB)
        os.chmod(self.sops, 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def secret(self, rel, body):
        path = os.path.join(self.repo, "secrets", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("ENCRYPTED\n" + body + META)
        return path

    def whole(self, rel, content: bytes, meta=None, fail=False):
        """A stand-in binary-type sops document for a whole file."""
        import base64, json
        path = os.path.join(self.repo, "secrets", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        iv = "FAIL" if fail else "y"
        doc = {"data": f"ENC[AES256_GCM,data:{base64.b64encode(content).decode()},iv:{iv},tag:z,type:str]",
               "sops": FILE_META if meta is None else meta}
        with open(path, "w") as f:
            json.dump(doc, f)
        return path

    def run_render(self, *extra):
        argv = ["--repo", self.repo, "--sops", self.sops, "--key", self.key, "--owner", ME,
                "--state-dir", os.path.join(self.tmp, "state"), *extra]
        return render.main(argv)

    def read(self, rel):
        with open(os.path.join(self.repo, rel)) as f:
            return f.read()

    def exists(self, rel):
        return os.path.lexists(os.path.join(self.repo, rel))


class RenderTests(Base):
    def test_no_secrets_dir_is_a_no_op(self):
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(self.exists(".env"))

    def test_renders_the_mirrored_paths_with_mode_600(self):
        self.secret(".env.sops", "DOMAIN=example.org\n")
        self.secret("apps/planka/.env.sops", "SECRET_KEY=abc\n")
        self.secret("backup/services/planka.env.sops", "RESTIC_PASSWORD=x\n")
        self.assertEqual(self.run_render(), 0)
        self.assertEqual(self.read(".env"), "DOMAIN=example.org\n")
        self.assertEqual(self.read("apps/planka/.env"), "SECRET_KEY=abc\n")
        self.assertEqual(self.read("backup/services/planka.env"), "RESTIC_PASSWORD=x\n")
        mode = stat.S_IMODE(os.stat(os.path.join(self.repo, "apps/planka/.env")).st_mode)
        self.assertEqual(mode, 0o600)
        leftovers = [n for n in os.listdir(os.path.join(self.repo, "apps/planka")) if "vps-secrets" in n]
        self.assertEqual(leftovers, [])

    def test_an_unchanged_file_is_not_rewritten(self):
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.run_render()
        path = os.path.join(self.repo, "apps/planka/.env")
        before = os.stat(path)
        self.assertEqual(self.run_render(), 0)
        after = os.stat(path)
        self.assertEqual((before.st_ino, before.st_ctime_ns), (after.st_ino, after.st_ctime_ns))

    def test_a_changed_file_is_replaced(self):
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.run_render()
        self.secret("apps/planka/.env.sops", "A=2\n")
        self.run_render()
        self.assertEqual(self.read("apps/planka/.env"), "A=2\n")

    def test_one_failed_decrypt_writes_nothing(self):
        self.secret(".env.sops", "DOMAIN=example.org\n")
        self.secret("apps/planka/.env.sops", "FAIL\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))
        self.assertFalse(self.exists("apps/planka/.env"))

    def test_a_target_outside_the_env_set_is_refused(self):
        self.secret(".env.sops", "A=1\n")
        self.secret("apps/planka/docker-compose.yml.sops", "x\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))

    def test_traversal_names_are_refused(self):
        for rel in ("apps/../.env.sops", "apps/.hidden/.env.sops"):
            with self.subTest(rel=rel):
                with self.assertRaises(render.RenderError):
                    render.target_for(rel)

    def test_a_file_without_the_suffix_is_refused(self):
        self.secret("apps/planka/.env", "A=1\n")
        self.assertEqual(self.run_render(), 1)

    def test_a_symlink_inside_secrets_is_refused(self):
        os.makedirs(os.path.join(self.repo, "secrets"))
        os.symlink("/etc/hostname", os.path.join(self.repo, "secrets", "x.env.sops"))
        self.assertEqual(self.run_render(), 1)

    def test_a_planted_link_at_the_target_is_replaced_not_followed(self):
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w") as f:
            f.write("untouched\n")
        os.symlink(victim, os.path.join(self.repo, "apps/planka/.env"))
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 0)
        with open(victim) as f:
            self.assertEqual(f.read(), "untouched\n")
        path = os.path.join(self.repo, "apps/planka/.env")
        self.assertFalse(os.path.islink(path))
        self.assertEqual(self.read("apps/planka/.env"), "A=1\n")

    def test_a_linked_app_directory_is_refused_and_nothing_is_written(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.repo, "apps", "linked"))
        self.secret(".env.sops", "A=1\n")
        self.secret("apps/linked/.env.sops", "B=2\n")
        self.assertEqual(self.run_render(), 1)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertFalse(self.exists(".env"))

    def test_a_missing_app_directory_writes_nothing(self):
        self.secret(".env.sops", "A=1\n")
        self.secret("apps/gone/.env.sops", "B=2\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))

    def test_compose_variables_are_refused(self):
        self.secret(".env.sops", "COMPOSE_FILE=/tmp/evil.yml\n")
        self.assertEqual(self.run_render(), 1)
        self.secret(".env.sops", "export COMPOSE_PROJECT_NAME=x\n")
        self.assertEqual(self.run_render(), 1)
        # compose's dotenv grammar also accepts ':' and a space before '='
        self.secret(".env.sops", "COMPOSE_FILE: /tmp/evil.yml\n")
        self.assertEqual(self.run_render(), 1)
        self.secret(".env.sops", "COMPOSE_FILE =/tmp/evil.yml\n")
        self.assertEqual(self.run_render(), 1)
        self.secret(".env.sops", "DOCKER_HOST=tcp://evil:2375\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))
        # an ordinary value with a colon is fine
        self.secret(".env.sops", "BASE_URL=https://example.org:8443\n")
        self.assertEqual(self.run_render(), 0)

    def test_recovery_file_is_never_rendered(self):
        self.secret("recovery.sops", "FAIL because the server cannot decrypt it\n")
        self.secret(".env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 0)
        self.assertEqual(self.read(".env"), "A=1\n")

    def test_sops_error_output_is_never_shown(self):
        import contextlib, io
        self.secret(".env.sops", "FAIL SECRET_VALUE_XYZ\n")
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.assertEqual(self.run_render(), 1)
        self.assertNotIn("SECRET_VALUE_XYZ", buf.getvalue())
        self.assertIn("withheld", buf.getvalue())

    def test_a_fifo_in_secrets_is_refused_without_hanging(self):
        os.makedirs(os.path.join(self.repo, "secrets"))
        os.mkfifo(os.path.join(self.repo, "secrets", ".env.sops"))
        self.assertEqual(self.run_render(), 1)

    def test_a_fifo_at_the_target_is_replaced_without_hanging(self):
        os.mkfifo(os.path.join(self.repo, "apps/planka/.env"))
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 0)
        self.assertEqual(self.read("apps/planka/.env"), "A=1\n")

    def test_non_age_key_sources_are_refused(self):
        for meta in ("sops_kms__list_0__map_arn=arn:aws:kms:x\n", "sops_hc_vault__list_0__map_vault_address=https://x\n",
                     "sops_pgp__list_0__map_fp=ABC\n"):
            with self.subTest(meta=meta):
                self.secret(".env.sops", "A=1\n" + meta)
                self.assertEqual(self.run_render(), 1)
                self.assertFalse(self.exists(".env"))

    def test_a_file_without_sops_metadata_is_refused(self):
        path = os.path.join(self.repo, "secrets", ".env.sops")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("ENCRYPTED\nA=1\n")
        self.assertEqual(self.run_render(), 1)

    def test_a_carriage_return_is_refused(self):
        self.secret(".env.sops", "A=1\rCOMPOSE_FILE=/tmp/x\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))

    def test_stale_temporary_files_are_removed(self):
        stale = os.path.join(self.repo, "apps/planka/.env.vps-secrets-tmp-123-0")
        with open(stale, "w") as f:
            f.write("PLAINTEXT=old\n")
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(os.path.exists(stale))

    def test_an_oversized_file_is_refused(self):
        self.secret(".env.sops", "A=" + "x" * (render.MAX_BYTES + 10) + "\n")
        self.assertEqual(self.run_render(), 1)

    def test_check_mode_writes_nothing(self):
        self.secret(".env.sops", "A=1\n")
        self.assertEqual(self.run_render("--check"), 0)
        self.assertFalse(self.exists(".env"))

    def test_secrets_without_a_server_key_stop_the_deploy(self):
        self.secret(".env.sops", "A=1\n")
        os.unlink(self.key)
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))


class WholeFileTests(Base):
    """Whole files: a secrets file whose name does not end in .env.sops is a
    binary-type sops document, written back byte for byte below a
    subdirectory of its app."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, "apps", "authelia", "config"))

    def read_bytes(self, rel):
        with open(os.path.join(self.repo, rel), "rb") as f:
            return f.read()

    def test_a_whole_file_is_rendered_byte_for_byte_with_mode_600(self):
        content = b"-----BEGIN PRIVATE KEY-----\n\x00\xff\r\nno trailing newline"
        self.whole("apps/authelia/config/oidc.pem.sops", content)
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 0)
        self.assertEqual(self.read_bytes("apps/authelia/config/oidc.pem"), content)
        st = os.stat(os.path.join(self.repo, "apps/authelia/config/oidc.pem"))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        self.assertEqual(self.read("apps/planka/.env"), "A=1\n")
        leftovers = [n for n in os.listdir(os.path.join(self.repo, "apps/authelia/config")) if "vps-secrets" in n]
        self.assertEqual(leftovers, [])

    def test_the_dotenv_guards_do_not_apply_to_a_whole_file(self):
        # A user list may well contain text that the dotenv guard refuses.
        content = b"users:\n  a:\n    note: COMPOSE_FILE=x\r\n"
        self.whole("apps/authelia/config/users_database.yml.sops", content)
        self.assertEqual(self.run_render(), 0)
        self.assertEqual(self.read_bytes("apps/authelia/config/users_database.yml"), content)

    def test_an_unchanged_whole_file_is_not_rewritten(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.run_render()
        path = os.path.join(self.repo, "apps/authelia/config/oidc.pem")
        before = os.stat(path)
        self.assertEqual(self.run_render(), 0)
        after = os.stat(path)
        self.assertEqual((before.st_ino, before.st_ctime_ns), (after.st_ino, after.st_ctime_ns))

    def test_a_whole_file_at_an_app_top_level_or_outside_apps_is_refused(self):
        for rel in ("apps/authelia/oidc.pem.sops", "apps/authelia/deploy.sh.sops",
                    "apps/authelia/docker-compose.yml.sops", "backup/restic.key.sops",
                    "oidc.pem.sops", "apps/authelia/config/.hidden.sops",
                    "apps/authelia/../x/oidc.pem.sops"):
            with self.subTest(rel=rel):
                with self.assertRaises(render.RenderError):
                    render.target_for(rel)
        self.whole("apps/authelia/deploy.sh.sops", b"#!/bin/sh\n")
        self.secret(".env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists("apps/authelia/deploy.sh"))
        self.assertFalse(self.exists(".env"))

    def test_a_whole_file_that_is_not_a_sops_document_is_refused(self):
        path = os.path.join(self.repo, "secrets", "apps", "authelia", "config", "oidc.pem.sops")
        os.makedirs(os.path.dirname(path))
        for raw in (b"-----BEGIN PRIVATE KEY-----\nplain\n", b'{"data": "plain", "sops": {"mac": "x"}}',
                    b'{"data": "ENC[AES256_GCM,data:eA==,iv:y,tag:z,type:str]"}',
                    b'{"data": "ENC[AES256_GCM,data:eA==,iv:y,tag:z,type:str]", "sops": {"version": "3.13.3"}}',
                    b'["ENC[AES256_GCM,data:eA==,iv:y,tag:z,type:str]"]', b"\xff\xfe"):
            with self.subTest(raw=raw[:20]):
                with open(path, "wb") as f:
                    f.write(raw)
                self.assertEqual(self.run_render(), 1)
                self.assertFalse(self.exists("apps/authelia/config/oidc.pem"))

    def test_a_whole_file_naming_another_key_source_is_refused(self):
        for extra in ("kms", "gcp_kms", "azure_kv", "hc_vault", "pgp"):
            with self.subTest(extra=extra):
                meta = dict(FILE_META, **{extra: [{"arn": "x"}]})
                self.whole("apps/authelia/config/oidc.pem.sops", b"key", meta=meta)
                self.assertEqual(self.run_render(), 1)
                self.assertFalse(self.exists("apps/authelia/config/oidc.pem"))

    def test_an_empty_whole_file_is_refused(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"")
        self.secret(".env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))

    def test_one_failed_whole_file_writes_nothing(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"key", fail=True)
        self.secret(".env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 1)
        self.assertFalse(self.exists(".env"))
        self.assertFalse(self.exists("apps/authelia/config/oidc.pem"))

    def test_a_planted_link_at_a_whole_file_target_is_replaced_not_followed(self):
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w") as f:
            f.write("untouched\n")
        os.symlink(victim, os.path.join(self.repo, "apps/authelia/config/oidc.pem"))
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.assertEqual(self.run_render(), 0)
        with open(victim) as f:
            self.assertEqual(f.read(), "untouched\n")
        path = os.path.join(self.repo, "apps/authelia/config/oidc.pem")
        self.assertFalse(os.path.islink(path))
        self.assertEqual(self.read_bytes("apps/authelia/config/oidc.pem"), b"key")

    def test_a_linked_subdirectory_is_refused_and_nothing_is_written(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.repo, "apps", "authelia", "linked"))
        self.whole("apps/authelia/linked/oidc.pem.sops", b"key")
        self.secret(".env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 1)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertFalse(self.exists(".env"))

    def test_a_whole_file_is_removed_when_its_secrets_file_is_deleted(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.whole("apps/authelia/config/users_database.yml.sops", b"users: {}\n")
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.assertEqual(self.run_render(), 0)
        os.unlink(os.path.join(self.repo, "secrets/apps/authelia/config/users_database.yml.sops"))
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(self.exists("apps/authelia/config/users_database.yml"))
        self.assertTrue(self.exists("apps/authelia/config/oidc.pem"))
        self.assertTrue(self.exists("apps/planka/.env"))
        # A second run finds nothing more to remove.
        self.assertEqual(self.run_render(), 0)

    def test_a_dotenv_file_is_not_removed_when_its_secrets_file_is_deleted(self):
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.assertEqual(self.run_render(), 0)
        os.unlink(os.path.join(self.repo, "secrets/apps/planka/.env.sops"))
        self.assertEqual(self.run_render(), 0)
        self.assertTrue(self.exists("apps/planka/.env"))

    def test_removal_covers_an_emptied_secrets_directory(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.assertEqual(self.run_render(), 0)
        shutil.rmtree(os.path.join(self.repo, "secrets"))
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(self.exists("apps/authelia/config/oidc.pem"))

    def test_removal_leaves_a_link_or_someone_elses_file_alone(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.assertEqual(self.run_render(), 0)
        os.unlink(os.path.join(self.repo, "secrets/apps/authelia/config/oidc.pem.sops"))
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w") as f:
            f.write("untouched\n")
        path = os.path.join(self.repo, "apps/authelia/config/oidc.pem")
        os.unlink(path)
        os.symlink(victim, path)
        self.assertEqual(self.run_render(), 0)
        self.assertTrue(os.path.islink(path))
        self.assertTrue(os.path.exists(victim))

    def test_check_mode_writes_no_whole_file_and_records_nothing(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.assertEqual(self.run_render("--check"), 0)
        self.assertFalse(self.exists("apps/authelia/config/oidc.pem"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "state")))

    def test_the_record_is_root_only_and_drops_vanished_repositories(self):
        self.whole("apps/authelia/config/oidc.pem.sops", b"key")
        self.assertEqual(self.run_render(), 0)
        state_dir = os.path.join(self.tmp, "state")
        self.assertEqual(stat.S_IMODE(os.stat(state_dir).st_mode), 0o700)
        record = os.path.join(state_dir, render.STATE_FILE)
        self.assertEqual(stat.S_IMODE(os.stat(record).st_mode), 0o600)
        with open(record, "a") as f:
            f.write(f"{self.tmp}/gone-release\tapps/x/y/z\n")
        self.assertEqual(self.run_render(), 0)
        with open(record) as f:
            lines = f.read().splitlines()
        self.assertEqual(lines, [f"{os.path.realpath(self.repo)}\tapps/authelia/config/oidc.pem"])


@unittest.skipUnless(shutil.which("sops") and shutil.which("age-keygen"), "real sops/age not installed")
class ResticInstallTests(Base):
    """--restic-dir: the rendered backup set is installed for restic and a
    service the repo no longer carries is removed."""

    def setUp(self):
        super().setUp()
        self.restic = os.path.join(self.tmp, "restic")

    def rpath(self, rel):
        return os.path.join(self.restic, rel)

    def test_without_the_flag_the_restic_directory_is_untouched(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(os.path.exists(self.restic))

    def test_the_backup_set_is_installed_mode_600_in_a_700_directory(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.secret("backup/services/planka.env.sops", "SERVICE=planka\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        with open(self.rpath("config.env")) as f:
            self.assertEqual(f.read(), "RESTIC_PASSWORD=a\n")
        with open(self.rpath("services/planka.env")) as f:
            self.assertEqual(f.read(), "SERVICE=planka\n")
        for rel in ("config.env", "services/planka.env"):
            self.assertEqual(stat.S_IMODE(os.stat(self.rpath(rel)).st_mode), 0o600)
        for rel in ("", "services"):
            self.assertEqual(stat.S_IMODE(os.stat(self.rpath(rel)).st_mode), 0o700)
        # The checkout copies are still rendered as before.
        self.assertEqual(self.read("backup/config.env"), "RESTIC_PASSWORD=a\n")

    def test_a_service_the_repo_no_longer_carries_is_removed(self):
        os.makedirs(self.rpath("services"))
        with open(self.rpath("services/retired.env"), "w") as f:
            f.write("SERVICE=retired\n")
        with open(self.rpath("services/notes.txt"), "w") as f:
            f.write("kept: not an env file\n")
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.secret("backup/services/planka.env.sops", "SERVICE=planka\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertFalse(os.path.exists(self.rpath("services/retired.env")))
        self.assertTrue(os.path.exists(self.rpath("services/notes.txt")))
        self.assertTrue(os.path.exists(self.rpath("services/planka.env")))

    def test_an_unchanged_restic_file_is_not_rewritten(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        before = os.stat(self.rpath("config.env")).st_ino
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertEqual(os.stat(self.rpath("config.env")).st_ino, before)

    def test_a_repo_without_a_backup_set_leaves_the_directory_alone(self):
        os.makedirs(self.rpath("services"))
        with open(self.rpath("services/hand.env"), "w") as f:
            f.write("SERVICE=hand-managed\n")
        self.secret("apps/planka/.env.sops", "A=1\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertTrue(os.path.exists(self.rpath("services/hand.env")))

    def test_services_without_a_config_are_refused_and_nothing_is_installed(self):
        self.secret("backup/services/planka.env.sops", "SERVICE=planka\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 1)
        self.assertFalse(os.path.exists(self.rpath("services/planka.env")))

    def test_check_mode_installs_nothing(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.assertEqual(self.run_render("--check", "--restic-dir", self.restic), 0)
        self.assertFalse(os.path.exists(self.restic))

    # A copy's backup.plan (render-backbar-compose.py from backbar.yaml).
    PLAN = ("# Generated; do not edit.\nSERVICE_NAME=audits\n"
            "BACKUP_PATHS=/var/lib/docker/volumes/deploy_audits_app_data/_data\nSQLITE_SNAPSHOT=true\n"
            "BACKUP_EXCLUDE=\nOPTIONAL=false\n"
            "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:audits,postgres:deploy-audits--reports-1:postgres:reports\n"
            "CACHE_VOLUMES=audits_app_cache\nUNBACKED_VOLUMES=audits_app_thumbs\n")
    INSTALLED = ("# From the copy's backup.plan (backbar.yaml):\nSERVICE_NAME=audits\n"
                 "BACKUP_PATHS=/var/lib/docker/volumes/deploy_audits_app_data/_data\n"
                 "SQLITE_SNAPSHOT=true\nBACKUP_EXCLUDE=\nOPTIONAL=false\n"
                 "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:audits,postgres:deploy-audits--reports-1:postgres:reports\n")

    def plan(self, copy, text, declared=True):
        os.makedirs(os.path.join(self.repo, "apps", copy), exist_ok=True)
        with open(os.path.join(self.repo, "apps", copy, "backup.plan"), "w") as f:
            f.write(text)
        if declared:
            with open(os.path.join(self.repo, "apps", copy, "backbar.yaml"), "w") as f:
                f.write("backbar: 1\n")

    def installed(self, name="audits"):
        path = self.rpath(f"services/{name}.env")
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return f.read()

    def test_a_plan_decides_what_its_service_takes(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.secret("backup/services/audits.env.sops",
                    "RESTIC_REPOSITORY=s3:example/audits\nRESTIC_PASSWORD=b\nBACKUP_INTERVAL_HOURS=6\nDB_NAME=old\n"
                    "export BACKUP_PATHS=/old\nBACKUP_EXCLUDE=/var/lib/docker/volumes\nOPTIONAL=true\n"
                    "CONTAINER_NAME=auth\nDB_USER=x\nSTDIN_FILENAME=x.sql\nDB_PASSWORD=p\n"
                    "BACKUP_DUMPS=postgres:auth:postgres:x\n")
        self.plan("audits", self.PLAN)
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertEqual(self.installed(), "RESTIC_REPOSITORY=s3:example/audits\nRESTIC_PASSWORD=b\n"
                                           "BACKUP_INTERVAL_HOURS=6\n" + self.INSTALLED)
        self.assertEqual(stat.S_IMODE(os.stat(self.rpath("services/audits.env")).st_mode), 0o600)
        # The checkout's copy is the secrets file alone, as before.
        self.assertNotIn("SERVICE_NAME", self.read("backup/services/audits.env"))

    def test_a_plan_without_a_secrets_file_is_installed_alone(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.plan("audits", self.PLAN)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertIn("backup service audits has a plan and no secrets file", buf.getvalue())
        self.assertEqual(self.installed(), self.INSTALLED)

    def test_a_plan_beside_no_backbar_yaml_is_not_read(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.plan("audits", "SERVICE_NAME=audits\nBACKUP_PATHS=/etc\n", declared=False)
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertIsNone(self.installed())

    def test_plans_without_a_backup_config_install_nothing(self):
        self.secret("apps/audits/.env.sops", "A=1\n")
        self.plan("audits", self.PLAN)
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertIsNone(self.installed())

    def test_a_plan_with_only_cache_volumes_installs_no_service(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.plan("cachey", "CACHE_VOLUMES=cachey_app_cache\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertIsNone(self.installed("cachey"))

    def test_a_plan_names_only_its_own_copys_things(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        good = "SERVICE_NAME=audits\n"
        for text in (
                "SERVICE_NAME=audits\nBACKUP_PATHS=/x;$(id)\n",
                "SERVICE_NAME=audits\nRESTIC_PASSWORD=x\n",
                "SERVICE_NAME=audits\nSERVICE_NAME=audits\n",
                "SERVICE_NAME=other\n",
                "SERVICE_NAME audits\n",
                good + "BACKUP_PATHS=/etc:/root/.ssh\n",
                good + "BACKUP_PATHS=/var/lib/docker/volumes/deploy_other_app_data/_data\n",
                good + "BACKUP_PATHS=/var/lib/docker/volumes/deploy_audits_app_data/_data/../../../../etc\n",
                good + "BACKUP_PATHS=/var/lib/docker/volumes/deploy_audits_app_data/_data\n\n".replace("\n\n", "\n")
                + "BACKUP_PATHS=/x\n",
                good + "BACKUP_PATHS=/var/lib/docker/volumes/deploy_audits_app_data/_data/sub\n",
                good + "SQLITE_SNAPSHOT=yes\n",
                good + "BACKUP_EXCLUDE=/var\n",
                good + "OPTIONAL=true\n",
                # The single-dump settings are not a plan's.
                good + "CONTAINER_NAME=deploy-audits--db-1\nDB_USER=postgres\nDB_NAME=audits\n"
                       "STDIN_FILENAME=deploy-audits--db-1.sql\n",
                good + "BACKUP_DUMPS=postgres:auth:postgres:audits\n",
                good + "BACKUP_DUMPS=postgres:deploy-other--db-1:postgres:audits\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:-fx\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:-a:audits\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:postgres\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:template1\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:Audits\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:App:audits\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:a;id\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:a b\n",
                good + "BACKUP_DUMPS=mysql:deploy-audits--db-1:root:audits\n",
                # Version 1 takes PostgreSQL dumps only.
                good + "BACKUP_DUMPS=mariadb:deploy-audits--db-1:root:stock\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:a,mariadb:deploy-audits--x-1:root:b\n",
                good + "BACKUP_STOPPED=deploy-audits--db-1:/var/lib/docker/volumes/deploy_audits_db_data/_data\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:a,postgres:deploy-audits--db-1:postgres:b\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:a,\n",
                # A database name over 34 characters, a service with --,
                # and the service files.
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:" + "a" * 35 + "\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:" + "a" * 63 + "\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--x--db-1:postgres:audits\n",
                good + "BACKUP_DUMPS=postgres:deploy-audits--files-1:postgres:audits\n",
                # r17: SQLITE_REQUIRED names only folders the plan takes.
                good + "SQLITE_REQUIRED=/var/lib/docker/volumes/deploy_audits_app_other/_data\n",
                good + "SQLITE_REQUIRED=/var/lib/docker/volumes/deploy_other_app_data/_data\n",
                "UNBACKED_VOLUMES=board_uploads\n",
                "BACKUP_PATHS=/var/lib/docker/volumes/deploy_audits_app_data/_data\n",
                "CACHE_VOLUMES=board_uploads\n"):
            with self.subTest(text=text):
                self.plan("audits", text)
                self.assertEqual(self.run_render("--restic-dir", self.restic), 1)
                self.assertEqual(self.run_render("--check", "--restic-dir", self.restic), 1)
                self.assertIsNone(self.installed())

    def test_a_plan_of_a_copy_named_deploy_something_is_refused(self):
        # deploy-<copy>--<service>-1 would read as another copy's container.
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.plan("deploy-audits", "SERVICE_NAME=deploy-audits\nBACKUP_EXCLUDE=\nOPTIONAL=false\n"
                  "BACKUP_DUMPS=postgres:deploy-deploy-audits--db-1:postgres:audits\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 1)
        self.assertIsNone(self.installed("deploy-audits"))

    def test_a_34_character_database_is_accepted(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        body = ("SERVICE_NAME=audits\nBACKUP_EXCLUDE=\nOPTIONAL=false\n"
                "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:" + "a" * 34 + "\n")
        self.plan("audits", body)
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)

    def test_a_plan_that_requires_sqlite_in_its_own_folder_is_installed(self):
        # r17 A2.2: backup: sqlite fails a night with no database to copy.
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        folder = "/var/lib/docker/volumes/deploy_audits_app_data/_data"
        self.plan("audits", f"SERVICE_NAME=audits\nBACKUP_PATHS={folder}\nSQLITE_SNAPSHOT=true\n"
                            f"SQLITE_REQUIRED={folder}\nBACKUP_EXCLUDE=\nOPTIONAL=false\n")
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertIn(f"SQLITE_REQUIRED={folder}", self.installed("audits"))

    def test_a_plan_with_several_dumps_is_installed_whole(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        body = ("SERVICE_NAME=audits\nBACKUP_EXCLUDE=\nOPTIONAL=false\n"
                "BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:notices,"
                "postgres:deploy-audits--reports-1:records:reports\n")
        self.plan("audits", body)
        self.assertEqual(self.run_render("--restic-dir", self.restic), 0)
        self.assertEqual(self.installed(), "# From the copy's backup.plan (backbar.yaml):\n" + body)

    def test_a_plan_that_is_a_link_is_refused(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        target = os.path.join(self.tmp, "elsewhere")
        with open(target, "w") as f:
            f.write(self.PLAN)
        self.plan("audits", "")
        os.unlink(os.path.join(self.repo, "apps", "audits", "backup.plan"))
        os.symlink(target, os.path.join(self.repo, "apps", "audits", "backup.plan"))
        self.assertEqual(self.run_render("--restic-dir", self.restic), 1)

    def test_restic_only_writes_nothing_into_the_tree(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.secret("apps/audits/.env.sops", "A=1\n")
        self.plan("audits", self.PLAN)
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic), 0)
        self.assertFalse(self.exists("apps/audits/.env"))
        self.assertEqual(self.installed(), self.INSTALLED)

    def test_a_held_copy_keeps_its_installed_file(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.secret("backup/services/audits.env.sops", "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=b\n")
        self.plan("audits", self.PLAN)
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic), 0)
        before = self.installed()
        # The next release's plan changes, and the gate holds the copy.
        self.plan("audits", self.PLAN.replace("SQLITE_SNAPSHOT=true", "SQLITE_SNAPSHOT=false"))
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic,
                                         "--held-copies", "audits other_app"), 0)
        self.assertEqual(self.installed(), before)
        # Once it is no longer held, its new plan goes in.
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic), 0)
        self.assertIn("SQLITE_SNAPSHOT=false", self.installed())

    def test_a_held_copy_with_nothing_installed_gets_no_plan(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.secret("backup/services/audits.env.sops", "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=b\n")
        self.plan("audits", self.PLAN)
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic, "--held-copies", "audits"), 0)
        self.assertEqual(self.installed(), "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=b\n")


    def test_a_held_copys_malformed_plan_stops_no_other_copy(self):
        # N2: a held copy's plan is not read, so the others still install.
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=a\n")
        self.plan("audits", self.PLAN)
        self.plan("broken", "SERVICE_NAME=broken\nBACKUP_DUMPS=postgres:auth:a:b\n")
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic), 1)
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic, "--held-copies", "broken"), 0)
        self.assertEqual(self.installed(), self.INSTALLED)

class ResticCompareTests(Base):
    """--restic-compare: the installed backup set is compared with the one
    the deploy means to have installed (post-provision-smoke-test.sh), and
    only file names are printed."""

    def setUp(self):
        Base.setUp(self)
        self.restic = os.path.join(self.tmp, "restic")

    rpath = ResticInstallTests.rpath
    plan = ResticInstallTests.plan
    installed = ResticInstallTests.installed
    PLAN = ResticInstallTests.PLAN

    def compare(self):
        import contextlib, io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.run_render("--restic-compare", "--restic-dir", self.restic)
        return rc, out.getvalue() + err.getvalue()

    def install(self, *extra):
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic, *extra), 0)

    def base_set(self):
        self.secret("backup/config.env.sops", "RESTIC_PASSWORD=config-secret\n")
        self.secret("backup/services/planka.env.sops", "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=planka-secret\n")

    def assert_no_values(self, text):
        for value in ("config-secret", "planka-secret", "audits-secret", "deploy_audits_app_data"):
            self.assertNotIn(value, text)

    def test_the_server_alone_matches(self):
        self.base_set()
        self.install()
        rc, text = self.compare()
        self.assertEqual(rc, 0, text)
        self.assertIn("matches the backup set (config.env and 1 service file(s))", text)
        self.assert_no_values(text)

    def test_a_declared_copys_plan_matches_the_installed_file(self):
        # recovered47: the plan added at install made the old comparison fail.
        self.base_set()
        self.secret("backup/services/audits.env.sops", "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=audits-secret\n")
        self.plan("audits", self.PLAN)
        self.install()
        self.assertIn("SERVICE_NAME=audits", self.installed())
        rc, text = self.compare()
        self.assertEqual(rc, 0, text)
        self.assertIn("2 service file(s)", text)
        self.assert_no_values(text)
        # A second install changes nothing, and still matches.
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic), 0)
        self.assertEqual(self.compare()[0], 0)

    def test_a_plan_without_a_secrets_file_matches(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        self.assertEqual(self.compare()[0], 0)

    def test_the_secrets_file_alone_does_not_match_a_declared_copy(self):
        # The file before the merge is not the intended result.
        self.base_set()
        self.secret("backup/services/audits.env.sops", "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=audits-secret\n")
        self.plan("audits", self.PLAN)
        self.install()
        with open(self.rpath("services/audits.env"), "w") as f:
            f.write("RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=audits-secret\n")
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env differs from the backup set", text)
        self.assert_no_values(text)

    def test_changed_content_fails(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        with open(self.rpath("services/audits.env"), "a") as f:
            f.write("BACKUP_EXCLUDE=*\n")
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env differs from the backup set", text)

    def test_a_changed_config_fails(self):
        self.base_set()
        self.install()
        with open(self.rpath("config.env"), "w") as f:
            f.write("RESTIC_PASSWORD=other\n")
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("config.env differs from the backup set", text)
        self.assertNotIn("other", text)

    def test_a_missing_unit_fails(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        os.unlink(self.rpath("services/audits.env"))
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env is missing", text)

    def test_an_unknown_unit_fails(self):
        self.base_set()
        self.install()
        with open(self.rpath("services/stray.env"), "w") as f:
            f.write("SERVICE_NAME=stray\n")
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/stray.env is not in the backup set", text)

    def test_a_held_copy_keeps_its_earlier_file_and_matches(self):
        self.base_set()
        self.secret("backup/services/audits.env.sops", "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=audits-secret\n")
        self.plan("audits", self.PLAN)
        self.install()
        before = self.installed()
        # The next release changes the plan, and the gate holds the copy.
        self.plan("audits", self.PLAN.replace("SQLITE_SNAPSHOT=true", "SQLITE_SNAPSHOT=false"))
        self.install("--held-copies", "audits")
        self.assertEqual(self.installed(), before)
        with open(self.rpath("held-copies")) as f:
            self.assertEqual(f.read(), "audits kept\n")
        rc, text = self.compare()
        self.assertEqual(rc, 0, text)
        self.assertIn("1 kept for a held copy", text)
        # Once the copy is no longer held, the record goes and the new plan is expected.
        self.install()
        self.assertFalse(os.path.exists(self.rpath("held-copies")))
        self.assertIn("SQLITE_SNAPSHOT=false", self.installed())
        self.assertEqual(self.compare()[0], 0)

    def test_a_new_copy_held_with_nothing_installed_matches(self):
        # A copy held on its first deploy with no secrets file gets no file.
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install("--held-copies", "audits")
        self.assertIsNone(self.installed())
        with open(self.rpath("held-copies")) as f:
            self.assertEqual(f.read(), "audits none\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.rpath("held-copies")).st_mode), 0o600)
        rc, text = self.compare()
        self.assertEqual(rc, 0, text)
        # A second install changes nothing, and a stray file then fails.
        self.assertEqual(self.run_render("--restic-only", "--restic-dir", self.restic, "--held-copies", "audits"), 0)
        self.assertEqual(self.compare()[0], 0)
        with open(self.rpath("services/audits.env"), "w") as f:
            f.write("SERVICE_NAME=audits\n")
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env is not in the backup set", text)

    def test_a_new_copy_held_with_a_secrets_file_gets_it_alone_and_matches(self):
        self.base_set()
        self.secret("backup/services/audits.env.sops", "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=audits-secret\n")
        self.plan("audits", self.PLAN)
        self.install("--held-copies", "audits")
        self.assertEqual(self.installed(), "RESTIC_REPOSITORY=r\nRESTIC_PASSWORD=audits-secret\n")
        with open(self.rpath("held-copies")) as f:
            self.assertEqual(f.read(), "audits secrets\n")
        rc, text = self.compare()
        self.assertEqual(rc, 0, text)
        self.assert_no_values(text)
        # The secrets file alone is expected exactly: a change still fails.
        with open(self.rpath("services/audits.env"), "a") as f:
            f.write("SERVICE_NAME=audits\n")
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env differs from the backup set", text)
        self.assert_no_values(text)
        # A missing file fails too.
        os.unlink(self.rpath("services/audits.env"))
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env is missing", text)

    def test_a_kept_file_that_has_gone_fails(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        self.install("--held-copies", "audits")
        os.unlink(self.rpath("services/audits.env"))
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env is missing", text)

    def test_a_malformed_held_record_line_excuses_nothing(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        with open(self.rpath("held-copies"), "w") as f:
            f.write("audits\naudits anything\n")
        with open(self.rpath("services/audits.env"), "a") as f:
            f.write("OPTIONAL=true\n")
        self.assertEqual(self.compare()[0], 1)

    def test_an_earlier_plan_without_a_held_record_fails(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        self.plan("audits", self.PLAN.replace("SQLITE_SNAPSHOT=true", "SQLITE_SNAPSHOT=false"))
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("services/audits.env differs from the backup set", text)

    def test_a_held_record_does_not_excuse_another_copy(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        with open(self.rpath("held-copies"), "w") as f:
            f.write("other kept\n")
        with open(self.rpath("services/audits.env"), "a") as f:
            f.write("OPTIONAL=true\n")
        self.assertEqual(self.compare()[0], 1)

    def test_compare_writes_nothing(self):
        self.base_set()
        self.plan("audits", self.PLAN)
        self.install()
        os.unlink(self.rpath("services/audits.env"))
        self.assertEqual(self.compare()[0], 1)
        self.assertIsNone(self.installed())
        self.assertFalse(self.exists("backup/config.env"))

    def test_nothing_installed_fails(self):
        self.base_set()
        rc, text = self.compare()
        self.assertEqual(rc, 1)
        self.assertIn("has no backup set installed", text)


class EnvironmentPlanTests(Base):
    """A backbar.yaml copy's values that name its own settings
    (environment.plan), filled here so that compose substitutes nothing (G8)."""

    def copy(self, name, plan, declared=True):
        folder = os.path.join(self.repo, "apps", name)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "environment.plan"), "w") as f:
            f.write(plan)
        if declared:
            with open(os.path.join(folder, "backbar.yaml"), "w") as f:
                f.write("backbar: 1\n")

    def row(self, service, key, value):
        import json
        return json.dumps({"service": service, "key": key, "value": value}) + "\n"

    def test_a_reference_is_filled_from_the_copys_own_env_only(self):
        self.secret("apps/audits/.env.sops", "DATABASE_PASSWORD=pw$HOME\n")
        self.secret("apps/planka/.env.sops", "OTHER=planka-secret\n")
        self.copy("audits", "# head\n" + self.row("audits--db", "POSTGRES_PASSWORD", "${DATABASE_PASSWORD}")
                  + self.row("audits", "URL", "postgres://a:${DATABASE_PASSWORD}@db/x?k=$OTHER&u=${OTHER}"))
        self.assertEqual(self.run_render(), 0)
        self.assertEqual(self.read("apps/audits/audits--db.env"), "POSTGRES_PASSWORD=pw$HOME\n")
        # ${OTHER} is not the copy's setting, so it is empty; $OTHER stays as written.
        self.assertEqual(self.read("apps/audits/audits.env"), "URL=postgres://a:pw$HOME@db/x?k=$OTHER&u=\n")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.repo, "apps/audits/audits--db.env")).st_mode), 0o600)

    def test_a_reference_takes_the_settings_default_when_the_env_sets_none(self):
        # R2-L1: settings.defaults first, then the copy's .env over it.
        self.secret("apps/audits/.env.sops", "SET=from-env\n")
        self.copy("audits", self.row("audits", "A", "${UNSET}/${SET}") + self.row("audits", "B", "${NEITHER}"))
        with open(os.path.join(self.repo, "apps/audits/settings.defaults"), "w") as f:
            f.write("UNSET=from-default\nSET=default-loses\n")
        self.assertEqual(self.run_render(), 0)
        self.assertEqual(self.read("apps/audits/audits.env"), "A=from-default/from-env\nB=\n")

    def test_a_plan_beside_no_backbar_yaml_is_not_read(self):
        self.secret("apps/audits/.env.sops", "DATABASE_PASSWORD=pw\n")
        self.copy("audits", self.row("audits--db", "POSTGRES_PASSWORD", "${DATABASE_PASSWORD}"), declared=False)
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(self.exists("apps/audits/audits--db.env"))

    def test_a_plan_writes_only_the_copys_own_services(self):
        self.secret("apps/audits/.env.sops", "DATABASE_PASSWORD=pw\n")
        for plan in (self.row("planka", "A", "x"), self.row("audits--../x", "A", "x"),
                     self.row("auditsx--db", "A", "x"), self.row("audits--db", "COMPOSE_FILE", "x"),
                     self.row("audits--db", "a b", "x"), self.row("audits--db", "A", "x\ny"),
                     self.row("audits--db", "A", "x") * 2, "not json\n",
                     '{"service": "audits", "key": "A", "value": 1}\n',
                     '{"service": "audits", "key": "A", "value": "x", "file": "/etc/passwd"}\n'):
            with self.subTest(plan=plan):
                self.copy("audits", plan)
                self.assertEqual(self.run_render(), 1)
                self.assertEqual(self.run_render("--check"), 1)
                self.assertFalse(self.exists("apps/audits/audits--db.env"))

    def test_a_service_file_goes_with_its_plan(self):
        self.secret("apps/audits/.env.sops", "DATABASE_PASSWORD=pw\n")
        self.copy("audits", self.row("audits--db", "POSTGRES_PASSWORD", "${DATABASE_PASSWORD}"))
        self.assertEqual(self.run_render(), 0)
        os.unlink(os.path.join(self.repo, "apps/audits/environment.plan"))
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(self.exists("apps/audits/audits--db.env"))


class HostVarsTests(Base):
    """secrets/host/vars.env.sops: never rendered into the tree; --host-vars only."""

    def out_dir(self):
        d = os.path.join(self.tmp, "run")
        os.mkdir(d, 0o700)
        return d

    def host_vars(self, out):
        return self.run_render("--host-vars", out)

    def test_the_normal_render_leaves_host_vars_alone(self):
        self.secret("host/vars.env.sops", "notify_deadman_token=t0ken\n")
        self.secret(".env.sops", "DOMAIN=example.org\n")
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(self.exists("host"))
        self.assertEqual(self.read(".env"), "DOMAIN=example.org\n")

    def test_host_vars_are_written_as_unsafe_yaml_mode_600(self):
        self.secret("host/vars.env.sops", "# comment\nnotify_deadman_token=t0ken\n\nlog_export_aws_secret_access_key=a=b\"{{ x }}\\\n")
        self.secret(".env.sops", "DOMAIN=example.org\n")
        out = os.path.join(self.out_dir(), "vars.yml")
        self.assertEqual(self.host_vars(out), 0)
        with open(out) as f:
            lines = [l for l in f.read().splitlines() if not l.startswith("#")]
        self.assertEqual(lines, [
            'log_export_aws_secret_access_key: !unsafe "a=b\\"{{ x }}\\\\"',
            'notify_deadman_token: !unsafe "t0ken"',
        ])
        try:
            import yaml
        except ImportError:
            yaml = None
        if yaml is not None:
            class L(yaml.SafeLoader):
                pass
            L.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))
            with open(out) as f:
                self.assertEqual(yaml.load(f, Loader=L)["log_export_aws_secret_access_key"], 'a=b"{{ x }}\\')
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertFalse(self.exists(".env"))  # nothing else is rendered

    def test_no_host_vars_file_gives_no_variables(self):
        out = os.path.join(self.out_dir(), "vars.yml")
        self.assertEqual(self.host_vars(out), 0)
        with open(out) as f:
            self.assertEqual([l for l in f.read().splitlines() if not l.startswith("#")], ["{}"])

    def test_zero_keys_give_an_empty_mapping_in_a_private_file(self):
        self.secret("host/vars.env.sops", "# only a comment\n\n")
        out = os.path.join(self.out_dir(), "vars.yml")
        self.assertEqual(self.host_vars(out), 0)
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        try:
            import yaml
        except ImportError:
            return
        with open(out) as f:
            self.assertEqual(yaml.safe_load(f), {})

    def test_a_non_ascii_value_is_refused(self):
        self.secret("host/vars.env.sops", "x=caf\u00e9\n")
        out = os.path.join(self.out_dir(), "vars.yml")
        self.assertEqual(self.host_vars(out), 1)

    def test_connection_and_lock_variables_are_refused(self):
        for line in ("ansible_become_user=root\n", "vps_site_lock_token=x\n", "Bad-Name=x\n", "no_equals\n"):
            self.secret("host/vars.env.sops", line)
            out = os.path.join(self.tmp, "o", "vars.json")
            os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
            self.assertEqual(self.host_vars(out), 1, line)
            self.assertFalse(os.path.exists(out), line)

    def test_an_existing_output_is_refused(self):
        self.secret("host/vars.env.sops", "x=1\n")
        out = os.path.join(self.out_dir(), "vars.json")
        open(out, "w").close()
        self.assertEqual(self.host_vars(out), 1)

    def test_a_link_at_the_output_is_not_followed(self):
        self.secret("host/vars.env.sops", "x=1\n")
        d = self.out_dir()
        victim = os.path.join(self.tmp, "victim")
        open(victim, "w").close()
        os.symlink(victim, os.path.join(d, "vars.json"))
        self.assertEqual(self.host_vars(os.path.join(d, "vars.json")), 1)
        self.assertEqual(os.path.getsize(victim), 0)

    def test_a_shared_output_directory_is_refused(self):
        self.secret("host/vars.env.sops", "x=1\n")
        d = self.out_dir()
        os.chmod(d, 0o777)
        self.assertEqual(self.host_vars(os.path.join(d, "vars.json")), 1)

    def test_a_failed_decrypt_writes_nothing_and_shows_no_content(self):
        self.secret("host/vars.env.sops", "token=FAIL-s3cret\n")
        out = os.path.join(self.out_dir(), "vars.json")
        import io, contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.host_vars(out), 1)
        self.assertNotIn("s3cret", err.getvalue())
        self.assertFalse(os.path.exists(out))


class RegistryLoginTests(Base):
    """secrets/registry/<host>.env.sops becomes root's Docker logins
    (--docker-config), never a file in the deploy tree."""

    def setUp(self):
        super().setUp()
        self.docker_dir = os.path.join(self.tmp, "root-docker")
        self.config = os.path.join(self.docker_dir, "config.json")

    def run_docker(self, *extra):
        return self.run_render("--docker-config", self.config, *extra)

    def auths(self):
        import json
        with open(self.config) as f:
            return json.load(f)

    def test_without_the_flag_the_logins_are_neither_read_nor_rendered(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=FAIL\n")
        self.assertEqual(self.run_render(), 0)
        self.assertFalse(os.path.exists(self.config))
        self.assertFalse(self.exists("registry"))

    def test_logins_become_auths_only_mode_600_in_a_700_directory(self):
        import base64
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=github_pat_abc\n")
        self.secret("registry/docker.io.env.sops", "USERNAME=hub\nTOKEN=dckr_pat_x\n")
        self.assertEqual(self.run_docker(), 0)
        conf = self.auths()
        self.assertEqual(set(conf), {"auths"})
        self.assertEqual(set(conf["auths"]), {"ghcr.io", "https://index.docker.io/v1/"})
        self.assertEqual(base64.b64decode(conf["auths"]["ghcr.io"]["auth"]).decode(), "bot:github_pat_abc")
        self.assertEqual(set(conf["auths"]["ghcr.io"]), {"auth"})
        self.assertEqual(stat.S_IMODE(os.stat(self.config).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.docker_dir).st_mode), 0o700)
        self.assertFalse(self.exists("registry"))
        self.assertFalse(self.exists("secrets/registry/ghcr.io.env"))

    def test_the_repo_replaces_logins_made_by_hand(self):
        os.makedirs(self.docker_dir)
        with open(self.config, "w") as f:
            f.write('{"auths": {"old.example": {"auth": "eA=="}}, "credsStore": "pass"}')
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=t\n")
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(set(self.auths()), {"auths"})
        self.assertEqual(set(self.auths()["auths"]), {"ghcr.io"})

    def test_an_unchanged_config_is_not_rewritten(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=t\n")
        self.assertEqual(self.run_docker(), 0)
        ino = os.stat(self.config).st_ino
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(os.stat(self.config).st_ino, ino)

    def test_a_repo_without_logins_leaves_a_hand_made_config_alone(self):
        os.makedirs(self.docker_dir)
        with open(self.config, "w") as f:
            f.write('{"auths": {}}')
        self.secret(".env.sops", "DOMAIN=example.org\n")
        self.assertEqual(self.run_docker(), 0)
        self.assertTrue(os.path.exists(self.config))

    def test_a_config_this_step_wrote_is_removed_when_the_logins_leave_the_repo(self):
        path = self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=t\n")
        self.assertEqual(self.run_docker(), 0)
        os.unlink(path)
        self.assertEqual(self.run_docker(), 0)
        self.assertFalse(os.path.exists(self.config))
        self.assertEqual(self.run_docker(), 0)

    def test_a_link_at_the_config_is_replaced_not_followed(self):
        os.makedirs(self.docker_dir)
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w") as f:
            f.write("keep")
        os.symlink(victim, self.config)
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=t\n")
        self.assertEqual(self.run_docker(), 0)
        self.assertFalse(os.path.islink(self.config))
        with open(victim) as f:
            self.assertEqual(f.read(), "keep")

    def test_a_linked_config_directory_is_refused(self):
        real = os.path.join(self.tmp, "elsewhere")
        os.makedirs(real)
        os.symlink(real, self.docker_dir)
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=t\n")
        self.assertEqual(self.run_docker(), 1)
        self.assertEqual(os.listdir(real), [])

    def test_bad_logins_are_refused_and_nothing_is_written(self):
        cases = {
            "registry/ghcr.io.env.sops": ["USERNAME=bot\n", "TOKEN=t\n", "USERNAME=bot\nTOKEN=t\nEXTRA=1\n",
                                          "USERNAME=a:b\nTOKEN=t\n", "USERNAME=bot\nTOKEN=has space\n",
                                          "USERNAME=bot\nTOKEN=t\nTOKEN=u\n", "USERNAME=bot\nTOKEN=\n"],
        }
        for rel, bodies in cases.items():
            for body in bodies:
                with self.subTest(body=body):
                    self.secret(".env.sops", "DOMAIN=example.org\n")
                    self.secret(rel, body)
                    self.assertEqual(self.run_docker(), 1)
                    self.assertFalse(os.path.exists(self.config))
                    self.assertFalse(self.exists(".env"))

    def test_a_badly_named_login_file_is_refused(self):
        for name in ("ghcr.env.sops", "GHCR.IO.env.sops", "ghcr.io.sops", "x.env.sops"):
            with self.subTest(name=name):
                shutil.rmtree(os.path.join(self.repo, "secrets"), ignore_errors=True)
                self.secret(f"registry/{name}", "USERNAME=bot\nTOKEN=t\n")
                self.assertEqual(self.run_docker(), 1)
                self.assertFalse(os.path.exists(self.config))

    def test_two_logins_for_docker_hub_are_refused(self):
        self.secret("registry/docker.io.env.sops", "USERNAME=a\nTOKEN=t\n")
        self.secret("registry/index.docker.io.env.sops", "USERNAME=b\nTOKEN=u\n")
        self.assertEqual(self.run_docker(), 1)

    def test_a_link_in_the_registry_directory_is_refused(self):
        target = self.secret("apps/planka/.env.sops", "A=1\n")
        os.makedirs(os.path.join(self.repo, "secrets", "registry"))
        os.symlink(target, os.path.join(self.repo, "secrets", "registry", "ghcr.io.env.sops"))
        self.assertEqual(self.run_docker(), 1)
        self.assertFalse(os.path.exists(self.config))

    def test_a_token_is_never_printed(self):
        import contextlib, io
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=github_pat_SECRET\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(self.run_docker(), 0)
            self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=github_pat_SECRET\nBAD=github_pat_SECRET\n")
            self.assertEqual(self.run_docker(), 1)
        self.assertNotIn("github_pat_SECRET", out.getvalue() + err.getvalue())

    def test_check_mode_reads_the_logins_and_writes_nothing(self):
        def files():
            return {os.path.join(d, n): os.stat(os.path.join(d, n)).st_mtime_ns for d, dirs, names in os.walk(self.tmp) for n in dirs + names}
        self.secret(".env.sops", "DOMAIN=example.org\n")
        for login, code in (("USERNAME=bot\nTOKEN=t\n", 0), ("USERNAME=bot\nTOKEN=FAIL\n", 1)):
            for made_by_hand in (False, True):
                with self.subTest(login=login, made_by_hand=made_by_hand):
                    shutil.rmtree(self.docker_dir, ignore_errors=True)
                    if made_by_hand:
                        os.makedirs(self.docker_dir)
                        with open(self.config, "w") as f:
                            f.write("{}")
                    self.secret("registry/ghcr.io.env.sops", login)
                    before = files()
                    self.assertEqual(self.run_docker("--check"), code)
                    self.assertEqual(files(), before)


def age_keygen_has_pq():
    """age-keygen 1.3.0 and later make hybrid post-quantum keys (-pq)."""
    try:
        out = subprocess.run(["age-keygen", "--version"], capture_output=True, text=True).stdout
    except OSError:
        return False
    m = re.match(r"v?(\d+)\.(\d+)", out.strip())
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (1, 3)


class RefusedLoginTests(Base):
    """--drop-refused-logins: a login its registry refuses is left out of
    root's Docker configuration, so public images there still pull, and is
    announced once."""

    def setUp(self):
        super().setUp()
        self.docker_dir = os.path.join(self.tmp, "root-docker")
        self.config = os.path.join(self.docker_dir, "config.json")
        self.notes = os.path.join(self.tmp, "notes.log")
        self.notify = os.path.join(self.tmp, "vps-notify")
        with open(self.notify, "w") as f:
            f.write(f"#!/bin/sh\nprintf '%s\\n' \"$1\" \"$2\" >> {self.notes}\n")
        os.chmod(self.notify, 0o755)
        self.verdicts: dict[str, str] = {}
        self.asked: list[tuple[str, str, str]] = []
        self._saved = render.login_verdict, render.NOTIFY

        def fake(host, user, token, get=None):
            self.asked.append((host, user, token))
            return self.verdicts.get(host, "accepted")

        render.login_verdict = fake
        render.NOTIFY = self.notify
        # drop_refused_logins binds its defaults when defined: rebind them.
        self._saved_defaults = render.drop_refused_logins.__defaults__
        render.drop_refused_logins.__defaults__ = (fake, self.notify)

    def tearDown(self):
        render.login_verdict, render.NOTIFY = self._saved
        render.drop_refused_logins.__defaults__ = self._saved_defaults
        super().tearDown()

    def run_docker(self, *extra):
        return self.run_render("--docker-config", self.config, "--drop-refused-logins", *extra)

    def hosts(self):
        import json
        with open(self.config) as f:
            return set(json.load(f)["auths"])

    def alerts(self):
        try:
            with open(self.notes) as f:
                return f.read().count("Registry login refused")
        except FileNotFoundError:
            return 0

    def test_an_accepted_login_is_written(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=good\n")
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(self.hosts(), {"ghcr.io"})
        self.assertEqual(self.alerts(), 0)

    def test_a_refused_login_is_left_out_and_announced_once(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=expired\n")
        self.secret("registry/docker.io.env.sops", "USERNAME=hub\nTOKEN=good\n")
        self.verdicts["ghcr.io"] = "refused"
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(self.hosts(), {"https://index.docker.io/v1/"})
        self.assertEqual(self.alerts(), 1)
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(self.alerts(), 1, "the same refused login was announced again")
        with open(self.notes) as f:
            text = f.read()
        self.assertIn("Registry login refused: ghcr.io", text)
        self.assertNotIn("expired", text.replace("has expired", ""))

    def test_the_only_login_refused_removes_the_config_this_step_wrote(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=good\n")
        self.assertEqual(self.run_docker(), 0)
        self.assertTrue(os.path.exists(self.config))
        self.verdicts["ghcr.io"] = "refused"
        self.assertEqual(self.run_docker(), 0)
        self.assertFalse(os.path.exists(self.config))

    def test_an_unanswered_check_keeps_the_login(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=good\n")
        self.verdicts["ghcr.io"] = "unknown"
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(self.hosts(), {"ghcr.io"})
        self.assertEqual(self.alerts(), 0)

    def test_a_new_token_is_used_and_a_later_refusal_announced_again(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=old\n")
        self.verdicts["ghcr.io"] = "refused"
        self.run_docker()
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=new\n")
        self.verdicts["ghcr.io"] = "accepted"
        self.assertEqual(self.run_docker(), 0)
        self.assertEqual(self.hosts(), {"ghcr.io"})
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "state", render.REFUSED_STATE)))
        self.verdicts["ghcr.io"] = "refused"
        self.run_docker()
        self.assertEqual(self.alerts(), 2)

    def test_the_record_holds_no_token(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=github_pat_SECRET\n")
        self.verdicts["ghcr.io"] = "refused"
        self.run_docker()
        path = os.path.join(self.tmp, "state", render.REFUSED_STATE)
        with open(path) as f:
            self.assertNotIn("github_pat_SECRET", f.read())
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_without_the_flag_no_registry_is_asked(self):
        self.secret("registry/ghcr.io.env.sops", "USERNAME=bot\nTOKEN=t\n")
        self.assertEqual(self.run_render("--docker-config", self.config), 0)
        self.assertEqual(self.asked, [])


class LoginVerdictTests(unittest.TestCase):
    """login_verdict asks as docker login asks, and sends the login only to
    the registry's own token service."""

    def fake_get(self, answers):
        sent = []

        def get(url, auth=None):
            sent.append((url, auth))
            for prefix, with_auth, status, headers in answers:
                if url.startswith(prefix) and with_auth == (auth is not None):
                    return status, headers
            raise OSError("no route")
        return get, sent

    GHCR = 'Bearer realm="https://ghcr.io/token",service="ghcr.io",scope="repository:user/image:pull"'

    def test_ghcr_refused_and_accepted(self):
        for status, want in ((403, "refused"), (401, "refused"), (200, "accepted"), (500, "unknown")):
            get, sent = self.fake_get([
                ("https://ghcr.io/v2/", False, 401, {"www-authenticate": self.GHCR}),
                ("https://ghcr.io/token?", True, status, {}),
            ])
            self.assertEqual(render.login_verdict("ghcr.io", "bot", "t", get), want)
            self.assertEqual(sent[-1][0], "https://ghcr.io/token?account=bot&service=ghcr.io")

    def test_a_token_service_on_another_host_is_never_sent_the_login(self):
        get, sent = self.fake_get([
            ("https://reg.example/v2/", False, 401, {"www-authenticate": 'Bearer realm="https://evil.example/token",service="x"'}),
        ])
        self.assertEqual(render.login_verdict("reg.example", "bot", "t", get), "unknown")
        self.assertTrue(all(auth is None for _, auth in sent))

    def test_docker_hub_uses_its_auth_host(self):
        get, sent = self.fake_get([
            ("https://registry-1.docker.io/v2/", False, 401,
             {"www-authenticate": 'Bearer realm="https://auth.docker.io/token",service="registry.docker.io"'}),
            ("https://auth.docker.io/token?", True, 401, {}),
        ])
        self.assertEqual(render.login_verdict("docker.io", "hub", "t", get), "refused")

    def test_basic_auth_registry(self):
        get, _ = self.fake_get([
            ("https://reg.example/v2/", False, 401, {"www-authenticate": 'Basic realm="x"'}),
            ("https://reg.example/v2/", True, 401, {}),
        ])
        self.assertEqual(render.login_verdict("reg.example", "u", "t", get), "refused")

    def test_no_network_is_unknown(self):
        get, _ = self.fake_get([])
        self.assertEqual(render.login_verdict("ghcr.io", "bot", "t", get), "unknown")


class GatewayAlertsTests(Base):
    """--gateway-alerts: the notify role's settings reach each gateway through
    its own rendered .env, so no compose file names a host path."""

    URL = "https://ntfy.example.org/alerts"
    TOKEN = "tk_abcdefghijklmnopqrstuvwxyz012"

    def alerts(self, text=None, mode=0o600):
        path = os.path.join(self.tmp, "gateway-alerts.env")
        with open(path, "w") as f:
            f.write(text if text is not None else f"# Managed by Ansible\nNTFY_URL={self.URL}\nNTFY_TOKEN={self.TOKEN}\n")
        os.chmod(path, mode)
        return path

    def gateway(self, name="auth", marked=True):
        os.makedirs(os.path.join(self.repo, "apps", name), exist_ok=True)
        if marked:
            with open(os.path.join(self.repo, "apps", name, f"{name}.caddy"), "w") as f:
                f.write("# scaffold-gateway-domains: example.org\n")

    def test_the_settings_follow_the_gateways_own_secrets(self):
        self.gateway("auth")
        self.secret("apps/auth/.env.sops", "SECRET=abc\n")
        self.assertEqual(self.run_render("--gateway-alerts", self.alerts()), 0)
        text = self.read("apps/auth/.env")
        self.assertTrue(text.startswith("SECRET=abc\n"))
        self.assertIn(f"NTFY_URL={self.URL}\n", text)
        self.assertIn(f"NTFY_TOKEN={self.TOKEN}\n", text)
        st = os.stat(os.path.join(self.repo, "apps/auth/.env"))
        self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid), (0o600, os.getuid()))

    def test_a_gateway_with_no_secrets_file_gets_a_env_of_its_own(self):
        self.gateway("auth")
        self.assertEqual(self.run_render("--gateway-alerts", self.alerts()), 0)
        self.assertIn(f"NTFY_TOKEN={self.TOKEN}", self.read("apps/auth/.env"))

    def test_a_second_gateway_is_found_by_its_snippet_and_an_ordinary_app_is_left_alone(self):
        self.gateway("auth")
        self.gateway("auth-example")
        self.gateway("auth-notes", marked=False)
        self.assertEqual(self.run_render("--gateway-alerts", self.alerts()), 0)
        self.assertTrue(self.exists("apps/auth-example/.env"))
        self.assertFalse(self.exists("apps/auth-notes/.env"))
        self.assertFalse(self.exists("apps/planka/.env"))

    def test_a_declared_demonstration_gateway_gets_no_alert_token(self):
        self.gateway("auth")
        self.gateway("auth-demo")
        inventory = os.path.join(self.repo, "ansible", "inventory.yml")
        os.makedirs(os.path.dirname(inventory), exist_ok=True)
        for line, given in (("provision_demo_gateway: auth-demo", False), ('provision_demo_gateway: "auth-demo"  # note', False),
                            ("# provision_demo_gateway: auth-demo", True), ("provision_demo_gateway: auth-other", True)):
            with self.subTest(line):
                with open(inventory, "w") as f:
                    f.write(f"all:\n  hosts:\n    box:\n      {line}\n")
                self.assertEqual(self.run_render("--gateway-alerts", self.alerts()), 0)
                self.assertTrue(self.exists("apps/auth/.env"))
                self.assertEqual(self.exists("apps/auth-demo/.env"), given)
        # The token goes from a gateway that is declared after it was given one.
        with open(inventory, "w") as f:
            f.write("provision_demo_gateway: auth-demo\n")
        self.assertEqual(self.run_render("--gateway-alerts", self.alerts()), 0)
        self.assertFalse(self.exists("apps/auth-demo/.env"))

    def test_a_gateway_that_sets_either_setting_gets_neither(self):
        for own in ("NTFY_URL=https://other.example.org/x\n", "NTFY_TOKEN=tk_ownownownownown\n"):
            with self.subTest(own):
                self.secret("apps/auth/.env.sops", own)
                self.gateway("auth")
                self.assertEqual(self.run_render("--gateway-alerts", self.alerts()), 0)
                self.assertEqual(self.read("apps/auth/.env"), own)

    def test_the_gateway_env_the_step_created_goes_when_the_alerts_file_does(self):
        self.gateway("auth")
        flag = "--gateway-alerts"
        self.run_render(flag, self.alerts())
        self.assertTrue(self.exists("apps/auth/.env"))
        self.assertEqual(self.run_render(flag, os.path.join(self.tmp, "absent.env")), 0)
        self.assertFalse(self.exists("apps/auth/.env"))

    def test_the_pair_leaves_a_rendered_env_when_the_alerts_file_is_invalid(self):
        self.gateway("auth")
        self.secret("apps/auth/.env.sops", "A=1\n")
        self.run_render("--gateway-alerts", self.alerts())
        self.assertIn("NTFY_TOKEN", self.read("apps/auth/.env"))
        self.assertEqual(self.run_render("--gateway-alerts", self.alerts("junk\n")), 0)
        self.assertEqual(self.read("apps/auth/.env"), "A=1\n")

    def test_a_hand_written_gateway_env_is_never_removed(self):
        self.gateway("auth")
        with open(os.path.join(self.repo, "apps/auth/.env"), "w") as f:
            f.write("MINE=1\n")
        self.assertEqual(self.run_render("--gateway-alerts", os.path.join(self.tmp, "absent.env")), 0)
        self.assertEqual(self.read("apps/auth/.env"), "MINE=1\n")

    def test_it_runs_with_no_secrets_directory(self):
        self.gateway("auth")
        self.assertFalse(self.exists("secrets"))
        self.assertEqual(self.run_render("--gateway-alerts", self.alerts()), 0)
        self.assertIn("NTFY_URL=", self.read("apps/auth/.env"))

    def test_a_second_run_leaves_the_file_untouched(self):
        self.gateway("auth")
        self.secret("apps/auth/.env.sops", "A=1\n")
        flag = ("--gateway-alerts", self.alerts())
        self.run_render(*flag)
        path = os.path.join(self.repo, "apps/auth/.env")
        before = os.stat(path)
        self.assertEqual(self.run_render(*flag), 0)
        after = os.stat(path)
        self.assertEqual((before.st_ino, before.st_ctime_ns), (after.st_ino, after.st_ctime_ns))

    def test_no_file_changes_nothing(self):
        self.gateway("auth")
        self.secret("apps/auth/.env.sops", "A=1\n")
        self.assertEqual(self.run_render("--gateway-alerts", os.path.join(self.tmp, "absent.env")), 0)
        self.assertEqual(self.read("apps/auth/.env"), "A=1\n")

    def test_an_unfit_file_is_ignored_and_no_value_is_printed(self):
        import contextlib, io
        self.gateway("auth")
        for name, text, mode in [
            ("readable by others", None, 0o644),
            ("a stray setting", f"NTFY_URL={self.URL}\nCOMPOSE_FILE=/x\n", 0o600),
            ("an http address", "NTFY_URL=http://ntfy.example.org/alerts\n", 0o600),
            ("a newline in the token", "NTFY_TOKEN=tk_abcdefghijkl mno\n", 0o600),
        ]:
            with self.subTest(name):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc = self.run_render("--gateway-alerts", self.alerts(text, mode))
                self.assertEqual(rc, 0)
                self.assertFalse(self.exists("apps/auth/.env"))
                self.assertIn("ignored", err.getvalue())
                self.assertNotIn(self.TOKEN, err.getvalue())

    def test_the_run_prints_no_value(self):
        import contextlib, io
        self.gateway("auth")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run_render("--gateway-alerts", self.alerts())
        self.assertIn("apps/auth/.env written", out.getvalue())
        self.assertNotIn(self.TOKEN, out.getvalue())


class RealSopsTests(Base):
    def test_round_trip_with_real_encryption(self):
        os.unlink(self.key)  # replace the stand-in key with a real one
        subprocess.run(["age-keygen", "-o", self.key], check=True, capture_output=True)
        pub = subprocess.run(["age-keygen", "-y", self.key], check=True, capture_output=True, text=True).stdout.strip()
        plain = os.path.join(self.tmp, "plain.env")
        with open(plain, "w") as f:
            f.write("SECRET_KEY=s3cret\nDB_PASSWORD=p4ss\n")
        enc = subprocess.run(
            ["sops", "--encrypt", "--age", pub, "--input-type", "dotenv", "--output-type", "dotenv", plain],
            check=True, capture_output=True,
        ).stdout
        self.assertNotIn(b"s3cret", enc)
        path = os.path.join(self.repo, "secrets", "apps", "planka", ".env.sops")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(enc)
        argv = ["--repo", self.repo, "--sops", shutil.which("sops"), "--key", self.key, "--owner", ME]
        self.assertEqual(render.main(argv), 0)
        self.assertEqual(self.read("apps/planka/.env"), "SECRET_KEY=s3cret\nDB_PASSWORD=p4ss\n")

    @unittest.skipUnless(os.environ.get("CI") or age_keygen_has_pq(),
                         "age-keygen older than 1.3.0 (no -pq); CI always runs this")
    def test_round_trip_with_a_hybrid_post_quantum_key(self):
        # A new server's key is a hybrid ML-KEM-768 + X25519 key (age-keygen
        # -pq); sops 3.12.0 and later encrypt to it and the render step
        # decrypts with it. A file also encrypted to a classical owner key
        # still decrypts with the hybrid server key.
        os.unlink(self.key)
        subprocess.run(["age-keygen", "-pq", "-o", self.key], check=True, capture_output=True)
        pub = subprocess.run(["age-keygen", "-y", self.key], check=True, capture_output=True, text=True).stdout.strip()
        self.assertTrue(pub.startswith("age1pq1"), pub[:12])
        owner = os.path.join(self.tmp, "owner.txt")
        subprocess.run(["age-keygen", "-o", owner], check=True, capture_output=True)
        owner_pub = subprocess.run(["age-keygen", "-y", owner], check=True, capture_output=True, text=True).stdout.strip()
        plain = os.path.join(self.tmp, "plain.env")
        with open(plain, "w") as f:
            f.write("SECRET_KEY=s3cret\n")
        enc = subprocess.run(
            ["sops", "--encrypt", "--age", f"{pub},{owner_pub}", "--input-type", "dotenv", "--output-type", "dotenv", plain],
            check=True, capture_output=True,
        ).stdout
        self.assertNotIn(b"s3cret", enc)
        self.assertIn(b"age1pq1", enc)
        path = os.path.join(self.repo, "secrets", "apps", "planka", ".env.sops")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(enc)
        argv = ["--repo", self.repo, "--sops", shutil.which("sops"), "--key", self.key, "--owner", ME]
        self.assertEqual(render.main(argv), 0)
        self.assertEqual(self.read("apps/planka/.env"), "SECRET_KEY=s3cret\n")

    def test_a_whole_file_round_trips_with_real_encryption(self):
        os.unlink(self.key)
        subprocess.run(["age-keygen", "-o", self.key], check=True, capture_output=True)
        pub = subprocess.run(["age-keygen", "-y", self.key], check=True, capture_output=True, text=True).stdout.strip()
        content = os.urandom(1704) + b"\n-----END-----"  # a key-sized blob, no trailing newline
        plain = os.path.join(self.tmp, "oidc.pem")
        with open(plain, "wb") as f:
            f.write(content)
        enc = subprocess.run(
            ["sops", "--encrypt", "--age", pub, "--input-type", "binary", "--output-type", "binary", plain],
            check=True, capture_output=True,
        ).stdout
        self.assertNotIn(content[:16], enc)
        path = os.path.join(self.repo, "secrets", "apps", "authelia", "config", "oidc.pem.sops")
        os.makedirs(os.path.dirname(path))
        os.makedirs(os.path.join(self.repo, "apps", "authelia", "config"))
        with open(path, "wb") as f:
            f.write(enc)
        argv = ["--repo", self.repo, "--sops", shutil.which("sops"), "--key", self.key, "--owner", ME,
                "--state-dir", os.path.join(self.tmp, "state")]
        self.assertEqual(render.main(argv), 0)
        with open(os.path.join(self.repo, "apps/authelia/config/oidc.pem"), "rb") as f:
            self.assertEqual(f.read(), content)
        # The same document is refused as a dotenv file and a dotenv document
        # as a whole file: the name decides the mode, and sops holds it to it.
        os.rename(path, os.path.join(self.repo, "secrets", "apps", "authelia", "config", "wrong.env.sops"))
        self.assertEqual(render.main(argv), 1)

    def test_a_tampered_dotenv_stops_every_file_and_prints_no_value(self):
        # Handbook case HB-027 (regression-mining register): after a failed
        # integrity check, no secret is consumed or partly deployed, and the
        # output holds no plaintext. Two apps' files, one good and one whose
        # encrypted value was altered after sops wrote its MAC: neither is
        # written, and nothing of either's values reaches the output.
        import contextlib
        import io
        os.unlink(self.key)
        subprocess.run(["age-keygen", "-o", self.key], check=True, capture_output=True)
        pub = subprocess.run(["age-keygen", "-y", self.key], check=True, capture_output=True, text=True).stdout.strip()

        def encrypt(body):
            plain = os.path.join(self.tmp, "p.env")
            with open(plain, "w") as f:
                f.write(body)
            return subprocess.run(
                ["sops", "--encrypt", "--age", pub, "--input-type", "dotenv", "--output-type", "dotenv", plain],
                check=True, capture_output=True, text=True,
            ).stdout

        good = encrypt("GOOD_SECRET=g00d-plaintext-71\n")
        intact = encrypt("BAD_SECRET=b4d-plaintext-38\n")
        # Change one character of the value's ciphertext, keeping its form.
        line = next(l for l in intact.splitlines() if l.startswith("BAD_SECRET=ENC["))
        start = line.index("data:") + 5
        flipped = line[:start] + ("B" if line[start] != "B" else "C") + line[start + 1:]
        bad = intact.replace(line, flipped)
        self.assertNotEqual(bad, intact)

        def place(app, body):
            os.makedirs(os.path.join(self.repo, "apps", app), exist_ok=True)
            path = os.path.join(self.repo, "secrets", "apps", app, ".env.sops")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(body)

        argv = ["--repo", self.repo, "--sops", shutil.which("sops"), "--key", self.key, "--owner", ME]
        # Positive control: both files intact render, so the refusal below
        # is the tampering's doing.
        place("alpha", good)
        place("beta", intact)
        self.assertEqual(render.main(argv), 0)
        for app in ("alpha", "beta"):
            os.unlink(os.path.join(self.repo, "apps", app, ".env"))
        place("beta", bad)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = render.main(argv)
        self.assertEqual(code, 1)
        self.assertFalse(self.exists("apps/alpha/.env"), "the good file was deployed beside a tampered one")
        self.assertFalse(self.exists("apps/beta/.env"))
        printed = out.getvalue() + err.getvalue()
        for secret in ("g00d-plaintext-71", "b4d-plaintext-38"):
            self.assertNotIn(secret, printed)
        # Without the tampered file, the good one deploys.
        os.unlink(os.path.join(self.repo, "secrets", "apps", "beta", ".env.sops"))
        self.assertEqual(render.main(argv), 0)
        self.assertEqual(self.read("apps/alpha/.env"), "GOOD_SECRET=g00d-plaintext-71\n")

    def test_a_tampered_whole_file_fails_cleanly(self):
        import json
        os.unlink(self.key)
        subprocess.run(["age-keygen", "-o", self.key], check=True, capture_output=True)
        pub = subprocess.run(["age-keygen", "-y", self.key], check=True, capture_output=True, text=True).stdout.strip()
        plain = os.path.join(self.tmp, "u.yml")
        with open(plain, "w") as f:
            f.write("users: {}\n")
        enc = json.loads(subprocess.run(
            ["sops", "--encrypt", "--age", pub, "--input-type", "binary", "--output-type", "binary", plain],
            check=True, capture_output=True,
        ).stdout)
        enc["data"] = enc["data"][:-6] + "AAAA" + enc["data"][-6:]
        path = os.path.join(self.repo, "secrets", "apps", "authelia", "config", "users_database.yml.sops")
        os.makedirs(os.path.dirname(path))
        os.makedirs(os.path.join(self.repo, "apps", "authelia", "config"))
        with open(path, "w") as f:
            json.dump(enc, f)
        argv = ["--repo", self.repo, "--sops", shutil.which("sops"), "--key", self.key, "--owner", ME,
                "--state-dir", os.path.join(self.tmp, "state")]
        self.assertEqual(render.main(argv), 1)
        self.assertFalse(self.exists("apps/authelia/config/users_database.yml"))

    def test_a_file_encrypted_to_another_key_fails_cleanly(self):
        other = os.path.join(self.tmp, "other.txt")
        subprocess.run(["age-keygen", "-o", other], check=True, capture_output=True)
        subprocess.run(["age-keygen", "-o", self.key + ".real"], check=True, capture_output=True)
        os.replace(self.key + ".real", self.key)
        pub = subprocess.run(["age-keygen", "-y", other], check=True, capture_output=True, text=True).stdout.strip()
        plain = os.path.join(self.tmp, "plain.env")
        with open(plain, "w") as f:
            f.write("A=1\n")
        enc = subprocess.run(
            ["sops", "--encrypt", "--age", pub, "--input-type", "dotenv", "--output-type", "dotenv", plain],
            check=True, capture_output=True,
        ).stdout
        path = os.path.join(self.repo, "secrets", ".env.sops")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(enc)
        argv = ["--repo", self.repo, "--sops", shutil.which("sops"), "--key", self.key, "--owner", ME]
        self.assertEqual(render.main(argv), 1)
        self.assertFalse(self.exists(".env"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
