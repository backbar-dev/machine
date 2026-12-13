#!/usr/bin/env python3
"""The authenticated recovery probe passes its cookie only on curl's standard input."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class Recovery(unittest.TestCase):
    def test_cookie_is_absent_from_argv_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tokens = root / "tokens"
            # The stub accepts this public marker as its entire session fixture.
            public_marker = "recovery-probe-test-marker"
            with os.fdopen(os.open(tokens, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fixture:
                fixture.write(public_marker + "\n")
            curl = root / "curl"
            curl.write_text("""#!/bin/sh
printf '%s\\n' "$@" >argv
IFS= read -r header
[ "$header" = "Cookie: vps_auth_session=$(head -1 tokens)" ] || exit 1
printf '200 0.019'
""")
            for name, script in (("date", "echo 100.000"), ("sleep", ":")):
                (root / name).write_text("#!/bin/sh\n" + script + "\n")
            for cmd in (curl, root / "date", root / "sleep"):
                cmd.chmod(0o755)
            result = subprocess.run(
                ["bash", "-x", str(ROOT / "scripts/benchmark-512mb/recover.sh"), "192.0.2.1", str(tokens), "1"],
                cwd=root, env={**os.environ, "PATH": str(root) + ":" + os.environ["PATH"]},
                text=True, capture_output=True, check=True,
            )
            self.assertEqual(result.stdout.strip(), "0 200 19")
            argv = (root / "argv").read_text()
            self.assertIn("-H\n@-\n", argv)
            self.assertNotIn(public_marker, argv + result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
