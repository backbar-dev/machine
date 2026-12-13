#!/usr/bin/env python3
"""Tests for docker/check-caddy-pool.py, the connection-reuse lint.

    python3 docker/tests/test_check_caddy_pool.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LINT = os.path.join(HERE, "..", "check-caddy-pool.py")
REPO = os.path.join(HERE, "..", "..")

SITE = "app.example.org {\n\treverse_proxy app:8080 {\n%s\t}\n}\n"
TRANSPORT = "\t\ttransport http {\n%s\t\t}\n"


def site(*lines):
    return SITE % TRANSPORT % "".join("\t\t\t%s\n" % l for l in lines)


def run(text, name="apps.caddy"):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, name)
        with open(p, "w") as f:
            f.write(text)
        r = subprocess.run([sys.executable, "-I", LINT, p], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr


class Lint(unittest.TestCase):
    def refuses(self, text, rule):
        code, out = run(text)
        self.assertEqual(code, 1, out)
        self.assertIn(f": {rule}:", out)
        self.assertIn("pool-exception " + rule, out)  # the message says how to declare it

    def passes(self, text):
        code, out = run(text)
        self.assertEqual(code, 0, out)
        return out

    def test_defaults_pass(self):
        self.passes(SITE % "")
        self.passes(site("keepalive 2m", "keepalive_idle_conns_per_host 32", "keepalive_idle_conns 0", "versions 1.1 2"))
        self.passes(site("keepalive_idle_conns_per_host 512"))

    def test_keepalive_off(self):
        self.refuses(site("keepalive off"), "keepalive-off")
        self.refuses(site("keepalive 0"), "keepalive-off")

    def test_keepalive_short(self):
        self.refuses(site("keepalive 5s"), "keepalive-short")
        self.refuses(site("keepalive 500ms"), "keepalive-short")
        self.passes(site("keepalive 30s"))

    def test_pool_below_floor(self):
        self.refuses(site("keepalive_idle_conns_per_host 8"), "pool-idle-per-host")
        self.refuses(site("keepalive_idle_conns 16"), "pool-idle-total")
        self.refuses(site("max_conns_per_host 4"), "pool-max-conns")
        self.passes(site("max_conns_per_host 0"))

    def test_pool_setting_outside_a_transport_is_not_read(self):
        # Caddy would refuse it; this lint reads only what a transport block sets.
        self.passes("app.example.org {\n\treverse_proxy app:8080 {\n\t\tkeepalive off\n\t}\n}\n")

    def test_http_1_0(self):
        self.refuses(site("versions 1.0"), "http-1.0")

    def test_connection_close(self):
        self.refuses("app.example.org {\n\theader Connection close\n\treverse_proxy app:8080\n}\n", "connection-close")
        self.refuses("app.example.org {\n\treverse_proxy app:8080 {\n\t\theader_up Connection \"close\"\n\t}\n}\n", "connection-close")
        self.refuses("app.example.org {\n\theader +Connection close\n}\n", "connection-close")
        self.passes("app.example.org {\n\theader Connection keep-alive\n}\n")

    def test_client_side(self):
        g = "{\n\tservers {\n%s\t}\n}\n"
        self.refuses(g % "\t\ttimeouts {\n\t\t\tidle 5s\n\t\t}\n", "client-idle-short")
        self.passes(g % "\t\ttimeouts {\n\t\t\tidle 5m\n\t\t}\n")
        self.refuses(g % "\t\tprotocols h1\n", "no-http2")
        self.passes(g % "\t\tprotocols h1 h2 h3\n")

    def test_tls_resumption(self):
        self.refuses("{\n\tsession_tickets {\n\t\tdisabled\n\t}\n}\n", "tls-resumption")

    def test_comments_and_placeholders_do_not_trip_it(self):
        self.passes("# keepalive off\napp.{$DOMAIN} {\n\theader X-Note \"a # keepalive off\"\n\treverse_proxy {vars.scaffold_gateway}\n}\n")

    def test_exception_with_a_reason_is_accepted_for_the_next_line_only(self):
        text = site("# scaffold-lint: pool-exception pool-idle-per-host -- a single-user tool that never has two requests in flight", "keepalive_idle_conns_per_host 4")
        out = self.passes(text)
        self.assertIn("pool-idle-per-host is declared an exception", out)
        # a second offending line is not covered
        text = site("# scaffold-lint: pool-exception pool-idle-per-host -- one user", "keepalive_idle_conns_per_host 4", "keepalive_idle_conns_per_host 2")
        self.refuses(text, "pool-idle-per-host")

    def test_exception_is_per_rule(self):
        text = site("# scaffold-lint: pool-exception keepalive-short -- the app closes idle connections at 10s", "keepalive_idle_conns_per_host 4")
        code, out = run(text)
        self.assertEqual(code, 1, out)
        self.assertIn("pool-idle-per-host", out)
        self.assertIn("excuses nothing", out)

    def test_exception_without_reason_or_rule(self):
        for bad in ("pool-exception pool-idle-per-host", "pool-exception pool-idle-per-host --"):
            code, out = run(site("# scaffold-lint: " + bad, "keepalive_idle_conns_per_host 4"))
            self.assertEqual(code, 1, out)
            self.assertIn("gives no reason", out)
            self.assertIn("pool-idle-per-host: the idle", out)  # and the setting is still refused
        code, out = run(site("# scaffold-lint: pool-exception nonsense -- why", "keepalive_idle_conns_per_host 4"))
        self.assertIn("is not a rule", out)

    def test_stale_exception_is_an_error(self):
        code, out = run(site("# scaffold-lint: pool-exception keepalive-off -- once needed", "keepalive 2m"))
        self.assertEqual(code, 1, out)
        self.assertIn("excuses nothing", out)

    def test_run_caddy_global_block_is_read(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "run-caddy.sh")
            with open(p, "w") as f:
                f.write("#!/bin/sh\n{\n  printf '{\\n'\n  printf '\\tservers {\\n'\n  printf '\\t\\tprotocols h1\\n'\n  printf '\\t}\\n'\n  printf '}\\n'\n}\n")
            r = subprocess.run([sys.executable, "-I", LINT, p], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("no-http2", r.stderr)


class Shipped(unittest.TestCase):
    """What the scaffold ships, and the production server shapes, are in the supported shape."""

    def lint_root(self, root):
        r = subprocess.run([sys.executable, "-I", LINT, root], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, root + "\n" + r.stdout + r.stderr)
        return r.stdout

    def test_scaffold_itself(self):
        self.assertIn("supported shape", self.lint_root(REPO))

    def test_every_server_shape(self):
        shapes = os.path.join(HERE, "fixtures", "server-shapes")
        for name in sorted(os.listdir(shapes)):
            self.lint_root(os.path.join(shapes, name))


if __name__ == "__main__":
    unittest.main()
