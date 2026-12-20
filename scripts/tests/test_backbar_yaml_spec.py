#!/usr/bin/env python3
"""Check the shared examples of backbar.yaml version 1 against its schemas.

    python3 scripts/tests/test_backbar_yaml_spec.py

spec/backbar-yaml/v1/ holds the definition, two JSON Schemas and examples.
Every example's first line says who judges it:

    # check: schema | file | tool

"schema": the JSON Schema decides it. "file": the file check decides it from
backbar.yaml alone, so Circuit and Machine both do. "tool": only Machine can,
because the verdict needs the decisions file or the server. Each example
under examples/valid/ must pass its schema, and is marked file or tool. Each
example under examples/invalid/ has a second line that names the rule it
breaks:

    # breaks: <the rule, with its section>

An invalid example marked "schema" must fail its schema; one marked "file"
or "tool" must pass it, and check-backbar.py must refuse it. The schema is
chosen by the file name: *.backbar.yaml for backbar.yaml, and
*.backbar-decisions.yaml for backbar-decisions.yaml.

Exercise Machine's schema reader even without jsonschema installed. Check
also that the shared patterns use no lookaround, which Circuit cannot read.
When jsonschema is installed, the test also runs it and requires the same
verdict for every example.

Patterns are read as ECMA-262 reads them, which JSON Schema requires: "$"
matches only at the end of the string. Python's re also lets "$" match before
a final newline, so Machine reads each "$" anchor as "\\Z". jsonschema
uses re as it is, and accepts a value such as "/**\\n". An invalid example that
records this with the line "# known-gap: jsonschema-dollar" may pass
jsonschema while Machine refuses it; the test reports each such case
rather than failing on the disagreement.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "spec" / "backbar-yaml" / "v1"
spec = importlib.util.spec_from_file_location("backbarlib", ROOT / "scripts" / "server" / "backbarlib.py")
lib = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lib)


class UniqueKeyLoader(yaml.SafeLoader):
    """A safe loader that refuses a duplicate key (A7)."""


def _mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


class SharedValidator(lib.Validator):
    """Check portability to Circuit as Machine visits each subschema."""

    def check_keywords(self, node, where="#"):
        super().check_keywords(node, where)
        if isinstance(node, dict) and re.search(r"\(\?<?[=!]", node.get("pattern", "")):
            raise ValueError(f"{where}: Circuit cannot read a lookaround in a pattern")


def schema_for(path: Path) -> str:
    if path.name.endswith("." + lib.DECLARATION):
        return "backbar"
    if path.name.endswith("." + lib.DECISIONS):
        return "decisions"
    raise AssertionError(f"{path.name}: the name ends in neither .backbar.yaml "
                         "nor .backbar-decisions.yaml")


def header(path: Path) -> dict[str, str]:
    """The leading # key: value comment lines of an example."""
    fields = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^#\s*(breaks|check|known-gap):\s*(.*\S)\s*$", line)
        if match:
            fields.setdefault(match.group(1), match.group(2))
        elif not line.startswith("#"):
            break
    return fields


THIRD_PARTY_FORMS = ("login", "websocket", "max_body")
POSTGRES_IMAGE = re.compile(r"^(docker\.io/)?(library/)?postgres([:@]|$)")
SETTING_REF = re.compile(r"\$\{([^}]*)\}")


def single_file_problems(app: dict) -> list[str]:
    """The rules of backbar.yaml that need more than the schema but only one
    file: each a check that backbar lint makes. A pair example's backbar.yaml
    must pass them, so that the pair fails only on the pairing."""
    problems = []
    roles = {r["name"] for r in app.get("roles", [])}
    for route in app.get("routes", []):
        who = route["who"]
        if who not in ("user", "public", "webhook", "platform") and who not in roles:
            problems.append(f"route {route['path']}: who {who!r} is not a declared role (A3)")
    third_party = (app.get("outbound") == "any"
                   or any(k in app for k in THIRD_PARTY_FORMS)
                   or any(r["methods"] == ["any"] for r in app.get("routes", [])))
    if third_party:
        for route in app.get("routes", []):
            if route["path"] == "/**" and route["who"] != "public" and route["methods"] != ["any"]:
                problems.append("a third-party product's whole-site rule is /** with [any] (A4)")
    settings = {s["name"] for s in app.get("settings", [])}
    envs = [app.get("run", {}).get("environment", {})]
    envs += [s.get("environment", {}) for s in app.get("services", [])]
    for env in envs:
        for value in env.values():
            for name in SETTING_REF.findall(value):
                if name not in settings and name != "BACKBAR_PROXY_ADDRESS":
                    problems.append(f"${{{name}}} is not a declared setting or BACKBAR_PROXY_ADDRESS (A2.1, A5, A6)")
    for service in app.get("services", []):
        if POSTGRES_IMAGE.search(service["image"]):
            if "POSTGRES_DB" not in service.get("environment", {}):
                problems.append(f"service {service['name']}: PostgreSQL needs POSTGRES_DB (A5)")
    return problems


class BackbarYamlSpecTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validator = SharedValidator(SPEC)
        cls.schemas = cls.validator.schemas
        try:
            import jsonschema
            from referencing import Registry, Resource
        except ImportError:
            cls.reference = None
        else:
            registry = Registry().with_resources(
                (s["$id"], Resource.from_contents(s)) for s in cls.schemas.values())
            cls.reference = {
                name: jsonschema.Draft202012Validator(
                    s, registry=registry,
                    format_checker=None)
                for name, s in cls.schemas.items()}
            for s in cls.schemas.values():
                jsonschema.Draft202012Validator.check_schema(s)

    known_gaps: list[str] = []

    def verdict(self, path: Path, data) -> list[str]:
        name = schema_for(path)
        errors = self.validator.validate(data, name)
        if self.reference is not None:
            reference = [e.message for e in self.reference[name].iter_errors(data)]
            if (errors and not reference
                    and header(path).get("known-gap") == "jsonschema-dollar"):
                self.known_gaps.append(path.name)
                return errors
            self.assertEqual(bool(errors), bool(reference),
                             f"{path.name}: Machine and jsonschema disagree: "
                             f"{errors or reference}")
        return errors

    def test_schemas_use_only_supported_keywords(self):
        for name, schema in self.schemas.items():
            with self.subTest(schema=name):
                self.validator.check_keywords(schema)

    def test_shared_patterns_refuse_lookaround(self):
        for pattern in (r"/(?![.])", r"(?=a)b", r"(?<=a)b", r"(?<!a)b"):
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ValueError, "lookaround"):
                self.validator.check_keywords({"pattern": pattern})
            with self.subTest(nested=pattern), self.assertRaisesRegex(ValueError, "lookaround"):
                self.validator.check_keywords({"anyOf": [True, {"pattern": pattern}]})

    def test_storage_folder_segments(self):
        schema = self.schemas["backbar"]
        for segment in (".", "..", "...", ".tmp", "..tmp", "a.", "a..", ".a.b", "tmp"):
            for path in (f"/{segment}", f"/{segment}/data", f"/app/{segment}/data", f"/app/{segment}"):
                with self.subTest(path=path):
                    errors = self.validator.errors(path, schema["$defs"]["folder"], schema["$id"])
                    self.assertEqual(bool(errors), segment in (".", ".."), errors)

    def test_every_example_begins_with_its_check(self):
        for path in sorted((SPEC / "examples").rglob("*.yaml")):
            with self.subTest(example=path.name):
                first = path.read_text(encoding="utf-8").split("\n", 1)[0]
                self.assertRegex(first, r"^# check: (schema|file|tool)$",
                                 f"{path.name}: the first line must be '# check: schema', 'file' or 'tool'")
                if "invalid" in path.parts:
                    second = path.read_text(encoding="utf-8").split("\n", 2)[1]
                    self.assertTrue(second.startswith("# breaks: "), f"{path.name}: the second line must be '# breaks:'")
                else:
                    self.assertIn(header(path).get("check"), ("file", "tool"),
                                  f"{path.name}: a valid example is marked file or tool")

    def test_valid_examples_pass(self):
        paths = sorted((SPEC / "examples" / "valid").rglob("*.yaml"))
        self.assertGreater(len(paths), 0)
        for path in paths:
            with self.subTest(example=path.name):
                data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
                self.assertEqual(self.verdict(path, data), [])

    def test_invalid_examples_fail(self):
        paths = sorted((SPEC / "examples" / "invalid").rglob("*.yaml"))
        self.assertGreater(len(paths), 0)
        for path in paths:
            with self.subTest(example=path.name):
                fields = header(path)
                self.assertIn("breaks", fields, f"{path.name}: no '# breaks:' line")
                self.assertIn(fields.get("check"), ("schema", "file", "tool"),
                              f"{path.name}: '# check:' must be schema, file or tool")
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                errors = self.verdict(path, data)
                if fields["check"] == "schema":
                    self.assertNotEqual(errors, [], f"{path.name}: the schema accepted it")
                else:
                    self.assertEqual(errors, [], f"{path.name} is marked {fields['check']}, "
                                     "but the schema already refuses it; mark it schema")

    def test_dollar_is_the_end_of_the_string(self):
        pattern = self.validator.pattern
        self.assertIsNone(pattern("^a$").search("a\n"))
        self.assertIsNotNone(pattern("^a$|^b$").search("b"))
        self.assertEqual(pattern(r"^\$x$").pattern, r"^\$x\Z")
        self.assertIsNotNone(pattern("^[$]$").search("$"))

    @classmethod
    def tearDownClass(cls):
        for name in sorted(set(cls.known_gaps)):
            print(f"known jsonschema gap: {name} passes jsonschema, whose \"$\" "
                  "matches before a final newline", file=sys.stderr)

    def test_single_file_checks_accept_every_valid_example(self):
        for path in sorted((SPEC / "examples" / "valid").rglob("*.backbar.yaml")):
            with self.subTest(example=path.name):
                data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
                self.assertEqual(single_file_problems(data), [])

    def test_each_pair_fails_only_on_the_pairing(self):
        paths = sorted((SPEC / "examples" / "invalid").glob("pair-*.backbar.yaml"))
        self.assertGreater(len(paths), 0)
        for path in paths:
            with self.subTest(example=path.name):
                self.assertTrue(path.with_name(path.name.replace(".backbar.yaml", ".backbar-decisions.yaml")).is_file(),
                                f"{path.name}: the pair has no decisions file")
                data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
                schema = self.schemas["backbar"]
                self.assertEqual(self.validator.errors(data, schema, schema["$id"]), [])
                self.assertEqual(single_file_problems(data), [],
                                 f"{path.name}: the backbar.yaml half fails on its own")

    def test_validator_refuses_an_unknown_keyword(self):
        with self.assertRaises(ValueError):
            self.validator.check_keywords({"type": "object", "minProperties": 1})


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
