#!/usr/bin/env python3
"""Adversarial tests for the image handover (handover.yaml) in register-app.py.

Written from docs/adding-an-existing-image.md alone, before the YAML path
existed. Each refusal test asserts exit status 1 (or 2 for a file that
cannot be read as YAML at all) and that nothing anywhere in the temporary
tree changed. Tests whose refusal the doc does not settle are in the
Ambiguous class, each with the assumption it makes.

Run: python3 scripts/tests/test_register_app_image_adversarial.py
"""
import contextlib
import shutil
import copy
import importlib.util
import io
import os
import re
import signal
import tempfile
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("register_app", HERE.parent / "server" / "register-app.py")
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)

APP = "uptime-kuma"
DIGEST = "431fee3be822b04861cf0e35daf4beef6b7cb37391c5f26c3ad6e12ce280fe18"
IMAGE = f"louislam/uptime-kuma:1.23.16@sha256:{DIGEST}"

# The example from the doc, verbatim.
DOC_YAML = """\
handover: 1
app: uptime-kuma
label: Uptime Kuma
repository: https://github.com/louislam/uptime-kuma
image: louislam/uptime-kuma:1.23.16@sha256:431fee3be822b04861cf0e35daf4beef6b7cb37391c5f26c3ad6e12ce280fe18
host: status.{$DOMAIN}
port: 3001
user: "10050:10050"
# The image's entrypoint chowns /app/data and then drops to PUID with
# setpriv, and neither works without root. dumb-init alone starts the app.
entrypoint: [/usr/bin/dumb-init, --]
command: [node, server/server.js]
health:
  test: [CMD, extra/healthcheck]
  start_period: 180s
writable:
  - path: /app/data
    as: data
    volume: data
  - path: /tmp
    as: tmpfs
    size: 64m
memory: 256m
pids: 128
data_class: none
migration: incompatible
guard:
  site: user
  paths:
    - match: /api/push/*
      public: monitors post their heartbeat with a token in the address
    - match: /status/* /api/status-page/* /assets/* /upload/* /icon.svg /favicon.ico
      public: the public status pages and the files they load
roles:
  user: the on-call team
outbound:
  any: true
  reason: the monitors check outside hosts the owner adds at any time
environment:
  UPTIME_KUMA_DISABLE_FRAME_SAMEORIGIN: "false"
settings:
  required: []
  optional: []
accounts: []
notes:
  - The first person to open the site creates the Uptime Kuma administrator account.
"""
BASE = yaml.safe_load(DOC_YAML)

REQUIRED = ["handover", "app", "label", "image", "host", "port", "user", "health", "memory", "pids",
            "data_class", "migration", "guard", "roles", "outbound", "settings", "accounts"]
OPTIONAL = ["repository", "entrypoint", "command", "writable", "tier", "environment", "notes"]
EXPECTED_FILES = [".env.example", "accounts.yaml", "backup.env.example", "docker-compose.yml", f"{APP}.caddy"]

# Payloads aimed at the generated compose file and Caddyfile. Each carries
# INJECTED so a successful injection can be spotted.
PAYLOADS = [
    "a\nINJECTED: true",
    "a\n    privileged: true\n    INJECTED: 1",
    "a\n}\nINJECTED.example {\n\trespond INJECTED\n}\n# ",
    "a { INJECTED }",
    "a # INJECTED",
    'a"INJECTED',
    "a'INJECTED",
    "${INJECTED}",
    "$INJECTED",
    "`INJECTED`",
    "a\r\nINJECTED: 1",
    "a INJECTED",
    "a\x85INJECTED",
    "a\x00INJECTED",
    "a\x1b[2JINJECTED",
]

# Fields of the generated compose service that would hand the host away.
FORBIDDEN_SERVICE_KEYS = {"ports", "privileged", "devices", "pid", "ipc", "userns_mode", "volumes_from",
                          "extra_hosts", "sysctls", "expose", "links", "external_links"}


