#!/usr/bin/env python3
"""scripts/host-tools.py refuses a pin its publisher did not sign.

    python3 scripts/tests/test_host_tools.py              the offline cases
    python3 scripts/tests/test_host_tools.py --publisher  the publishers' real
        signatures as well, with a checksum, a signed file or a signature
        changed in turn (needs the network, gpg, docker and go)
"""
import bz2
import functools
import hashlib
import importlib.util
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("host_tools", ROOT / "scripts/host-tools.py")
ht = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ht)
TEXT = (ROOT / ht.PINS).read_text()
PINS = ht.parse(TEXT)
PUBLISHER = "--publisher" in sys.argv
get = functools.lru_cache(maxsize=None)(ht.fetch)


def flipped(sha):
    return ("0" if sha[0] != "0" else "1") + sha[1:]


def with_wrong_checksum(tool, arch):
    pins = dict(PINS[tool])
    pins[arch] = (pins[arch][0], flipped(pins[arch][1]))
    return pins


class PinsFile(unittest.TestCase):
    def refused(self, text, why):
        with self.assertRaisesRegex(ht.Refused, why):
            ht.parse(text)

    def test_two_architectures_at_different_versions(self):
        self.refused(TEXT.replace("arm64: {version: v0", "arm64: {version: v9", 1), "different versions")

    def test_a_missing_architecture_or_tool(self):
        lines = TEXT.splitlines()
        self.refused("\n".join(l for l in lines if "arm64" not in l or "age" not in l), "must pin age")
        self.refused(TEXT[:TEXT.index("age:\n")], "must pin age")

    def test_anything_that_is_not_a_pin(self):
        self.refused(TEXT + "deploy_restricted_mode: false\n", "not a release pin")
        self.refused(TEXT.replace("v0.20.0", "../../x", 1), "not a release pin")
        self.refused(TEXT.replace("# restic/restic", "# someone/restic", 1), "not a release pin")
        # The whole line has to match, and not only how it starts.
        self.refused(TEXT.replace("# restic/restic", "# restic/restic x", 1), "not a release pin")
        self.refused(TEXT.replace("v0.20.0,", "v0.20.0/../.., ", 1), "not a release pin")

    def test_renovate_reads_every_line(self):
        import runpy
        import json
        strip = runpy.run_path(str(ROOT / "scripts/server/presets.py"))["strip_json5"]
        config = json.loads(strip((ROOT / "renovate.json5").read_text()))
        manager, = [m for m in config["customManagers"]
                    if m.get("datasourceTemplate") == "github-release-attachments"]
        pattern = manager["matchStrings"][0].replace("(?<", "(?P<")
        found = [(m["depName"], m["currentValue"], m["currentDigest"]) for m in re.finditer(pattern, TEXT)]
        self.assertEqual(found, [(ht.REPOS[t], *PINS[t][a]) for t in ht.REPOS for a in ht.ARCHES])


