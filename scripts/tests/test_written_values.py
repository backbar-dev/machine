#!/usr/bin/env python3
"""Every setting that ansible/ writes into a file or a command arrives as the one
value it was.

The templates are rendered with a plain word in the place of each setting and of
each list entry in turn, and then with values that hold spaces, quotes and other
signs. Read back in the file's own format, the two may differ only in that value.
A filter may also refuse a value that its format cannot hold. A new template needs
an entry in FORMATS unless its suffix says what it is, and a setting whose default
is empty needs one in SAMPLES. The text written inside a task, and every command
line, is held to the filters of scripts below (Inline).

Needs Ansible, so ansible/roles/notify/files/test_notify_env.sh runs it.
"""
import glob
import importlib.util
import json
import os
import re
import sys
import unittest

import jinja2
import jinja2.meta
import yaml
from jinja2 import nodes

ROOT = os.path.abspath(os.environ.get("WRITTEN_VALUES_ROOT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
WORD, OTHER, FILLER = "plainword", "otherword", "filler"
AWKWARD = ("two words", "it's", 'a "quoted" word', "$HOME", "$(name)", "`name`", "100%n", "50%", "a;b", "a & b", "a|b", "#b", "a #b",
           "back\\slash", "end\\", "a:b", "a,b", "a=b", "*", "<a>", "(a)", "~a", "{a,b}", "- a", "!a")
FORMATS = {  # path under ansible/roles : format, for a name that does not say it
    "baseline-hardening/templates/99-vps-scaffold.rules.j2": "words",
    "common/templates/fail2ban-jail-ssh.conf.j2": "words",
    "common/templates/zram-generator.conf.j2": "lines",
    "deploy-user/templates/allowed_signers.j2": "lines",
    "deploy-user/templates/app-manage.allow.j2": "lines",
    "deploy-user/templates/deploy-trigger.env.j2": "shell",
    "deploy-user/templates/deploy.j2": "shell",
    "deploy-user/templates/release.env.j2": "lines",
    "deploy-user/templates/sudoers-deploy.j2": "words",
    "deploy-user/templates/vps-deploy.j2": "shell",
    "deploy-user/templates/vps-git-heal.j2": "shell",
    "deploy-user/templates/vps-git.j2": "shell",
    "firewall/templates/vps-scaffold-docker-firewall.j2": "shell",
    "host-apply/templates/host-apply.env.j2": "lines",
    "log-export/templates/log-export.env.j2": "shell",
    "notify/templates/heartbeat.env.j2": "dotenv",
    "notify/templates/job-freshness.tsv.j2": "words",
    "notify/templates/notify.env.j2": "shell",
}
SUFFIXES = {".service": "unit", ".timer": "unit", ".slice": "unit", ".path": "unit", ".json": "json"}
SAMPLES = {
    "deploy_allowed_app_manage_commands": {"migrate": "command"},
    "deploy_allowed_signers": ["signer"],
    "docker_firewall_allowed_outbound_tcp_ports": ["443"],
    "docker_firewall_allowed_outbound_udp_ports": ["53"],
    "firewall_allowed_udp_ports": ["53"],
    "log_export_extra_paths": ["/var/log/one", "/var/log/two"],
    "notify_disk_watch_volume_limits_mb": {"volume": "10"},
    "notify_docker_bench": {"docker_bench_trusted_users": ["admin", "deploy"]},
    "notify_image_age_exclude": ["one", "two"],
    "notify_image_age_namespaces": ["one", "two"],
    "availability_fetch_targets": ["one", "two"],
    "baseline_existing_docker_audit_paths": ["/etc/one", "/etc/two"],
    "common_fail2ban_ignore": ["192.0.2.1", "192.0.2.2"],
    "deploy_demo_reset_times": ["03:00"],
    "monitor_collector_apps": [{"name": "one", "title": "One", "services": ["one"], "hosts": ["one.example.org"]}],
    "monitor_collector_backups": [{"service": "one", "limit_hours": 1}],
}
FACTS = {"_", "ansible_managed", "ansible_facts", "ansible_check_mode"}


def plugin():
    path = os.path.join(ROOT, "ansible/roles/written-values/filter_plugins/written_values.py")
    if not os.path.exists(path):  # an older tree, to show that the test finds its faults
        return {}
    spec = importlib.util.spec_from_file_location("written_values", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FilterModule().filters()


def environment():
    from ansible.plugins.filter.core import FilterModule as Core
    from ansible.plugins.filter.mathstuff import FilterModule as Maths
    from ansible.plugins.test.core import TestModule
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    for found in (Core().filters(), Maths().filters(), plugin()):
        # Ansible's own "default" knows only Ansible's undefined values.
        env.filters.update({k: v for k, v in found.items() if k not in ("default", "d")})
    env.tests.update(TestModule().tests())
    return env


ENV = environment()


# How each format is read. Every reader gives nested lists of strings, or of
# (sign, special) pairs for the shell.

def read_lines(text):
    return [line.strip() for line in text.splitlines()]


def read_dotenv(text):
    out = []
    for line in read_lines(text):
        if line and not line.startswith("#") and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            out.append([key, value])
    return out


def read_words(text):
    return [line.split() for line in text.splitlines()]


def read_shell(text):
    """The words of a shell text as (sign, special) pairs: special where the shell
    would act on the sign."""
    out, word, quote, i = [], [], None, 0
    started, outside = False, []  # the quotes around each open $( or (
    while i < len(text):
        c = text[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                word.append((c, False))
        elif c == "\\" and (quote is None or text[i + 1:i + 2] in tuple('$`"\\\n')):
            i += 1
            word.append((text[i:i + 1], False))
        elif text[i:i + 2] == "$(" or (quote is None and c == "("):
            i += c == "$"
            word.append((c, True))
            outside.append(quote)
            quote = None
        elif quote is None and c == ")" and outside:
            word.append((c, True))
            quote = outside.pop()
        elif quote == '"':
            if c == '"':
                quote = None
            else:
                word.append((c, c in "$`"))
        elif c in "'\"":
            quote, started = c, True
        elif c.isspace() or (c == "#" and not word and not started):
            if word or started:
                out.append(word)
            word, started = [], False
            if c == "#":
                while i + 1 < len(text) and text[i + 1] != "\n":
                    i += 1
            if c == "\n" or c == "#":
                out.append([("\n", True)])
        else:
            word.append((c, c in "$`;|&*?~<>(){}!"))
        i += 1
    if word or started:
        out.append(word)
    return [w for i, w in enumerate(out) if not (w == [("\n", True)] and i and out[i - 1] == w)]


NOT_EXPANDED = re.compile(r"(Memory\w+|CPU\w+|OOMScoreAdjust|TimeoutStartSec|TimeoutStopSec|RandomizedDelaySec|\w+Accounting|TasksMax|IOWeight)")


def read_unit(text):
    out, joined = [], text.replace("\\\n", " ")
    for line in joined.splitlines():
        line = line.strip()
        if not line or line[0] in "#;":
            continue
        if "=" not in line:
            out.append([line])
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if not NOT_EXPANDED.fullmatch(key):
            value = re.sub(r"%(.)", lambda m: "%" if m.group(1) == "%" else f"<specifier {m.group(1)}>", value + " ")[:-1]
        out.append([key, unit_words(value) if key == "Environment" else value])
    return out


def unit_words(value):
    """The assignments of an Environment= line."""
    words, word, quote, i, started = [], "", None, 0, False
    while i < len(value):
        c = value[i]
        if c == "\\":
            i += 1
            n = value[i:i + 1]
            word += n if n in tuple("\\\"' ") else f"<escape {n}>"
        elif quote and c == quote:
            quote = None
        elif quote:
            word += c
        elif c in "'\"" and not word:
            quote, started = c, True
        elif c.isspace():
            if word or started:
                words.append(word)
            word, started = "", False
        else:
            word += c
        i += 1
    if quote:
        words.append("<open quote>")
    return words + ([word] if word or started else [])


READERS = {"lines": read_lines, "dotenv": read_dotenv, "words": read_words, "shell": read_shell, "unit": read_unit, "json": json.loads}


def with_value(read, value):
    """READ, the reading of the plain text, with VALUE where the plain word was."""
    if isinstance(read, str):
        return read.replace(WORD, value)
    if isinstance(read, dict):
        return {with_value(k, value): with_value(v, value) for k, v in read.items()}
    if isinstance(read, list):
        if read and all(isinstance(x, tuple) for x in read):
            out, n, i = [], len(WORD), 0
            while i < len(read):
                if [c for c, _ in read[i:i + n]] == list(WORD):
                    out += [(c, False) for c in value]
                    i += n
                else:
                    out.append(read[i])
                    i += 1
            return out
        return [with_value(x, value) for x in read]
    return read


def defaults():
    found = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "ansible/roles/*/defaults/main.yml"))):
        with open(path, encoding="utf-8") as f:
            for k, v in (yaml.safe_load(f) or {}).items():
                found.setdefault(k, v)
    return found


DEFAULTS = defaults()


def fixed_lists():
    """The lists in the roles' vars, which an inventory cannot set."""
    found = {}
    for path in glob.glob(os.path.join(ROOT, "ansible/roles/*/vars/main.yml")):
        with open(path, encoding="utf-8") as f:
            found.update({k: v for k, v in (yaml.safe_load(f) or {}).items() if isinstance(v, list) and "{{" not in str(v)})
    return found


FIXED = fixed_lists()


def settled(name, depth=0):
    """The setting's sample or default, with the templates inside it filled in."""
    if name in SAMPLES:
        return SAMPLES[name]
    if name not in DEFAULTS:
        return FILLER

    def fill(v):
        if isinstance(v, dict):
            return {k: fill(x) for k, x in v.items()}
        if isinstance(v, list):
            return [fill(x) for x in v]
        if isinstance(v, str) and ("{{" in v or "{%" in v):
            try:
                names = jinja2.meta.find_undeclared_variables(ENV.parse(v)) - FACTS
                expression = re.fullmatch(r"\s*\{\{(.*)\}\}\s*", v, re.S)
                values = {n: settled(n, depth + 1) for n in names if n != "lookup"} if depth < 5 else {}
                if expression and "{{" not in expression.group(1):
                    return ENV.compile_expression(expression.group(1), undefined_to_none=False)(**values)
                return ENV.from_string(v).render(values)
            except Exception:  # a value that only a server has
                return FILLER
        return v
    return fill(DEFAULTS[name])


def places(value):
    """Functions that put a word in the place of one leaf of VALUE."""
    if isinstance(value, dict):
        for k in value:
            for put in places(value[k]):
                yield lambda w, k=k, put=put: {**value, k: put(w)}
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            for put in places(v):
                yield lambda w, i=i, put=put: [*value[:i], put(w), *value[i + 1:]]
    else:
        yield lambda w: w


def templates():
    return sorted(glob.glob(os.path.join(ROOT, "ansible/**/*.j2"), recursive=True))


def format_of(path):
    name = os.path.relpath(path, os.path.join(ROOT, "ansible/roles"))
    return FORMATS.get(name) or SUFFIXES.get(os.path.splitext(name[:-3])[1])


def faults(text, form):
    """What is wrong with how the template TEXT writes its settings."""
    out, template = [], ENV.from_string(text)
    names = sorted(jinja2.meta.find_undeclared_variables(ENV.parse(text)) - FACTS)
    # A version that is only compared is not written, and no word can stand for it.
    compared = {t.node.name for t in ENV.parse(text).find_all(nodes.Test) if t.name == "version" and isinstance(t.node, nodes.Name)}
    compared = {n for n in compared if sum(x.name == n for x in ENV.parse(text).find_all(nodes.Name)) == 1}
    base = {n: settled(n) for n in names}
    flipped = {n: (not v if isinstance(v, bool) else v) for n, v in base.items()}
    flipped = {n: (v if v != "" else "x") for n, v in flipped.items()}
    read = READERS[form]
    # A list with neither a default nor a sample would be read sign by sign.
    walked = {n.iter.name for n in ENV.parse(text).find_all(nodes.For) if isinstance(n.iter, nodes.Name)}
    walked |= {f.node.name for f in ENV.parse(text).find_all(nodes.Filter) if f.name in ("map", "join", "joined_by") and isinstance(f.node, nodes.Name)}
    out += [f"{n} is a list; give it an entry in SAMPLES" for n in sorted(walked & set(names) - set(SAMPLES)) if not isinstance(base[n], (list, dict))]
    for name in (n for n in names if n not in compared):
        spots = list(places(base[name]))
        if not spots:
            out.append(f"{name} is empty by default; give it an entry in SAMPLES")
        for put in spots:
            for others in (base, flipped):
                def written(word, others=others, put=put):
                    return template.render({"ansible_managed": "x", **others, name: put(word)})
                plain, other = written(WORD), written(OTHER)
                if WORD not in plain and plain == other:
                    continue  # it is a number or a switch, or this case does not use it
                expected = read(plain)
                for value in AWKWARD + (WORD + "\n",):
                    try:
                        text_with = written(value)
                    except Exception:  # refused where it is written
                        continue
                    try:
                        got = read(text_with)
                    except ValueError:
                        got = None
                    if got not in (with_value(expected, value), with_value(expected, value.rstrip("\n"))):
                        out.append(f"{name} does not arrive unchanged when it is {value!r}")
    return list(dict.fromkeys(out))


class Templates(unittest.TestCase):
    def test_every_template_writes_each_setting_as_one_value(self):
        self.assertGreater(len(templates()), 50)
        for path in templates():
            with self.subTest(os.path.relpath(path, ROOT)):
                form = format_of(path)
                self.assertIsNotNone(form, "say in FORMATS how this file is read")
                with open(path, encoding="utf-8") as f:
                    self.assertEqual(faults(f.read(), form), [])

    def test_a_template_without_quoting_is_found(self):
        for form, text in (("unit", "[Service]\nEnvironment=NAME={{ new_setting }}\n"), ("unit", '[Service]\nEnvironment="NAME={{ new_setting }}"\n'),
                           ("unit", "[Timer]\nOnCalendar={{ new_setting }}\n"), ("shell", "NAME={{ new_setting }}\n"),
                           ("shell", 'NAME="{{ new_setting }}"\n'), ("words", "{{ new_setting }} ALL=(ALL) ALL\n"),
                           ("json", '{"a": "{{ new_setting }}"}'), ("shell", "{% for x in notify_image_age_exclude %}run {{ x }}\n{% endfor %}")):
            with self.subTest(text):
                self.assertNotEqual(faults(text, form), [])

    def test_a_template_with_quoting_passes(self):
        for form, text in (("unit", "[Service]\nEnvironment={{ new_setting | unit_env('NAME') }}\n"), ("unit", "[Timer]\nOnCalendar={{ new_setting | unit_text }}\n"),
                           ("unit", "[Service]\nMemoryMax={{ new_setting | unit_value }}\n"), ("shell", "NAME={{ new_setting | quote }}\n"),
                           ("words", "{{ new_setting | user_name }} ALL=(ALL) ALL\n"), ("json", '{"a": {{ new_setting | to_json }}}')):
            with self.subTest(text):
                self.assertEqual(faults(text, form), [])

    def test_an_ordinary_value_keeps_its_text(self):
        filters = ENV.filters
        for value in ("50%", "4G", "*-*-* 03:00:00", "HIGH,CRITICAL"):
            self.assertEqual(filters["unit_value"](value), value)
        self.assertEqual(filters["unit_text"]("*-*-* 03:00:00"), "*-*-* 03:00:00")
        self.assertEqual(filters["unit_env"]("HIGH,CRITICAL", "SEVERITY"), '"SEVERITY=HIGH,CRITICAL"')
        self.assertEqual(filters["one_word"](5353), "5353")
        self.assertEqual(filters["joined_by"]([], " "), "")

    def test_the_text_of_a_replacement_is_not_read_as_a_reference(self):
        for value in AWKWARD + ("a\\1b", "\\g<0>", "a\\tb"):
            self.assertEqual(re.sub("found", ENV.filters["re_text"](value), "found"), value)

    def test_names_that_sudoers_reads_in_its_own_way_are_refused(self):
        for value in ("ALL", "ADMINS", "Defaults", "User_Alias", "%sudo", "#0", "+group", "a,b", "a b", ""):
            with self.assertRaises(Exception):
                ENV.filters["user_name"](value)
        for value in ("deploy", "admin", "_ops", "ops-2", "a.b"):
            self.assertEqual(ENV.filters["user_name"](value), value)

    def test_an_aide_rule_selects_files_and_nothing_else(self):
        for value in ("-/a", "a", "!a", "@@define A b", "/a@@{B} R", "report_level=summary", "Full = R", "ALL", ""):
            with self.assertRaises(Exception):
                ENV.filters["aide_rule"](value)
        for value in DEFAULTS["baseline_aide_rule_overrides"] + ["!" + p for p in DEFAULTS["baseline_aide_exclude_paths"]]:
            self.assertEqual(ENV.filters["aide_rule"](value), value)

    def test_a_size_limit_is_a_number_with_a_unit_or_a_percentage(self):
        for value in ("512", "0", "0m", "0%", "101%", "512mb", "a", "", "512m,exec", "nr_inodes=0"):
            with self.assertRaises(Exception):
                ENV.filters["size_limit"](value)
        for value in ("512m", "2G", "64k", "1%", "100%"):
            self.assertEqual(ENV.filters["size_limit"](value), value)

    def test_every_size_of_a_temporary_folder_is_written_as_a_size_limit(self):
        found = []
        for path in glob.glob(os.path.join(ROOT, "ansible/roles/os-hardening/**/*.yml"), recursive=True):
            with open(path, encoding="utf-8") as f:
                found += re.findall(r"\{\{ *oshardening_\w*tmpfs_size([^}]*)\}\}", f.read())
        self.assertGreaterEqual(len(found), 4)
        self.assertEqual({x.strip() for x in found}, {"| size_limit"})

    def test_the_numbers_that_scripts_calculate_with_are_written_as_numbers(self):
        for name in ("notify.env.j2", "vps-image-age.service.j2"):
            with open(os.path.join(ROOT, "ansible/roles/notify/templates", name), encoding="utf-8") as f:
                text = f.read()
            values = {n: settled(n) for n in jinja2.meta.find_undeclared_variables(ENV.parse(text)) - FACTS}
            numbers = [n for n in values if type(DEFAULTS.get(n)) is int]
            self.assertTrue(numbers)
            for n in numbers:
                with self.subTest(n):
                    self.assertNotIn(WORD, ENV.from_string(text).render({"ansible_managed": "x", **values, n: WORD}))

    def test_a_version_that_is_only_compared_is_left_out(self):
        text = "a={{ 1 if monitor_collector_version is version('0.7.0', '>=') else 0 }}\n"
        self.assertEqual(faults(text, "lines"), [])
        with self.assertRaises(Exception):
            faults(text + "b={{ monitor_collector_version }}\n", "lines")

    def test_a_refusal_does_not_show_the_value(self):
        for name, args in (("one_line", ()), ("one_word", ()), ("user_name", ()), ("unit_value", ())):
            with self.assertRaises(Exception) as caught:
                ENV.filters[name]("private\nprivate \\", *args)
            self.assertNotIn("private", str(caught.exception))


# The text written inside a task, and command lines. Each value ends in one of
# these filters, or its name is one that the play itself computes.
ANY = {"quote", "one_line", "one_word", "user_name", "joined_by", "unit_value", "unit_text", "unit_env", "int", "to_json", "to_nice_json", "regex_escape", "bool", "aide_rule", "size_limit",
       "audit_rules_for_host", "audit_rules_add_setuid"}  # the last two write whole rules
SHELL = {"quote", "one_word", "int", "bool", "size_limit"}
REPLACEMENT = {"re_text"}  # where a backslash and a digit stand for a part of what was found
STDIN = {"to_json", "to_nice_json"}  # or a file of the role
UNIT = {"one_word", "unit_value", "unit_text", "unit_env", "int"}
COMPUTED = {
    "ansible_managed", "role_path", "playbook_dir", "ansible_facts", "ansible_check_mode",
    # From this repository's own pins and files, or from a command of the play.
    "notify_cis_scan_cache", "notify_crash_record_addr", "notify_crash_record_mem_size_hex", "notify_crash_record_record_bytes",
    "notify_crash_record_console_bytes", "notify_crash_record_cmdline", "notify_crash_record_modprobe_options",
    "deploy_age_public_key", "deploy_engine_version", "deploy_engine_sha256", "host_apply_ansible_core_version",
    # bootstrap.yml refuses a name that is not a plain hostname before it writes it.
    "server_hostname",
}
# Left as they are here, with the reason.
SKIPPED = {
    ("ansible/audit-all.yml", "Write bundle INDEX"),  # a report for a reader
    ("ansible/audit-all.yml", "Run evidence captures"),  # the playbook's own list of commands
    ("ansible/tasks/site-record-applied.yml", "Record the scaffold commit applied by this play"),  # what git printed
    ("ansible/tasks/site-record-applied.yml", "Record the server repo commit applied by this play"),  # what git printed
}
WRITERS = {"copy": ("content",), "lineinfile": ("line",), "blockinfile": ("block",), "replace": ("replace",), "ini_file": ("value",),
           "cron": ("job",), "shell": ("cmd", "_raw_params", "stdin"), "command": ("cmd", "_raw_params", "stdin"), "raw": ("_raw_params",), "script": ("cmd", "_raw_params")}


def safe(node, allowed, known):
    """Whether the expression NODE ends in a filter that writes one value."""
    if isinstance(node, (nodes.Const, nodes.TemplateData)):
        return True
    if isinstance(node, nodes.Call):  # a file of this repository
        return (isinstance(node.node, nodes.Name) and node.node.name == "lookup" and len(node.args) == 2 and not node.kwargs
                and isinstance(node.args[0], nodes.Const) and node.args[0].value in ("file", "ansible.builtin.file")
                and safe(node.args[1], set(), known))
    if isinstance(node, nodes.Filter):
        if node.name in allowed:
            return True
        if node.name == "join" and isinstance(node.node, nodes.Filter) and node.node.name == "map":
            return bool(node.node.args) and isinstance(node.node.args[0], nodes.Const) and node.node.args[0].value in allowed
        return node.name in ("trim", "default", "string", "lower") and safe(node.node, allowed, known) and all(safe(a, allowed, known) for a in node.args)
    if isinstance(node, nodes.CondExpr):
        return safe(node.expr1, allowed, known) and (node.expr2 is None or safe(node.expr2, allowed, known))
    if isinstance(node, nodes.Concat):
        return all(safe(n, allowed, known) for n in node.nodes)
    if isinstance(node, nodes.Name):
        return node.name in known
    if isinstance(node, (nodes.Getattr, nodes.Getitem)):
        return safe(node.node, allowed, known)
    if isinstance(node, (nodes.Mul, nodes.Add, nodes.Sub, nodes.FloorDiv)):
        return safe(node.left, allowed, known) and safe(node.right, allowed, known)
    return False


def tasks(node):
    if isinstance(node, list):
        for x in node:
            yield from tasks(x)
    elif isinstance(node, dict):
        yield node
        for key in ("block", "rescue", "always", "tasks", "pre_tasks", "post_tasks", "handlers"):
            if key in node and isinstance(node[key], list):
                yield from tasks(node[key])


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, (list, dict)):
        for x in node.values() if isinstance(node, dict) else node:
            yield from strings(x)