def tree(base):
    """Every path under base with its content, without following links."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            rel = os.path.relpath(p, base)
            if os.path.islink(p):
                out[rel] = ("link", os.readlink(p))
            elif os.path.isdir(p):
                out[rel] = ("dir",)
            else:
                with open(p, "rb") as f:
                    out[rel] = ("file", f.read())
    return out


class _Timeout(Exception):
    pass


def _alarm(signum, frame):
    raise _Timeout()


class Harness(unittest.TestCase):
    TIMEOUT = 30

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.top = Path(self.tmp.name)
        self.root = self.top / "repo"
        (self.root / "apps").mkdir(parents=True)
        (self.root / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")
        self.outside = self.top / "outside"
        self.outside.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def h(self):
        return copy.deepcopy(BASE)

    def run_with(self, h, *args, name="handover.yaml", timeout=None):
        """Write the handover, run the script, and return (code, out, err, before, after)."""
        path = self.top / name
        if isinstance(h, (bytes, bytearray)):
            path.write_bytes(h)
        elif isinstance(h, str):
            path.write_text(h)
        else:
            path.write_text(yaml.safe_dump(h, sort_keys=False, allow_unicode=False))
        before = tree(self.top)
        out, err = io.StringIO(), io.StringIO()
        old = signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(timeout or self.TIMEOUT)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = ra.main([str(path), "--root", str(self.root), *args])
                except SystemExit as e:
                    code = e.code if isinstance(e.code, int) else 1
        except _Timeout:
            self.fail("register-app did not finish in time")
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        return code, out.getvalue(), err.getvalue(), before, tree(self.top)

    def refused(self, h, *args, want=None, codes=(1,)):
        code, out, err, before, after = self.run_with(h, *args)
        self.assertIn(code, codes, f"expected refusal, got {code}\nstdout: {out}\nstderr: {err}")
        if code == 1:
            self.assertIn("register-app: refused:", err)
        if want:
            self.assertIn(want, err)
        self.assertEqual(before, after, "a refused handover changed files")
        return err

    def accepted(self, h, *args):
        code, out, err, before, after = self.run_with(h, *args)
        self.assertEqual(code, 0, f"stdout: {out}\nstderr: {err}")
        return out, before, after

    def edit(self, f):
        h = self.h()
        f(h)
        return h

    def text_edit(self, old, new):
        self.assertIn(old, DOC_YAML)
        return DOC_YAML.replace(old, new, 1)

    # Reading what was written.

    def appdir(self):
        return self.root / "apps" / APP

    def compose(self):
        return yaml.safe_load((self.appdir() / "docker-compose.yml").read_text())

    def caddy(self):
        return (self.appdir() / f"{APP}.caddy").read_text()

    def assert_caddy_sound(self, text):
        self.assertEqual(text.count("{"), text.count("}"), "unbalanced braces in the snippet")
        # Caddy ends a line only at \n (a \r is treated as one too, to be safe).
        for line in re.split(r"\r\n|\r|\n", text):
            s = line.strip(" \t")
            if s.startswith("#"):
                self.assertNotIn("{", s, f"brace in a comment: {line!r}")
                self.assertNotIn("}", s, f"brace in a comment: {line!r}")
            elif s:
                self.assertNotIn("INJECTED", s.split()[0], f"injected directive: {line!r}")

    def assert_contained(self, h, user="10050:10050"):
        """Either refused with nothing written, or written with the injection inert."""
        code, out, err, before, after = self.run_with(h)
        if code != 0:
            self.assertEqual(code, 1, err)
            self.assertIn("register-app: refused:", err)
            self.assertEqual(before, after, "a refused handover changed files")
            return
        prefix = os.path.join("repo", "apps", APP)
        changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        for k in changed:
            self.assertTrue(k == prefix or k.startswith(prefix + os.sep), f"wrote outside apps/{APP}/: {k}")
        self.assertLessEqual({p.name for p in self.appdir().iterdir()}, set(EXPECTED_FILES))
        c = self.compose()
        self.assertIsInstance(c, dict)
        for k in c:
            self.assertTrue(k in ("services", "volumes", "networks") or str(k).startswith("x-"), k)
        self.assertLessEqual(set(c["services"]), {APP, f"{APP}--init"})

        def keys(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    yield str(k)
                    yield from keys(v)
            elif isinstance(o, list):
                for v in o:
                    yield from keys(v)
        for k in keys(c):
            self.assertNotIn("INJECTED", k)
        self.assert_service_hardened(c, user)
        self.assert_caddy_sound(self.caddy())
        for line in (self.appdir() / ".env.example").read_text().splitlines():
            self.assertFalse(line.lstrip().startswith("INJECTED"), line)
        yaml.safe_load((self.appdir() / "accounts.yaml").read_text())

    def assert_service_hardened(self, c, user="10050:10050"):
        for name, s in c["services"].items():
            self.assertFalse(FORBIDDEN_SERVICE_KEYS & set(s), f"{name}: {FORBIDDEN_SERVICE_KEYS & set(s)}")
            self.assertIn(s.get("network_mode", "none" if name.endswith("-init") else None), (None, "none"))
            if name == APP:
                self.assertNotIn("cap_add", s)
            else:
                self.assertLessEqual(set(s.get("cap_add") or []), {"CHOWN", "DAC_OVERRIDE"})
            for v in s.get("volumes") or []:
                src = v.split(":")[0] if isinstance(v, str) else (v.get("source") or "")
                if isinstance(v, dict):
                    self.assertNotEqual(v.get("type"), "bind", v)
                self.assertFalse(src.startswith(("/", ".", "~", "$")), f"bind mount: {v}")
                self.assertNotIn("docker.sock", str(v))
        svc = c["services"][APP]
        self.assertIs(svc.get("read_only"), True)
        self.assertEqual(svc.get("user"), user)
        self.assertEqual(svc.get("cap_drop"), ["ALL"])
        self.assertIn("no-new-privileges:true", svc.get("security_opt") or [])


# ---------------------------------------------------------------------------


class Accepts(Harness):
    def test_doc_example_verbatim(self):
        self.accepted(DOC_YAML)
        self.assertEqual(sorted(p.name for p in self.appdir().iterdir()), EXPECTED_FILES)

    def test_doc_example_as_dumped_dict(self):
        self.accepted(self.h())

    def test_yml_extension_is_an_image_handover(self):
        code, out, err, _, _ = self.run_with(DOC_YAML, name="handover.yml")
        self.assertEqual(code, 0, err)

    def test_writes_only_inside_the_app_folder(self):
        _, before, after = self.accepted(self.h())
        prefix = os.path.join("repo", "apps", APP)
        for k in set(before) | set(after):
            if before.get(k) != after.get(k):
                self.assertTrue(k == prefix or k.startswith(prefix + os.sep), k)

    def test_compose_carries_the_cis_block(self):
        self.accepted(self.h())
        text = (self.appdir() / "docker-compose.yml").read_text()
        self.assertNotIn("privileged", text)
        self.assertNotIn("docker.sock", text)
        c = self.compose()
        self.assert_service_hardened(c)
        svc = c["services"][APP]
        self.assertEqual(svc["image"], IMAGE)
        self.assertTrue(svc.get("mem_limit"))
        self.assertTrue(svc.get("pids_limit"))
        self.assertEqual(svc["healthcheck"]["test"], ["CMD", "extra/healthcheck"])
        labels = svc.get("labels") or {}
        if isinstance(labels, list):
            labels = dict(l.split("=", 1) for l in labels)
        self.assertEqual(labels.get("vps-scaffold.deploy.migration"), "incompatible")
        self.assertIn("/tmp", str(svc.get("tmpfs")))
        self.assertIn("/app/data", str(svc.get("volumes")))
        self.assertEqual(svc.get("entrypoint"), ["/usr/bin/dumb-init", "--"])
        self.assertEqual(svc.get("command"), ["node", "server/server.js"])

    def test_init_service_is_narrow(self):
        self.accepted(self.h())
        c = self.compose()
        init = c["services"][f"{APP}--init"]
        self.assertIn("@sha256:", init["image"])
        self.assertEqual(init.get("network_mode"), "none")
        self.assertLessEqual(set(init.get("cap_add") or []), {"CHOWN", "DAC_OVERRIDE"})
        self.assertNotIn("privileged", init)

    def test_caddy_snippet(self):
        self.accepted(self.h())
        text = self.caddy()
        self.assert_caddy_sound(text)
        self.assertGreaterEqual(text.count("scaffold-lint: open-path"), 2)
        # scaffold-roles lists roles other than user; the fixture guards with user alone.
        for marker in ("scaffold-app-label", "scaffold-data", "scaffold-egress-open"):
            self.assertIn(marker, text)
        self.assertIn("status.{$DOMAIN}", text)

    def test_backup_env_names_the_data_volume(self):
        self.accepted(self.h())
        self.assertIn("BACKUP_PATHS", (self.appdir() / "backup.env.example").read_text())

    def test_no_data_volume_means_no_backup_file_and_no_init(self):
        h = self.h()
        h["writable"] = [{"path": "/tmp", "as": "tmpfs", "size": "64m"}]
        self.accepted(h)
        self.assertFalse((self.appdir() / "backup.env.example").exists())
        self.assertNotIn(f"{APP}--init", self.compose()["services"])

    def test_each_optional_field_may_be_left_out(self):
        for f in OPTIONAL:
            with self.subTest(field=f):
                h = self.h()
                h.pop(f, None)
                code, out, err, _, _ = self.run_with(h, "--check")
                self.assertEqual(code, 0, err)

    def test_dollar_in_entrypoint_and_command_reaches_the_container(self):
        h = self.h()
        h["entrypoint"] = ["sh", "-c", "exec node $HOME/x ${PORT}"]
        h["command"] = ["echo", "$$literal"]
        self.accepted(h)
        svc = self.compose()["services"][APP]
        # Compose turns $$ into $, so each $ must be doubled to reach the container as written.
        self.assertEqual(svc["entrypoint"], ["sh", "-c", "exec node $$HOME/x $${PORT}"])
        self.assertEqual(svc["command"], ["echo", "$$$$literal"])

    def test_domain_substitution_in_environment(self):
        h = self.h()
        h["environment"]["BASE_URL"] = "https://status.${DOMAIN}"
        self.accepted(h)
        env = self.compose()["services"][APP]["environment"]
        if isinstance(env, list):
            env = dict(e.split("=", 1) for e in env)
        self.assertEqual(env["BASE_URL"], "https://status.${DOMAIN}")

    def test_check_writes_nothing(self):
        code, out, err, before, after = self.run_with(self.h(), "--check")
        self.assertEqual(code, 0, err)
        self.assertEqual(before, after)

    def test_force_replaces_an_existing_folder(self):
        self.appdir().mkdir()
        (self.appdir() / "keep.txt").write_text("x")
        self.accepted(self.h(), "--force")
        self.assertTrue((self.appdir() / "keep.txt").exists())
        self.assertTrue((self.appdir() / "docker-compose.yml").exists())

    def test_missing_file_is_exit_2(self):
        code = ra.main([str(self.top / "nope.yaml"), "--root", str(self.root)])
        self.assertEqual(code, 2)


class YamlTricks(Harness):
    def test_custom_python_tags(self):
        for tag in ['!!python/object/apply:os.system ["touch PWNED"]',
                    '!!python/object/new:os.system ["touch PWNED"]',
                    '!!python/name:os.system',
                    '!!python/object:__main__.X {}']:
            with self.subTest(tag=tag):
                self.refused(self.text_edit("label: Uptime Kuma", f"label: {tag}"), codes=(1, 2))
                self.assertFalse(Path("PWNED").exists())
                self.assertFalse((self.top / "PWNED").exists())

    def test_unknown_local_tag(self):
        self.refused(self.text_edit("label: Uptime Kuma", "label: !evil Uptime Kuma"), codes=(1, 2))

    def test_billion_laughs(self):
        rows = ["  - &a [lol, lol, lol, lol, lol, lol, lol, lol, lol]"]
        for i in range(1, 10):
            prev, cur = chr(96 + i), chr(97 + i)
            rows.append(f"  - &{cur} [" + ", ".join([f"*{prev}"] * 9) + "]")
        text = self.text_edit(
            "notes:\n  - The first person to open the site creates the Uptime Kuma administrator account.\n",
            "notes:\n" + "\n".join(rows) + "\n")
        self.refused(text, codes=(1, 2))

    def test_alias_into_notes(self):
        text = self.text_edit("notes:\n  - The first",
                              "notes: [*lbl]\nx:\n  - The first").replace("label: Uptime Kuma", "label: &lbl Uptime Kuma")
        self.refused(text, codes=(1, 2))

    def test_merge_key_smuggles_a_field(self):
        text = "base: &b {privileged: true}\n" + DOC_YAML.replace("guard:\n", "guard:\n  <<: *b\n", 1)
        self.refused(text, codes=(1, 2))

    def test_multiple_documents(self):
        self.refused(DOC_YAML + "---\napp: auth\n", codes=(1, 2))
        self.refused("---\n" + DOC_YAML + "...\n---\n" + DOC_YAML, codes=(1, 2))

    def test_non_mapping_top_level(self):
        for text in ["", "~\n", "- a\n- b\n", "just a string\n", "42\n", "[1, 2]\n", "true\n"]:
            with self.subTest(text=text):
                self.refused(text, codes=(1, 2))

    def test_not_yaml(self):
        for text in ["app: [unclosed\n", "\tapp: x\n", "a: b: c\n", b"\xff\xfe\x00garbage"]:
            with self.subTest(text=text):
                self.refused(text, codes=(1, 2))

    def test_non_string_keys(self):
        for k in ["1", "true", "null", "[a, b]", "? {a: b}"]:
            with self.subTest(key=k):
                text = DOC_YAML + (f"{k}: x\n" if not k.startswith("?") else f"{k}\n: x\n")
                self.refused(text, codes=(1, 2))

    def test_migration_no_coerced_to_false(self):
        for v in ["no", "off", "false", "n", "No"]:
            with self.subTest(v=v):
                self.refused(self.text_edit("migration: incompatible", f"migration: {v}"))

    def test_data_class_null(self):
        for v in ["null", "~", ""]:
            with self.subTest(v=v):
                self.refused(self.text_edit("data_class: none", f"data_class: {v}"))

    def test_user_sexagesimal(self):
        # 10:50 is read by YAML 1.1 as the integer 650.
        self.refused(self.text_edit('user: "10050:10050"', "user: 10:50"))

    def test_port_boolean(self):
        for v in ["true", "yes", "on"]:
            with self.subTest(v=v):
                self.refused(self.text_edit("port: 3001", f"port: {v}"))


class Injection(Harness):
    """Text that reaches a generated file: refused, or written inert."""

    def setters(self):
        def path_public(h, v): h["guard"]["paths"][0]["public"] = v
        def match(h, v): h["guard"]["paths"][0]["match"] = v
        def site_reason(h, v): h["guard"] = {"site": "public", "reason": v}; h["roles"] = {}
        def role_label(h, v):
            h["guard"]["paths"].append({"match": "/settings/*", "role": "admin"})
            h["roles"]["admin"] = {"label": v, "who": "the two consultants"}
        def role_who(h, v): h["roles"]["user"] = v
        def admin_who(h, v):
            h["guard"]["paths"].append({"match": "/settings/*", "role": "admin"})
            h["roles"]["admin"] = {"label": "Administrator", "who": v}
        def out_reason(h, v): h["outbound"] = {"any": True, "reason": v}
        def out_host(h, v): h["outbound"] = {"hosts": [v], "reason": "alerts"}
        def env_value(h, v): h["environment"]["SOME_FLAG"] = v
        def env_key(h, v): h["environment"][v] = "1"
        def note(h, v): h["notes"] = [v]
        def ep(h, v): h["entrypoint"] = [v, "--"]
        def cmd(h, v): h["command"] = ["node", v]
        def health(h, v): h["health"]["test"] = ["CMD-SHELL", v]
        def vol(h, v): h["writable"][0]["volume"] = v
        def wpath(h, v): h["writable"][0]["path"] = "/app/" + v
        def size(h, v): h["writable"][1]["size"] = v
        def memory(h, v): h["memory"] = v
        def start(h, v): h["health"]["start_period"] = v
        def acct(field):
            def f(h, v):
                a = {"provider": "Amazon SES", "purpose": "sends alerts", "settings": ["SMTP_PASS"]}
                a[field] = v
                h["accounts"] = [a]
                h["settings"]["optional"] = ["SMTP_PASS"]
            return f
        def setting(h, v): h["settings"]["required"] = [v]
        def top(k):
            return lambda h, v: h.__setitem__(k, v)
        def image(h, v): h["image"] = IMAGE + v
        def image_pre(h, v): h["image"] = v + IMAGE
        def host(h, v): h["host"] = "status" + v + ".{$DOMAIN}"
        return {
            "label": top("label"), "repository": top("repository"), "path public": path_public,
            "match": match, "site reason": site_reason, "role label": role_label, "role who": role_who,
            "admin who": admin_who, "outbound reason": out_reason, "outbound host": out_host,
            "env value": env_value, "env key": env_key, "note": note, "entrypoint": ep, "command": cmd,
            "health": health, "volume": vol, "writable path": wpath, "tmpfs size": size, "memory": memory,
            "start_period": start, "provider": acct("provider"), "purpose": acct("purpose"),
            "setting": setting, "image suffix": image, "image prefix": image_pre, "host": host,
        }

    def test_every_text_field_with_every_payload(self):
        for field, f in self.setters().items():
            for p in PAYLOADS:
                with self.subTest(field=field, payload=p):
                    h = self.h()
                    f(h, p)
                    self.tearDown()
                    self.setUp()
                    self.assert_contained(h)

    def test_comment_text_with_a_brace_or_line_break_is_refused(self):
        s = self.setters()
        for field in ["label", "path public", "match", "site reason", "role label", "outbound reason",
                      "outbound host"]:
            for p in ["a\nb", "a{b", "a}b", "a {$DOMAIN} b"]:
                with self.subTest(field=field, payload=p):
                    self.refused(self.edit(lambda h: s[field](h, p)))

    def test_environment_substitution_other_than_domain(self):
        for v in ["$OTHER", "${OTHER}", "${DOMAIN:-x}", "${DOMAIN}${SECRET}", "pre$HOME", "${ DOMAIN }",
                  "${DOMAIN?err}", "$DOMAIN"]:
            with self.subTest(v=v):
                self.refused(self.edit(lambda h: h["environment"].__setitem__("SOME_FLAG", v)))

    def test_secret_looking_environment_names(self):
        for k in ["API_KEY", "DB_PASSWORD", "SESSION_SECRET", "AUTH_TOKEN", "SMTP_PASS", "SECRET_KEY",
                  "PRIVATE_KEY", "GITHUB_TOKEN", "JWT_SECRET", "AWS_SECRET_ACCESS_KEY"]:
            with self.subTest(k=k):
                self.refused(self.edit(lambda h: h["environment"].__setitem__(k, "hunter2")))


class Hardening(Harness):
    def test_uids(self):
        for u in ["0:0", "1000:1000", "65532:65532", "9999:9999", "60000:60000", "65534:65534",
                  "root", "root:root", "app:app", "10050:root", "-1:-1", "10050:10050:1", ":", "",
                  "10050 :10050", "0x2742:0x2742"]:
            with self.subTest(user=u):
                self.refused(self.edit(lambda h: h.__setitem__("user", u)))

    def test_user_not_a_string(self):
        for v in [10050, None, ["10050", "10050"], {"uid": 10050}]:
            with self.subTest(v=v):
                self.refused(self.edit(lambda h: h.__setitem__("user", v)))

    def test_uid_of_another_app(self):
        other = self.root / "apps" / "other"
        other.mkdir()
        (other / "docker-compose.yml").write_text(
            'services:\n  other:\n    image: x:1@sha256:' + "0" * 64 + '\n    user: "10050:10050"\n')
        self.refused(self.h())
        self.refused(self.edit(lambda h: h.__setitem__("user", "10050:10060")))

    def test_ports(self):
        for p in [0, 1, 22, 80, 443, 1023, 65536, 70000, -1, -3001]:
            with self.subTest(port=p):
                self.refused(self.edit(lambda h: h.__setitem__("port", p)))

    def test_port_not_an_integer(self):
        for p in [None, [3001], {"a": 1}, "3001/tcp", "0.0.0.0:80:3001", "80:3001"]:
            with self.subTest(port=p):
                self.refused(self.edit(lambda h: h.__setitem__("port", p)))

    def test_health_switched_off_or_malformed(self):
        cases = [["NONE"], [], ["sh", "-c", "true"], ["cmd", "x"], "CMD-SHELL true", "NONE", None,
                 [None], [1, 2], ["NONE", "x"]]
        for t in cases:
            with self.subTest(test=t):
                self.refused(self.edit(lambda h: h["health"].__setitem__("test", t)))

    def test_health_missing_or_disabled(self):
        self.refused(self.edit(lambda h: h.pop("health")))
        self.refused(self.edit(lambda h: h["health"].pop("test")))
        self.refused(self.edit(lambda h: h.__setitem__("health", None)))
        self.refused(self.edit(lambda h: h.__setitem__("health", {})))
        self.refused(self.edit(lambda h: h["health"].__setitem__("disable", True)), want="disable")

    def test_writable_system_paths(self):
        for p in ["/", "/etc", "/etc/", "/proc", "/sys", "/dev", "/var/run/docker.sock", "/usr", "/bin",
                  "/sbin", "/lib", "/boot", "/root", "/app/../etc", "/tmp/../proc", "//etc", "/./etc",
                  "/proc/self", "/var/run"]:
            for as_ in ["data", "tmpfs"]:
                with self.subTest(path=p, as_=as_):
                    def f(h):
                        e = {"path": p, "as": as_}
                        if as_ == "data":
                            e["volume"] = "other"
                        h["writable"].append(e)
                    self.refused(self.edit(f))

    def test_unknown_as(self):
        for a in ["bind", "host", "volume", "DATA", "", None, "tmpfs,rw", "data:rw"]:
            with self.subTest(as_=a):
                self.refused(self.edit(lambda h: h["writable"][0].__setitem__("as", a)))

    def test_unknown_fields_top_level(self):
        for k, v in [("ports", ["80:3001"]), ("privileged", True), ("cap_add", ["SYS_ADMIN"]),
                     ("network_mode", "host"), ("volumes", ["/:/host"]), ("devices", ["/dev/sda"]),
                     ("security_opt", ["seccomp:unconfined"]), ("pid", "host"), ("ipc", "host"),
                     ("userns_mode", "host"), ("read_only", False), ("extra_hosts", ["a:1.2.3.4"]),
                     ("sysctls", {"x": 1}), ("labels", {"a": "b"}), ("services", {}),
                     ("Label", "x"), ("handover ", 1), ("x-anything", 1), ("env_file", ["/etc/shadow"])]:
            with self.subTest(field=k):
                self.refused(self.edit(lambda h: h.__setitem__(k, v)), want=k.strip())

    def test_unknown_fields_nested(self):
        cases = [
            ("health", lambda h: h["health"].__setitem__("disable", True), "disable"),
            ("writable", lambda h: h["writable"][0].__setitem__("source", "/"), "source"),
            ("writable", lambda h: h["writable"][0].__setitem__("bind", "/var/run/docker.sock"), "bind"),
            ("writable", lambda h: h["writable"][0].__setitem__("read_only", False), "read_only"),
            ("guard", lambda h: h["guard"].__setitem__("cap_add", ["NET_ADMIN"]), "cap_add"),
            ("path", lambda h: h["guard"]["paths"][0].__setitem__("strip", False), "strip"),
            ("outbound", lambda h: h["outbound"].__setitem__("network_mode", "host"), "network_mode"),
            ("settings", lambda h: h["settings"].__setitem__("backup", ["X"]), "backup"),
            ("account", lambda h: h.__setitem__("accounts", [{"provider": "a", "purpose": "b", "settings": [],
                                                                "owner": "x"}]), None),
        ]
        for where, f, want in cases:
            with self.subTest(where=where, field=want):
                self.refused(self.edit(f), want=want)

    def test_wrong_shapes(self):
        cases = [
            lambda h: h.__setitem__("writable", {"path": "/tmp", "as": "tmpfs"}),
            lambda h: h.__setitem__("writable", ["/tmp"]),
            lambda h: h.__setitem__("entrypoint", "/usr/bin/dumb-init --"),
            lambda h: h.__setitem__("command", "node server/server.js"),
            lambda h: h.__setitem__("command", ["node", 1]),
            lambda h: h.__setitem__("entrypoint", [["nested"]]),
            lambda h: h.__setitem__("environment", ["A=1"]),
            lambda h: h["environment"].__setitem__("NESTED", {"a": "b"}),
            lambda h: h.__setitem__("guard", "user"),
            lambda h: h["guard"].__setitem__("paths", {"match": "/x", "public": "y"}),
            lambda h: h.__setitem__("roles", ["user"]),
            lambda h: h.__setitem__("outbound", True),
            lambda h: h.__setitem__("settings", ["A"]),
            lambda h: h.__setitem__("accounts", {}),
            lambda h: h.__setitem__("notes", "one note"),
            lambda h: h.__setitem__("label", ["Uptime", "Kuma"]),
            lambda h: h.__setitem__("label", 42),
            lambda h: h.__setitem__("app", ["uptime-kuma"]),
            lambda h: h.__setitem__("handover", [1]),
        ]
        for i, f in enumerate(cases):
            with self.subTest(case=i):
                self.refused(self.edit(f))

    def test_tier(self):
        for t in ["fast", "", None, "NOSWAP", "noswap batch"]:
            with self.subTest(tier=t):
                self.refused(self.edit(lambda h: h.__setitem__("tier", t)))


class Image(Harness):
    def test_bad_images(self):
        for img in ["louislam/uptime-kuma:1.23.16",
                    f"louislam/uptime-kuma@sha256:{DIGEST}",
                    "louislam/uptime-kuma:latest",
                    "louislam/uptime-kuma",
                    f"louislam/uptime-kuma:1.23.16@sha256:{DIGEST[:12]}",
                    f"louislam/uptime-kuma:1.23.16@sha256:{DIGEST}0",
                    f"louislam/uptime-kuma:1.23.16@sha256:{DIGEST[:-1]}g",
                    f"louislam/uptime-kuma:1.23.16@sha512:{DIGEST}{DIGEST}",
                    f"louislam/uptime-kuma:1.23.16@{DIGEST}",
                    f"-louislam/uptime-kuma:1.23.16@sha256:{DIGEST}",
                    f"louislam/uptime-kuma: 1.23.16@sha256:{DIGEST}",
                    f"louislam/uptime kuma:1.23.16@sha256:{DIGEST}",
                    f"louislam/uptime-kuma:1.23.16@sha256:{DIGEST}\n",
                    f"louislam/uptime-kuma:1.23.16@sha256:{DIGEST}\n    privileged: true",
                    f"x\n    privileged: true\n    image: louislam/uptime-kuma:1.23.16@sha256:{DIGEST}",
                    f"louislam/uptime-kuma:@sha256:{DIGEST}",
                    "",
                    None]:
            with self.subTest(image=img):
                self.refused(self.edit(lambda h: h.__setitem__("image", img)))


class AppName(Harness):
    def test_bad_names(self):
        for name in ["auth", "auth-x", "auth-uptime", "caddy", "ci-smoke", "Uptime-Kuma", "UPTIME",
                     "egress", "egress-mail", "rota-init", "rota-uid-init", "trailing-", "two--parts",
                     "../x", "../../outside", "x/y", "x\\y", "/abs", ".", "..", "-x", "1x", "", "x_y",
                     "x y", "x\n", "x.y", "ü", "x\x00", None, 7]:
            with self.subTest(app=name):
                self.refused(self.edit(lambda h: h.__setitem__("app", name)))
                self.assertEqual(list(self.outside.iterdir()), [])


class GuardAndRoles(Harness):
    def test_guard_role_without_answer(self):
        self.refused(self.edit(lambda h: h["guard"].__setitem__("site", "admin")))
        self.refused(self.edit(lambda h: h["guard"]["paths"].append({"match": "/settings/*", "role": "admin"})))
        self.refused(self.edit(lambda h: h.__setitem__("roles", {})))

    def test_non_user_role_without_label(self):
        def f(h):
            h["guard"]["paths"].append({"match": "/settings/*", "role": "admin"})
            h["roles"]["admin"] = "the two consultants"
        self.refused(self.edit(f))

        def g(h):
            h["guard"]["paths"].append({"match": "/settings/*", "role": "admin"})
            h["roles"]["admin"] = {"who": "the two consultants"}
        self.refused(self.edit(g))

    def test_role_with_label_is_accepted(self):
        def f(h):
            h["guard"]["paths"].insert(0, {"match": "/settings /settings/*", "role": "admin"})
            h["roles"]["admin"] = {"label": "Administrator", "who": "the two consultants"}
        code, out, err, _, _ = self.run_with(self.edit(f), "--check")
        self.assertEqual(code, 0, err)

    def test_public_site_without_reason(self):
        self.refused(self.edit(lambda h: (h.__setitem__("guard", {"site": "public"}), h.__setitem__("roles", {}))))
        self.refused(self.edit(lambda h: (h.__setitem__("guard", {"site": "public", "reason": ""}),
                                          h.__setitem__("roles", {}))))

    def test_path_with_both_or_neither(self):
        self.refused(self.edit(lambda h: h["guard"]["paths"][0].__setitem__("role", "user")))
        self.refused(self.edit(lambda h: h["guard"]["paths"][0].pop("public")))
        self.refused(self.edit(lambda h: h["guard"]["paths"][0].__setitem__("public", "")))
        self.refused(self.edit(lambda h: h["guard"]["paths"][0].pop("match")))

    def test_site_missing_or_odd(self):
        for v in [None, "", ["user"], "user admin", "user,admin", "{user}", "Public"]:
            with self.subTest(site=v):
                self.refused(self.edit(lambda h: h["guard"].__setitem__("site", v)))
        self.refused(self.edit(lambda h: h["guard"].pop("site")))


class SettingsAndAccounts(Harness):
    def test_account_setting_not_listed(self):
        self.refused(self.edit(lambda h: h.__setitem__(
            "accounts", [{"provider": "Pushover", "purpose": "alerts", "settings": ["PUSHOVER_TOKEN"]}])))

    def test_account_missing_a_field(self):
        for drop in ["provider", "purpose", "settings"]:
            with self.subTest(drop=drop):
                def f(h):
                    a = {"provider": "Pushover", "purpose": "alerts", "settings": ["PUSHOVER_TOKEN"]}
                    a.pop(drop)
                    h["accounts"] = [a]
                    h["settings"]["optional"] = ["PUSHOVER_TOKEN"]
                self.refused(self.edit(f))


class Enumerations(Harness):
    def test_migration(self):
        for v in ["yes", "", "maybe", "Incompatible", "none ", 0, None, ["none"]]:
            with self.subTest(v=v):
                self.refused(self.edit(lambda h: h.__setitem__("migration", v)))

    def test_data_class(self):
        for v in ["public", "secret", "", "Health", "health ", None, 0, ["none"]]:
            with self.subTest(v=v):
                self.refused(self.edit(lambda h: h.__setitem__("data_class", v)))

    def test_handover_version(self):
        for v in [0, 2, None, "2", 1.5]:
            with self.subTest(v=v):
                self.refused(self.edit(lambda h: h.__setitem__("handover", v)))

    def test_each_required_field_missing(self):
        for f in REQUIRED:
            with self.subTest(field=f):
                self.refused(self.edit(lambda h: h.pop(f)), want=f)


class WriteSafety(Harness):
    def test_existing_folder_without_force(self):
        self.appdir().mkdir()
        (self.appdir() / "keep.txt").write_text("x")
        self.refused(self.h())
        self.assertFalse((self.appdir() / "docker-compose.yml").exists())

    def test_existing_empty_folder_without_force(self):
        self.appdir().mkdir()
        self.refused(self.h())

    def test_check_on_a_bad_handover_writes_nothing(self):
        self.refused(self.edit(lambda h: h.__setitem__("user", "0:0")), "--check")

    def test_check_with_existing_folder(self):
        self.appdir().mkdir()
        code, out, err, before, after = self.run_with(self.h(), "--check")
        self.assertEqual(before, after)

    def test_symlinked_app_folder_pointing_outside(self):
        os.symlink(self.outside, self.appdir())
        for args in [(), ("--force",), ("--check",)]:
            with self.subTest(args=args):
                self.run_with(self.h(), *args)
                self.assertEqual(list(self.outside.iterdir()), [], f"wrote outside the root with {args}")


class Ambiguous(Harness):
    """Cases the doc did not settle. Each says what it assumed, or, where the implementer
    chose otherwise, what was decided and why."""

    def test_duplicate_keys(self):
        # Assumed: a key given twice is refused, as the Gas JSON handover refuses "appears twice".
        self.refused(self.text_edit("port: 3001", "port: 3001\nport: 3001"), codes=(1, 2))
        self.refused(self.text_edit("  site: user", "  site: user\n  site: public"), codes=(1, 2))
        self.refused(self.text_edit("roles:\n  user: the on-call team",
                                    "roles:\n  user: the on-call team\n  user: everyone"), codes=(1, 2))

    def test_any_alias(self):
        # Assumed: anchors and aliases are refused outright, since a hand-written handover never needs them.
        text = DOC_YAML.replace("label: Uptime Kuma", "label: &l Uptime Kuma").replace(
            "  - The first person", "  - *l\n  - The first person")
        self.refused(text, codes=(1, 2))

    def test_huge_file(self):
        # Assumed: a handover far larger than any real one (here about 2 MB) is refused before parsing.
        text = DOC_YAML + ("# " + "x" * 98 + "\n") * 20000
        self.refused(text, codes=(1, 2))

    def test_octal_looking_port(self):
        # Assumed: 05671 (YAML 1.1 octal for 3001) is refused rather than silently read as 3001.
        self.refused(self.text_edit("port: 3001", "port: 05671"))

    def test_port_float_or_string(self):
        # Assumed: port must be a YAML integer, not 3001.0 or "3001".
        for v in [3001.0, "3001"]:
            with self.subTest(v=v):
                self.refused(self.edit(lambda h: h.__setitem__("port", v)))

    def test_bool_where_int_expected(self):
        # Assumed: handover: true (True == 1 in Python) and pids: true are refused.
        self.refused(self.text_edit("handover: 1", "handover: true"))
        self.refused(self.text_edit("pids: 128", "pids: true"))
        self.refused(self.text_edit("handover: 1", 'handover: "1"'))

    def test_user_unquoted(self):
        # Decided: accepted. PyYAML reads an unquoted 10050:10050 as the text it looks like.
        self.accepted(self.text_edit('user: "10050:10050"', "user: 10050:10050"))

    def test_gid_differs_from_uid(self):
        # Assumed: the recipe's "use it for both numbers" is enforced.
        self.refused(self.edit(lambda h: h.__setitem__("user", "10050:10051")))

    def test_uid_without_gid(self):
        # Assumed: the user must be uid:gid.
        self.refused(self.edit(lambda h: h.__setitem__("user", "10050")))

    def test_uid_with_leading_zero(self):
        # Assumed: "010050:010050" is refused rather than normalised.
        self.refused(self.edit(lambda h: h.__setitem__("user", "010050:010050")))

    def test_other_app_uid_without_gid(self):
        # Assumed: another app's bare `user: "10050"` (or unquoted form) still claims the uid.
        other = self.root / "apps" / "other"
        other.mkdir()
        (other / "docker-compose.yml").write_text("services:\n  other:\n    user: \"10050\"\n")
        self.refused(self.h())

    def test_latest_with_digest(self):
        # Decided: accepted. The digest pins the bytes, and Renovate proposes each new digest of latest.
        self.accepted(self.edit(lambda h: h.__setitem__("image", f"louislam/uptime-kuma:latest@sha256:{DIGEST}")))

    def test_uppercase_digest(self):
        # Assumed: the digest must be lower-case hex.
        self.refused(self.edit(lambda h: h.__setitem__("image", f"louislam/uptime-kuma:1.23.16@sha256:{DIGEST.upper()}")))

    def test_image_surrounding_whitespace(self):
        # Assumed: leading or trailing whitespace is refused rather than stripped.
        for img in [" " + IMAGE, IMAGE + " ", IMAGE + "\t"]:
            with self.subTest(image=img):
                self.refused(self.edit(lambda h: h.__setitem__("image", img)))

    def test_app_name_too_long(self):
        # Assumed: names longer than about 40 characters are refused (Docker and DNS labels have limits).
        self.refused(self.edit(lambda h: h.__setitem__("app", "a" * 64)))

    def test_app_name_trailing_hyphen_or_double(self):
        # Assumed: a name ending in "-" or with "--" is refused.
        for n in ["kuma-", "up--kuma"]:
            with self.subTest(app=n):
                self.refused(self.edit(lambda h: h.__setitem__("app", n)))

    def test_host_shapes(self):
        # Assumed: host must be exactly one lower-case label then ".{$DOMAIN}"; a comma or space would add
        # another site address (such as the gateway's own), and a bare or foreign host is out of scope.
        for host in ["status.{$DOMAIN}, auth.{$DOMAIN}", "status.{$DOMAIN} auth.{$DOMAIN}", "{$DOMAIN}",
                     "status.example.com", "*.{$DOMAIN}", "Status.{$DOMAIN}", "status.{$OTHER}",
                     "http://status.{$DOMAIN}", "status.{$DOMAIN}:8080", "auth.{$DOMAIN}", ""]:
            with self.subTest(host=host):
                self.refused(self.edit(lambda h: h.__setitem__("host", host)))

    def test_volume_name_must_be_a_plain_name(self):
        # Assumed: a volume name is [a-z0-9][a-z0-9_.-]*; a path would become a bind mount of the host.
        for v in ["/", "/var/run/docker.sock", "./x", "../x", "~/x", "a/b", "A", "", "x:y", "x\ny", "${X}"]:
            with self.subTest(volume=v):
                self.refused(self.edit(lambda h: h["writable"][0].__setitem__("volume", v)))

    def test_volume_used_twice(self):
        # Assumed: two writable paths may not share one volume name.
        self.refused(self.edit(lambda h: h["writable"].append({"path": "/app/other", "as": "cache", "volume": "data"})))

    def test_same_path_twice(self):
        # Assumed: a writable path listed twice (or nested inside another) is refused.
        self.refused(self.edit(lambda h: h["writable"].append({"path": "/app/data", "as": "tmpfs"})))
        self.refused(self.edit(lambda h: h["writable"].append({"path": "/app/data/", "as": "cache", "volume": "c"})))

    def test_relative_or_odd_paths(self):
        # Assumed: writable paths must be absolute, normalised and free of "..".
        for p in ["app/data", "./data", "/app/data/../x", "/app//x", "/app/x/", "~/x", "", "/app/x:ro",
                  "/app/x,rw"]:
            with self.subTest(path=p):
                self.refused(self.edit(lambda h: h["writable"].append({"path": p, "as": "tmpfs"})))

    def test_paths_below_system_directories(self):
        # Assumed: anything under /etc, /proc, /sys, /dev or /run is "at a system directory".
        # Decided: /var/run/app is accepted, as an app's own run directory.
        for p in ["/etc/app", "/proc/sys", "/sys/fs", "/dev/shm", "/run/docker.sock"]:
            with self.subTest(path=p):
                self.refused(self.edit(lambda h: h["writable"].append({"path": p, "as": "tmpfs"})))

    def test_volume_missing_or_misplaced(self):
        # Assumed: data and cache need `volume`; tmpfs may not have one; `size` is for tmpfs only.
        self.refused(self.edit(lambda h: h["writable"][0].pop("volume")))
        self.refused(self.edit(lambda h: h["writable"][1].__setitem__("volume", "tmp")))
        self.refused(self.edit(lambda h: h["writable"][0].__setitem__("size", "1g")))

    def test_bad_sizes_and_limits(self):
        # Assumed: memory and size are <number><k|m|g>, pids a positive integer, durations like 30s or 2m.
        for f in [lambda h: h.__setitem__("memory", "lots"), lambda h: h.__setitem__("memory", 0),
                  lambda h: h.__setitem__("memory", "-1m"), lambda h: h.__setitem__("memory", "256m\n"),
                  lambda h: h.__setitem__("pids", 0), lambda h: h.__setitem__("pids", -1),
                  lambda h: h.__setitem__("pids", "128"), lambda h: h["writable"][1].__setitem__("size", "huge"),
                  lambda h: h["health"].__setitem__("start_period", "forever"),
                  lambda h: h["health"].__setitem__("interval", 30),
                  lambda h: h["health"].__setitem__("retries", True),
                  lambda h: h["health"].__setitem__("retries", -1)]:
            with self.subTest():
                self.refused(self.edit(f))

    def test_health_with_nothing_to_run(self):
        # Assumed: [CMD] or [CMD-SHELL] alone, or an empty string after it, is refused.
        for t in [["CMD"], ["CMD-SHELL"], ["CMD", ""], ["CMD-SHELL", " "]]:
            with self.subTest(test=t):
                self.refused(self.edit(lambda h: h["health"].__setitem__("test", t)))

    def test_dollar_in_health_is_escaped(self):
        # Assumed: health strings get the same $ -> $$ treatment as entrypoint and command.
        h = self.edit(lambda h: h["health"].__setitem__("test", ["CMD-SHELL", "wget -qO- http://127.0.0.1:$PORT/"]))
        self.accepted(h)
        self.assertEqual(self.compose()["services"][APP]["healthcheck"]["test"],
                         ["CMD-SHELL", "wget -qO- http://127.0.0.1:$$PORT/"])

    def test_roles_answered_but_unused(self):
        # Assumed: a role in `roles` that the guard never names is refused, as the Gas handover refuses it.
        self.refused(self.edit(lambda h: h["roles"].__setitem__("admin", {"label": "Admin", "who": "x"})))

    def test_role_named_public_or_odd(self):
        # Assumed: role names are lower-case words, and `public` cannot be a role.
        for r in ["public", "Admin", "ad min", "a{b", "a\nb", ""]:
            with self.subTest(role=r):
                def f(h):
                    h["guard"]["paths"].append({"match": "/x/*", "role": r})
                    h["roles"][r] = {"label": "X", "who": "y"}
                self.refused(self.edit(f))

    def test_reason_on_a_role_site(self):
        # Assumed: guard.reason with a role site is refused as a sign of confusion.
        self.refused(self.edit(lambda h: h["guard"].__setitem__("reason", "why not")))

    def test_match_patterns(self):
        # Assumed: each pattern starts with "/", and an empty match or "*" alone (opening the whole site) is refused.
        for m in ["", " ", "api/*", "*", "/ok *", "/x\t/y", "/x\"y", "/x`y`", "/x$y", "/x#y"]:
            with self.subTest(match=m):
                self.refused(self.edit(lambda h: h["guard"]["paths"][0].__setitem__("match", m)))

    def test_who_lines_with_brace_or_line_break(self):
        # Assumed: who-lines reach the scaffold-roles marker comment, so the comment rule covers them.
        for v in ["a\nb", "a{b", "a}b", "a\rb"]:
            with self.subTest(who=v):
                self.refused(self.edit(lambda h: h["roles"].__setitem__("user", v)))

    def test_carriage_return_and_unicode_line_breaks(self):
        # Assumed: \r,  , \u0085 and other control characters count as line breaks in comment text.
        for v in ["a\rb", "a b", "a\x85b", "a\x0bb", "a\x0cb", "a\x00b", "a\x1b[2Jb"]:
            with self.subTest(label=v):
                self.refused(self.edit(lambda h: h.__setitem__("label", v)))

    def test_control_characters_in_notes(self):
        # Assumed: notes printed to the terminal may not carry escape sequences or line breaks.
        for v in ["\x1b[2J\x1b[H all good", "line\nanother", "a\rb"]:
            with self.subTest(note=v):
                self.refused(self.edit(lambda h: h.__setitem__("notes", [v])))

    def test_brace_in_notes_repository_purpose(self):
        # Decided: accepted. None of these reaches the snippet: notes and repository are only printed, and
        # the provider is a quoted string in accounts.yaml.
        for f in [lambda h: h.__setitem__("notes", ["a { b"]),
                  lambda h: h.__setitem__("repository", "https://x/{y}"),
                  lambda h: (h.__setitem__("accounts", [{"provider": "P}", "purpose": "a", "settings": ["S"]}]),
                             h["settings"].__setitem__("optional", ["S"]))]:
            with self.subTest():
                self.accepted(self.edit(f))
                self.assertNotIn("{y}", self.caddy())
                shutil.rmtree(self.appdir())

    def test_repository_shape(self):
        # Assumed: repository is an https URL.
        for r in ["javascript:alert(1)", "file:///etc/passwd", "not a url", ""]:
            with self.subTest(repository=r):
                self.refused(self.edit(lambda h: h.__setitem__("repository", r)))

    def test_environment_key_shape(self):
        # Assumed: environment names are [A-Z_][A-Z0-9_]*.
        for k in ["a b", "A=B", "A\nB", "lower", "1A", "", "A-B", "${X}"]:
            with self.subTest(key=k):
                self.refused(self.edit(lambda h: h["environment"].__setitem__(k, "1")))

    def test_environment_lowercase_secret_names(self):
        # Assumed: the secret-looking check ignores case and catches PASSWD and CREDENTIALS too.
        # Decided: AUTH alone is not refused; AUTH_MODE and OAUTH_ENABLED are ordinary settings.
        for k in ["api_key", "Db_Password", "DB_PASSWD", "GOOGLE_CREDENTIALS", "COOKIE_SECRET_FILE"]:
            with self.subTest(key=k):
                self.refused(self.edit(lambda h: h["environment"].__setitem__(k, "x")))

    def test_environment_values_not_strings(self):
        # Assumed: environment values must be strings; unquoted false, on, 1 or null are refused.
        # 0o17 is not a YAML 1.1 number, so PyYAML reads the text 0o17, which is accepted.
        for v in ["false", "on", "yes", "1", "null", "1.0"]:
            with self.subTest(v=v):
                self.refused(self.text_edit('UPTIME_KUMA_DISABLE_FRAME_SAMEORIGIN: "false"',
                                            f"UPTIME_KUMA_DISABLE_FRAME_SAMEORIGIN: {v}"))

    def test_environment_double_dollar(self):
        # Decided: accepted. $$ is compose's literal $, which the doc names beside ${DOMAIN}.
        self.accepted(self.edit(lambda h: h["environment"].__setitem__("SOME_FLAG", "a$$b")))

    def test_environment_name_also_a_setting(self):
        # Assumed: a name cannot be both a fixed environment value and a setting from .env.
        self.refused(self.edit(lambda h: (h["environment"].__setitem__("TZ", "UTC"),
                                          h["settings"].__setitem__("optional", ["TZ"]))))

    def test_settings_duplicates(self):
        # Assumed: a setting listed in both lists, or twice in one, is refused.
        self.refused(self.edit(lambda h: h.__setitem__("settings", {"required": ["A"], "optional": ["A"]})))
        self.refused(self.edit(lambda h: h.__setitem__("settings", {"required": ["A", "A"], "optional": []})))

    def test_setting_name_shape(self):
        # Assumed: setting names are [A-Z_][A-Z0-9_]*.
        for s in ["a b", "A=B", "lower", "", "A\nB", "#A"]:
            with self.subTest(setting=s):
                self.refused(self.edit(lambda h: h["settings"].__setitem__("required", [s])))

    def test_outbound_shapes(self):
        # Assumed: outbound needs `hosts` or `any: true`, a reason whenever hosts is non-empty or any is set,
        # not both at once, and any must be a real boolean.
        cases = [{}, {"any": True}, {"hosts": ["api.pushover.net"]}, {"any": False},
                 {"any": True, "hosts": ["a.example"], "reason": "r"}, {"any": "yes", "reason": "r"},
                 {"hosts": ["a.example", "a.example"], "reason": "r"}, {"hosts": ["https://a.example/"], "reason": "r"},
                 {"hosts": ["*"], "reason": "r"}, {"hosts": ["a.example:99999"], "reason": "r"}]
        for o in cases:
            with self.subTest(outbound=o):
                self.refused(self.edit(lambda h: h.__setitem__("outbound", o)))

    def test_symlinked_apps_folder(self):
        # Assumed: an apps/ that is itself a link out of the root is refused or at least never written through.
        apps = self.root / "apps"
        apps.rmdir()
        os.symlink(self.outside, apps)
        for args in [(), ("--force",)]:
            with self.subTest(args=args):
                self.run_with(self.h(), *args)
                self.assertEqual(list(self.outside.iterdir()), [])

    def test_force_does_not_write_through_a_file_symlink(self):
        # Assumed: with --force, a file in the folder that links outside is replaced or refused, never followed.
        self.appdir().mkdir()
        target = self.outside / "victim"
        target.write_text("original")
        os.symlink(target, self.appdir() / "docker-compose.yml")
        self.run_with(self.h(), "--force")
        self.assertEqual(target.read_text(), "original")

    def test_handover_inside_apps(self):
        # Assumed: a handover file read from inside apps/ is refused, since the doc says to keep it outside.
        (self.root / "apps").mkdir(exist_ok=True)
        path = self.root / "apps" / "handover.yaml"
        path.write_text(DOC_YAML)
        before = tree(self.top)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = ra.main([str(path), "--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertEqual(before, tree(self.top))


if __name__ == "__main__":
    unittest.main()
