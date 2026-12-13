#!/usr/bin/env python3
"""Every task that hands a secret-shaped variable to a module carries no_log.

The site play's secret variables (secrets/host/vars.env.sops: tokens,
passwords, access keys) reach the plays as extra vars. A task that passes one
to a module without no_log: true can print it in a failure, and on the box the
play's output is kept in a root-only log; this keeps it out of that log too.
A variable counts as secret-shaped when its name ends as a secret's does
(_token, _secret, _password, _passphrase, _access_key, _access_key_id,
_api_key, _private_key), apart from the few listed in NOT_SECRET, which are
settings or coordination values that only look like secrets. Templates (the
template module's src) are exempt: their content is never printed.

Run: python3 scripts/tests/test_no_log_secrets.py
"""

import os
import re
import sys
import unittest

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SECRET_NAME = re.compile(r"(_token|_secret|password|_passphrase|_access_key|_access_key_id|_api_key|_private_key)$")
NOT_SECRET = {
    "lock_root_password",      # a boolean: lock root's password
    "vps_site_lock_token",     # the site-play lock's nonce, not a secret
}
JINJA = re.compile(r"\{\{(.*?)\}\}|\{%(.*?)%\}", re.S)
IDENT = re.compile(r"\b[a-z_][a-z0-9_]*\b")
NOT_ARGS = {"name", "when", "tags", "notify", "register", "loop_control", "changed_when", "failed_when",
            "become", "become_user", "delegate_to", "check_mode", "ignore_errors", "listen", "vars",
            "no_log", "until", "retries", "delay", "environment_note"}


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def secret_refs(value):
    found = set()
    if isinstance(value, str):
        for m in JINJA.finditer(value):
            expr = m.group(1) or m.group(2) or ""
            for ident in IDENT.findall(expr):
                if SECRET_NAME.search(ident) and ident not in NOT_SECRET:
                    found.add(ident)
    elif isinstance(value, dict):
        for k, v in value.items():
            found |= secret_refs(v)
    elif isinstance(value, list):
        for v in value:
            found |= secret_refs(v)
    return found


def tasks_in(doc):
    """Every task dict in a tasks file or a play list, blocks opened."""
    if isinstance(doc, list):
        for item in doc:
            yield from tasks_in(item)
    elif isinstance(doc, dict):
        if "hosts" in doc:  # a play
            for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                yield from tasks_in(doc.get(key) or [])
            return
        if any(k in doc for k in ("block", "rescue", "always")):
            for key in ("block", "rescue", "always"):
                yield from tasks_in(doc.get(key) or [])
            return
        yield doc


def offenders():
    out = []
    paths = []
    for top, _, files in os.walk(os.path.join(ROOT, "ansible")):
        for f in files:
            if f.endswith((".yml", ".yaml")) and ("/tasks" in top or "/handlers" in top or top.endswith("/ansible")):
                paths.append(os.path.join(top, f))
    for p in sorted(paths):
        try:
            with open(p, encoding="utf-8") as fh:
                doc = yaml.load(fh, Loader=Loader)
        except yaml.YAMLError:
            continue
        for t in tasks_in(doc):
            if t.get("no_log") in (True, "true", "yes"):
                continue
            args = {k: v for k, v in t.items() if k not in NOT_ARGS}
            module = next((k for k in args if "." in k or k in ("template", "copy")), "")
            if module.endswith("template") and isinstance(args.get(module), dict):
                args[module] = {k: v for k, v in args[module].items() if k != "src"}
            refs = secret_refs(args)
            if refs:
                out.append(f"{os.path.relpath(p, ROOT)}: '{t.get('name', '?')}' passes {', '.join(sorted(refs))} without no_log: true")
    return out


class NoLog(unittest.TestCase):
    def test_secret_variables_are_never_logged(self):
        bad = offenders()
        self.assertEqual(bad, [], "\n" + "\n".join(bad))

    def test_the_rule_sees_a_bare_reference(self):
        self.assertEqual(secret_refs({"x": "Bearer {{ notify_ntfy_token }}"}), {"notify_ntfy_token"})
        self.assertEqual(secret_refs({"x": "{{ deploy_user_public_key }}"}), set())


if __name__ == "__main__":
    unittest.main()