def inline_faults(task):
    out = []
    # The entries of a loop that the task spells out are held to the same rule.
    loop = task.get("loop", task.get("with_items"))
    named = re.fullmatch(r"\{\{\s*(\w+)\s*\}\}", loop) if isinstance(loop, str) else None
    loop = FIXED.get(named.group(1), loop) if named else loop
    spelt = isinstance(loop, (list, dict))
    known = COMPUTED | ({task.get("loop_control", {}).get("loop_var", "item")} if spelt else set())
    for key, value in task.items():
        module = key.rsplit(".", 1)[-1]
        if module not in WRITERS:
            continue
        args = {**(value if isinstance(value, dict) else {"_raw_params": value}), **(task.get("args") or {})}
        where = str(args.get("dest") or args.get("path") or "")
        allowed = SHELL if module in ("shell", "command", "raw", "script") else UNIT if "/systemd/" in where else ANY
        if module == "replace" or args.get("backrefs"):
            allowed = REPLACEMENT
        # A setting may not choose the file: the role names the ones it writes.
        chosen = re.fullmatch(r"\{\{\s*(item|" + "|".join(map(re.escape, DEFAULTS)) + r")\b(?![^{}]*\bone_of\b)[^{}]*\}\}", where, re.S)
        if chosen and not (chosen.group(1) == "item" and (spelt or not set(DEFAULTS) & set(re.findall(r"\w+", str(loop))))):
            out.append(f"{task.get('name')}: a setting names the file that is written; use one_of")
        fields = [(field, args.get(field)) for field in WRITERS[module]]
        if spelt and any("item" in str(text) for _, text in fields):
            fields += [("loop", text) for text in strings(loop)]
        for field, text in fields:
            allowed_here = STDIN if field == "stdin" else allowed
            if not isinstance(text, str) or "{" not in text:
                continue
            for output in ENV.parse(text).find_all(nodes.Output):
                for node in output.nodes:
                    if isinstance(node, nodes.TemplateData):
                        continue
                    if not safe(node, allowed_here, known):
                        names = ", ".join(sorted({n.name for n in node.find_all(nodes.Name)} | ({node.name} if isinstance(node, nodes.Name) else set())))
                        out.append(f"{task.get('name')}: {field} writes {names} without a filter from {sorted(allowed_here)}")
    return out