class Rules(unittest.TestCase):
    """What each check asks for, without the network."""

    def test_no_tool_goes_back_a_version(self):
        ht.refuse_older(PINS, PINS)
        for tool in ht.REPOS:
            version = PINS[tool]["amd64"][0]
            major, minor, patch = (int(n) for n in version[1:].split("."))
            for now, base, ok in ((version, f"v{major}.{minor}.{patch + 1}", False),
                                  (version, f"v{major}.{minor + 1}.0", False), (version, f"v{major + 1}.0.0", False),
                                  (f"v{major}.{minor}.10", f"v{major}.{minor}.9", True),
                                  (f"v{major}.{minor}.9", f"v{major}.{minor}.10", False)):
                def at(v):
                    return {**PINS, tool: {a: (v, PINS[tool][a][1]) for a in ht.ARCHES}}
                with self.subTest(tool=tool, now=now, base=base):
                    if ok:
                        ht.refuse_older(at(now), at(base))
                    else:
                        with self.assertRaisesRegex(ht.Refused, "would go back"):
                            ht.refuse_older(at(now), at(base))

    def test_check_with_pins_refuses_an_older_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            pins = pathlib.Path(tmp) / "pins.yml"
            pins.write_text(TEXT.replace(PINS["age"]["amd64"][0], "v1.0.0"))
            with self.assertRaisesRegex(ht.Refused, "age would go back"):
                ht.main(["check", "--pins", str(pins)])

    def test_only_a_good_signature_by_the_maintainer(self):
        good = "[GNUPG:] GOODSIG 91A6868BD3F7A907 x"
        valid = f"[GNUPG:] VALIDSIG AAAA 2026 {ht.RESTIC_SIGNER}"
        ht.judge_signature(f"{good}\n{valid}\n")
        for name, status in {
                "expired key": f"[GNUPG:] EXPKEYSIG 91A6 x\n{valid}", "revoked key": f"[GNUPG:] REVKEYSIG 91A6 x\n{valid}",
                "revoked, and called good": f"[GNUPG:] KEYREVOKED\n{good}\n{valid}",
                "expired signature": f"[GNUPG:] EXPSIG 91A6 x\n{valid}", "no verdict": valid,
                "two signatures": f"{good}\n{valid}\n{good}\n{valid}", "no signer": good,
                "another signer": f"{good}\n[GNUPG:] VALIDSIG AAAA 2026 {'B' * 40}"}.items():
            with self.subTest(name), self.assertRaises(ht.Refused):
                ht.judge_signature(status)

    def test_sops_must_be_signed_by_its_own_release_workflow_for_this_tag(self):
        seen = []
        saved, ht.verify = ht.verify, lambda argv, what, **kw: seen.append(argv) or ""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ht.signed_sops("v9.8.7", lambda url: b"x", pathlib.Path(tmp))
        finally:
            ht.verify = saved
        argv, = seen
        self.assertEqual(argv[argv.index("verify-blob"):], [
            "verify-blob", "/work/sums", "--bundle", "/work/bundle",
            "--certificate-identity",
            "https://github.com/getsops/sops/.github/workflows/release.yml@refs/tags/v9.8.7",
            "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com"])


class Install(unittest.TestCase):
    def test_a_wrong_checksum_leaves_nothing_behind(self):
        data = bz2.compress(b"not restic")
        for sha, good in ((hashlib.sha256(data).hexdigest(), True), ("0" * 64, False)):
            with tempfile.TemporaryDirectory() as tmp:
                dest = pathlib.Path(tmp) / "bin"
                pins = {a: ("v0.0.1", sha) for a in ht.ARCHES}
                if good:
                    ht.install("restic", pins, dest, lambda url: data)
                    self.assertEqual((dest / "restic").read_bytes(), b"not restic")
                else:
                    with self.assertRaisesRegex(ht.Refused, "not the pinned"):
                        ht.install("restic", pins, dest, lambda url: data)
                    self.assertFalse(dest.exists())

    def test_the_download_retries_and_is_bounded(self):
        source = (ROOT / "scripts/host-tools.py").read_text()
        for flag in ("--retry", "--retry-connrefused", "--retry-max-time", "--max-time"):
            self.assertIn(f'"{flag}"', source)


