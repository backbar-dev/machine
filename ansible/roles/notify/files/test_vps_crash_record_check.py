#!/usr/bin/env python3
"""Tests for vps-crash-record-check: the store that the kernel registered.
Run: python3 ansible/roles/notify/files/test_vps_crash_record_check.py

The kernel's parameters, its log and vps-notify are stand-ins, so the tests
need neither root nor Linux.
"""
import os
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vps-crash-record-check")
CMDLINE = "Command line: quiet memmap=1M$0x7fe00000 pstore.kmsg_bytes=1048576\n"
RAMOOPS = "pstore: Registered ramoops as persistent store backend\nramoops: using 0x100000@0x7fe00000, ecc: 0\n"
EFI = ("pstore: Registered efi_pstore as persistent store backend\n"
       "pstore: backend 'efi_pstore' already in use: ignoring 'ramoops'\n"
       "ramoops: registering with pstore failed\n")
NONE = "ramoops: registering with pstore failed\n"


class CrashRecordCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for d in ("bin", "state", "archive", "pstore", "ramoops"):
            os.mkdir(self.path(d))
        # journalctl -g PATTERN: the lines of the log that match.
        self.write("bin/journalctl", '#!/bin/bash\nwhile [ "$1" != -g ]; do shift; done\n'
                   f'grep -iE "$2" "{self.path("log")}" | sed "s/^/Dec 25 10:00:00 box kernel: /"\n')
        self.write("bin/vps-notify", f'#!/bin/bash\nprintf "%s\\n" "$@" >> "{self.path("sent")}"\n')
        self.write("conf", "CRASH_RECORD_MEM_ADDRESS=0x7fe00000\nCRASH_RECORD_MEM_SIZE=0x100000\n")
        self.write("state/reboot-required", "")

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(self.path(name), 0o755)

    def boot(self, backend, log, address=0x7FE00000):
        """One boot of the server; returns what was sent to the phone."""
        self.write("backend", backend + "\n")
        self.write("log", CMDLINE + log)
        self.write("ramoops/mem_address", f"{address}\n")
        self.write("sent", "")
        subprocess.run(["bash", SCRIPT, "boot"], check=True, env={
            "PATH": self.path("bin") + ":" + os.environ["PATH"],
            "VPS_CRASH_RECORD_CONF": self.path("conf"), "VPS_CRASH_RECORD_STATE_DIR": self.path("state"),
            "VPS_CRASH_RECORD_ARCHIVE": self.path("archive"), "VPS_CRASH_RECORD_PSTORE": self.path("pstore"),
            "VPS_CRASH_RECORD_BACKEND": self.path("backend"), "VPS_CRASH_RECORD_RAMOOPS": self.path("ramoops")})
        with open(self.path("sent"), encoding="utf-8") as f:
            sent = f.read()
        self.assertNotIn("Command line:", sent)
        return sent

    def waits_for_reboot(self):
        return os.path.exists(self.path("state/reboot-required"))

    def test_ramoops_is_registered(self):
        sent = self.boot("ramoops", RAMOOPS)
        self.assertIn("Crash record active\nThe kernel has registered ramoops, which keeps", sent)
        self.assertFalse(self.waits_for_reboot())
        self.assertIn("Crash record survives a reboot", self.boot("ramoops", RAMOOPS + "ramoops: found existing empty buffer\n"))
        self.assertEqual(self.boot("ramoops", RAMOOPS), "")

    def test_another_store_came_first(self):
        sent = self.boot("efi_pstore", EFI)
        self.assertIn("Crash record active\nThe kernel has registered efi_pstore as the store", sent)
        self.assertIn("does not use ramoops and the reserved RAM", sent)
        self.assertFalse(self.waits_for_reboot())
        self.assertEqual(self.boot("efi_pstore", EFI), "")  # said once
        self.assertIn("registered erst as the store", self.boot("erst", EFI.replace("efi_pstore", "erst")))

    def test_a_server_that_was_told_of_ramoops_wrongly_is_told_again(self):
        os.remove(self.path("state/reboot-required"))
        self.write("state/active-last-boot", "")
        self.assertIn("registered efi_pstore as the store", self.boot("efi_pstore", EFI))
        self.assertFalse(os.path.exists(self.path("state/active-last-boot")))

    def test_no_store_is_registered(self):
        # The second name was asked for on the command line and then refused.
        for backend in ("(null)", "ramoops", ""):
            with self.subTest(backend=backend):
                sent = self.boot(backend, NONE)
                self.assertIn("Crash record not active after boot\nThe kernel has registered no store for its crash record, "
                              "so a panic leaves no record.", sent)
                self.assertNotIn("Crash record active", sent)
                self.assertTrue(self.waits_for_reboot())

    def test_ramoops_at_another_address(self):
        sent = self.boot("ramoops", RAMOOPS, address=0x1000000)
        self.assertIn("registered ramoops at another address than the reserved one", sent)
        self.assertNotIn("Crash record active", sent)


if __name__ == "__main__":
    unittest.main()