class Inline(unittest.TestCase):
    def test_every_task_that_writes_text_names_a_filter(self):
        seen = 0
        for path in sorted(glob.glob(os.path.join(ROOT, "ansible/**/*.yml"), recursive=True)):
            name = os.path.relpath(path, ROOT)
            if "/collections/" in name:
                continue
            with open(path, encoding="utf-8") as f:
                found = [t for doc in yaml.load_all(f, Loader) for t in tasks(doc)]
            seen += len(found)
            with self.subTest(name):
                self.assertEqual([x for t in found if (name, t.get("name")) not in SKIPPED for x in inline_faults(t)], [])
        self.assertGreater(seen, 300)

    def test_a_task_without_a_filter_is_found(self):
        for task in ({"copy": {"dest": "/etc/a", "content": "A={{ new_setting }}"}}, {"ansible.builtin.command": "run {{ new_setting }}"},
                     {"shell": {"cmd": "run {{ new_setting | one_line }}"}}, {"copy": {"dest": "/etc/systemd/a", "content": "A={{ new_setting | quote }}"}},
                     {"shell": "run {{ new_list | join(' ') }}"}, {"command": {"argv": ["awk"], "stdin": "{{ new_setting | quote }}"}},
                     {"command": "awk", "args": {"stdin": "{{ new_setting }}"}}, {"replace": {"path": "/etc/a", "replace": "{{ new_setting | one_line }}"}},
                     {"lineinfile": {"path": "/etc/a", "backrefs": True, "line": "{{ new_setting | one_line }}"}},
                     {"copy": {"dest": "{{ item.file }}", "content": "a"}, "loop": "{{ firewall_ufw_drop_default_lines }}"},
                     {"copy": {"dest": "{{ log_export_state_dir }}", "content": "a"}}):
            self.assertNotEqual(inline_faults(task), [], task)
        for task in ({"command": {"argv": ["run", "{{ new_setting }}"]}}, {"shell": "run {{ new_list | map('quote') | join(' ') }}"},
                     {"command": {"argv": ["awk"], "stdin": "{{ lookup('file', 'a.awk') }}"}},
                     {"replace": {"path": "/etc/a", "replace": "# {{ new_setting | re_text }}"}},
                     {"copy": {"dest": "{{ item.file | one_of(['/etc/a']) }}", "content": "a"}, "loop": "{{ firewall_ufw_drop_default_lines }}"}):
            self.assertEqual(inline_faults(task), [], task)


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)

if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