class Previous(unittest.TestCase):
    """The previous version is the last different one in the file's history."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, ht.ROOT = ht.ROOT, pathlib.Path(self.tmp.name)
        self.addCleanup(setattr, ht, "ROOT", self.root)
        (ht.ROOT / "pins").mkdir()
        subprocess.run(["git", "init", "-q", str(ht.ROOT)], check=True)

    def commit(self, text):
        (ht.ROOT / ht.PINS).write_text(text)
        ht.git("add", ".")
        ht.git("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false",
               "commit", "-qm", "pins")

    def test_history(self):
        self.commit(TEXT)
        self.assertEqual(ht.previous("restic"), ht.FIRST_PREVIOUS["restic"])
        version = PINS["restic"]["amd64"][0]
        self.commit(TEXT.replace(version, "v0.99.0"))
        self.commit(TEXT.replace(version, "v0.99.0") + "# a comment\n")
        self.assertEqual(ht.previous("restic")["amd64"][0], version)
        self.assertEqual(ht.previous("sops"), ht.FIRST_PREVIOUS["sops"])

    def test_a_shallow_clone_is_refused(self):
        self.commit(TEXT.replace(PINS["restic"]["amd64"][0], "v0.0.1"))
        self.commit(TEXT)
        with tempfile.TemporaryDirectory() as tmp:
            clone = pathlib.Path(tmp) / "clone"
            subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{ht.ROOT}", str(clone)], check=True)
            full, ht.ROOT = ht.ROOT, clone
            try:
                with self.assertRaisesRegex(ht.Refused, "fetch-depth: 0"):
                    ht.previous("restic")
            finally:
                ht.ROOT = full


@unittest.skipUnless(PUBLISHER, "needs --publisher")
class Publisher(unittest.TestCase):
    def test_a_genuine_older_release_under_a_newer_name_is_refused(self):
        """Every file and signature is real, and only the names are changed."""
        for tool in ht.REPOS:
            old, new = ht.FIRST_PREVIOUS[tool], "v99.0.0"
            was = old["amd64"][0]
            pins = {a: (new, old[a][1]) for a in ht.ARCHES}
            with self.subTest(tool=tool), self.assertRaisesRegex(ht.Refused, "do(es)? not (list|verify)|built as"):
                ht.check_tool(tool, pins, lambda url: get(url.replace(new, was).replace(new[1:], was[1:])))

    def test_genuine_files_for_the_other_architecture_are_refused(self):
        def swapped(url):
            head, _, name = url.rpartition("/")
            return get(head + "/" + (name.replace("amd64", "@").replace("arm64", "amd64").replace("@", "arm64")))
        for tool in ht.REPOS:
            pins = {a: PINS[tool][b] for a, b in zip(ht.ARCHES, reversed(ht.ARCHES))}
            with self.subTest(tool=tool), self.assertRaisesRegex(ht.Refused, "publisher signed|built as"):
                ht.check_tool(tool, pins, swapped)

    def test_an_expired_or_revoked_key_is_refused(self):
        """gpg exits 0 for both. The keys are made here."""
        for kind in ("current", "expired", "revoked"):
            # A short path, because gpg's agent has a socket in it.
            tmp = tempfile.mkdtemp(dir="/tmp")
            self.addCleanup(shutil.rmtree, tmp, True)
            self.addCleanup(subprocess.run, ["gpgconf", "--homedir", tmp, "--kill", "all"], capture_output=True)
            # "!" stops the clock. Without it each gpg starts at this second and
            # runs on, so a key made a second later is in the next one's future.
            then = ["--faked-system-time", "20250101T000000!"]
            gpg = ["gpg", "--homedir", tmp, "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", ""]

            def run(*args, **kw):
                return subprocess.run([*gpg, *args], check=True, capture_output=True, **kw).stdout
            run(*then, "--quick-generate-key", "k@example.org", "ed25519", "sign", "1d" if kind == "expired" else "never")
            signature = run(*then, "--armor", "--detach-sign", input=b"sums")
            signer, = [line.split(":")[9] for line in run("--list-keys", "--with-colons").decode().splitlines()
                       if line.startswith("fpr:")]
            if kind == "revoked":
                revoke = (pathlib.Path(tmp) / "openpgp-revocs.d" / f"{signer}.rev").read_text().replace(":-----", "-----")
                run("--import", input=revoke.encode())
            keys = pathlib.Path(tmp) / "keys"
            keys.mkdir()
            (keys / "restic.asc").write_bytes(run("--armor", "--export"))
            saved = ht.KEYS, ht.RESTIC_SIGNER
            ht.KEYS, ht.RESTIC_SIGNER = keys, signer
            try:
                with self.subTest(kind), tempfile.TemporaryDirectory() as work:
                    def check():
                        return ht.signed_restic("v1.0.0", lambda url: signature if url.endswith(".asc") else b"sums",
                                                pathlib.Path(work))
                    if kind == "current":
                        self.assertEqual(check(), b"sums")
                    else:
                        with self.assertRaisesRegex(ht.Refused, "EXPKEYSIG|REVKEYSIG"):
                            check()
            finally:
                ht.KEYS, ht.RESTIC_SIGNER = saved

    def test_a_wrong_checksum_is_refused(self):
        for tool in ht.REPOS:
            for arch in ht.ARCHES:
                with self.subTest(tool=tool, arch=arch):
                    ht.check_tool(tool, PINS[tool], get)
                    with self.assertRaisesRegex(ht.Refused, "publisher signed|does not verify"):
                        ht.check_tool(tool, with_wrong_checksum(tool, arch), get)

    def test_a_changed_signature_is_refused(self):
        def other_release(url):
            """A real signature, by the right key, for another release."""
            for tool, suffix in (("restic", "SHA256SUMS.asc"), ("sops", ".sigstore.json"), ("age", ".proof")):
                if url.endswith(suffix):
                    new, old = PINS[tool]["amd64"][0], ht.FIRST_PREVIOUS[tool]["amd64"][0]
                    return get(url.replace(new, old).replace(new[1:], old[1:]))
            return get(url)
        for tool in ht.REPOS:
            with self.subTest(tool=tool), self.assertRaisesRegex(ht.Refused, "does not verify"):
                ht.check_tool(tool, PINS[tool], other_release)

    def test_a_release_whose_checksums_were_swapped_is_refused(self):
        """The file and the pin agree, but the publisher did not sign the list."""
        for tool, suffix in (("restic", "SHA256SUMS"), ("sops", ".checksums.txt")):
            sha = PINS[tool]["amd64"][1]

            def swapped(url):
                data = get(url)
                return data.replace(sha.encode(), flipped(sha).encode()) if url.endswith(suffix) else data
            with self.subTest(tool=tool), self.assertRaisesRegex(ht.Refused, "does not verify"):
                ht.check_tool(tool, with_wrong_checksum(tool, "amd64"), swapped)

    def test_a_signature_by_another_key_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = pathlib.Path(tmp)
            gpg = ["gpg", "--homedir", tmp, "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", ""]
            keys.chmod(0o700)
            subprocess.run([*gpg, "--quick-generate-key", "impostor@example.org", "ed25519", "sign", "never"],
                           check=True, capture_output=True)
            sums = get(ht.release_url("restic", PINS["restic"]["amd64"][0], "SHA256SUMS"))
            forged = subprocess.run([*gpg, "--armor", "--detach-sign"], input=sums, check=True,
                                    capture_output=True).stdout
            impostor = subprocess.run([*gpg, "--armor", "--export"], check=True, capture_output=True).stdout
            subprocess.run(["gpgconf", "--homedir", tmp, "--kill", "all"], capture_output=True)

            def answer(url):
                return forged if url.endswith(".asc") else get(url)
            with self.assertRaisesRegex(ht.Refused, "does not verify"):
                ht.check_tool("restic", PINS["restic"], answer)
            # Even a key that found its way into pins/keys must be the maintainer's.
            (keys / "restic.asc").write_bytes(impostor)
            saved, ht.KEYS = ht.KEYS, keys
            try:
                with self.assertRaisesRegex(ht.Refused, "is signed by"):
                    ht.check_tool("restic", PINS["restic"], answer)
            finally:
                ht.KEYS = saved


if __name__ == "__main__":
    unittest.main(argv=[a for a in sys.argv if a != "--publisher"])
