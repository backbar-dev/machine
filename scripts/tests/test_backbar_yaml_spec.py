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

Machine's CI has no jsonschema package, so this test carries a small
validator for the draft 2020-12 keywords the two schemas use. The validator
refuses any other keyword, so the schemas cannot use one that goes unchecked.
When jsonschema is installed, the test also runs it and requires the same
verdict for every example.

Patterns are read as ECMA-262 reads them, which JSON Schema requires: "$"
matches only at the end of the string. Python's re also lets "$" match before
a final newline, so this validator reads each "$" anchor as "\\Z". jsonschema
uses re as it is, and accepts a value such as "/**\\n". An invalid example that
records this with the line "# known-gap: jsonschema-dollar" may pass
jsonschema while this validator refuses it; the test reports each such case
rather than failing on the disagreement.
"""

from __future__ import annotations

import functools
import json
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "spec" / "backbar-yaml" / "v1"
SCHEMAS = {
    ".backbar.yaml": "backbar.schema.json",
    ".backbar-decisions.yaml": "backbar-decisions.schema.json",
}

ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description"}
KEYWORDS = ANNOTATIONS | {
    "$defs", "$ref", "type", "enum", "const", "required", "properties",
    "additionalProperties", "propertyNames", "items", "prefixItems",
    "minItems", "maxItems", "uniqueItems", "contains", "pattern", "minLength", "maxLength", "minimum", "maximum",
    "allOf", "anyOf", "not", "if", "then", "else",
}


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


class Validator:
    """The draft 2020-12 keywords the two schemas use, and no others."""

    def __init__(self, schemas: dict[str, dict]):
        self.by_id = {s["$id"]: s for s in schemas.values()}

    def check_keywords(self, node, where="#"):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            raise ValueError(f"{where}: a schema must be an object")
        for key, value in node.items():
            if key not in KEYWORDS:
                raise ValueError(f"{where}: keyword {key!r} is not supported")
            # Circuit reads these same schemas with Go's regexp package.
            if key == "pattern" and re.search(r"\(\?<?[=!]", value):
                raise ValueError(f"{where}: Circuit cannot read a lookaround in a pattern")
            if key in ("$defs", "properties"):
                for name, sub in value.items():
                    self.check_keywords(sub, f"{where}/{key}/{name}")
            elif key in ("allOf", "anyOf", "prefixItems"):
                for i, sub in enumerate(value):
                    self.check_keywords(sub, f"{where}/{key}/{i}")
            elif key in ("additionalProperties", "propertyNames", "items",
                         "contains", "not", "if", "then", "else"):
                self.check_keywords(value, f"{where}/{key}")

    def resolve(self, ref: str, base: str) -> tuple[dict, str]:
        target, _, fragment = ref.partition("#")
        if target:
            base = base.rsplit("/", 1)[0] + "/" + target
        node = self.by_id[base]
        for part in [p for p in fragment.split("/") if p]:
            node = node[part]
        return node, base

    def errors(self, instance, schema, base, path="$"):
        if schema is True:
            return []
        if schema is False:
            return [f"{path}: no value is allowed here"]
        out = []
        if "$ref" in schema:
            target, target_base = self.resolve(schema["$ref"], base)
            out += self.errors(instance, target, target_base, path)
        if "type" in schema and not _is_type(instance, schema["type"]):
            return out + [f"{path}: expected {schema['type']}"]
        if "enum" in schema and not any(_same(instance, v) for v in schema["enum"]):
            out.append(f"{path}: {instance!r} is not one of {schema['enum']}")
        if "const" in schema and not _same(instance, schema["const"]):
            out.append(f"{path}: expected {schema['const']!r}")
        if isinstance(instance, str):
            if len(instance) < schema.get("minLength", 0):
                out.append(f"{path}: too short")
            if "maxLength" in schema and len(instance) > schema["maxLength"]:
                out.append(f"{path}: longer than {schema['maxLength']} characters")
            if "pattern" in schema and not re.search(ecma(schema["pattern"]), instance):
                out.append(f"{path}: {instance!r} does not match {schema['pattern']}")
        if _is_type(instance, "number"):
            if "minimum" in schema and instance < schema["minimum"]:
                out.append(f"{path}: below {schema['minimum']}")
            if "maximum" in schema and instance > schema["maximum"]:
                out.append(f"{path}: above {schema['maximum']}")
        if isinstance(instance, dict):
            for key in schema.get("required", []):
                if key not in instance:
                    out.append(f"{path}: {key!r} is required")
            props = schema.get("properties", {})
            for key, value in instance.items():
                where = f"{path}.{key}"
                if "propertyNames" in schema:
                    out += self.errors(key, schema["propertyNames"], base, f"{where} (name)")
                if key in props:
                    out += self.errors(value, props[key], base, where)
                elif "additionalProperties" in schema:
                    extra = schema["additionalProperties"]
                    if extra is False:
                        out.append(f"{path}: unknown key {key!r}")
                    else:
                        out += self.errors(value, extra, base, where)
        if isinstance(instance, list):
            if len(instance) < schema.get("minItems", 0):
                out.append(f"{path}: needs at least {schema['minItems']} items")
            if len(instance) > schema.get("maxItems", len(instance)):
                out.append(f"{path}: has more than {schema['maxItems']} items")
            if schema.get("uniqueItems"):
                seen = [json.dumps(v, sort_keys=True) for v in instance]
                if len(seen) != len(set(seen)):
                    out.append(f"{path}: items are not unique")
            prefix = schema.get("prefixItems", [])
            for i, (item, sub) in enumerate(zip(instance, prefix)):
                out += self.errors(item, sub, base, f"{path}[{i}]")
            if "items" in schema:
                for i, item in enumerate(instance[len(prefix):], start=len(prefix)):
                    out += self.errors(item, schema["items"], base, f"{path}[{i}]")
            if "contains" in schema and not any(
                    not self.errors(item, schema["contains"], base) for item in instance):
                out.append(f"{path}: contains no matching item")
        for sub in schema.get("allOf", []):
            out += self.errors(instance, sub, base, path)
        if "anyOf" in schema and all(
                self.errors(instance, sub, base, path) for sub in schema["anyOf"]):
            out.append(f"{path}: matches none of the allowed forms")
        if "not" in schema and not self.errors(instance, schema["not"], base, path):
            out.append(f"{path}: matches a form that is refused")
        if "if" in schema:
            if not self.errors(instance, schema["if"], base, path):
                if "then" in schema:
                    out += self.errors(instance, schema["then"], base, path)
            elif "else" in schema:
                out += self.errors(instance, schema["else"], base, path)
        return out


def _is_type(value, name) -> bool:
    if isinstance(name, list):
        return any(_is_type(value, n) for n in name)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, {
        "string": str, "boolean": bool, "object": dict, "array": list,
        "null": type(None)}[name])


def _same(a, b) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def schema_for(path: Path) -> str:
    for suffix, name in SCHEMAS.items():
        if path.name.endswith(suffix):
            return name
    raise AssertionError(f"{path.name}: the name ends in neither .backbar.yaml "
                         "nor .backbar-decisions.yaml")


@functools.lru_cache(maxsize=None)
def ecma(pattern: str) -> str:
    """A pattern with each "$" anchor read as the end of the string, as in
    ECMA-262. The schemas use "$" only as an anchor, never in a class."""
    return re.sub(r"(?<!\\)\$", r"\\Z", pattern)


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
    third_party = (app.get("browser") == "own" or app.get("outbound") == "any"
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
        cls.schemas = {name: json.loads((SPEC / name).read_text(encoding="utf-8"))
                       for name in SCHEMAS.values()}
        cls.validator = Validator(cls.schemas)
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
        schema = self.schemas[name]
        errors = self.validator.errors(data, schema, schema["$id"])
        if self.reference is not None:
            reference = [e.message for e in self.reference[name].iter_errors(data)]
            if (errors and not reference
                    and header(path).get("known-gap") == "jsonschema-dollar"):
                self.known_gaps.append(path.name)
                return errors
            self.assertEqual(bool(errors), bool(reference),
                             f"{path.name}: this test's validator and jsonschema disagree: "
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

    def test_storage_folder_segments(self):
        schema = self.schemas["backbar.schema.json"]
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
        self.assertIsNone(re.search(ecma("^a$"), "a\n"))
        self.assertIsNotNone(re.search(ecma("^a$|^b$"), "b"))
        self.assertEqual(ecma(r"^\$x$"), r"^\$x\Z")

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
                schema = self.schemas["backbar.schema.json"]
                self.assertEqual(self.validator.errors(data, schema, schema["$id"]), [])
                self.assertEqual(single_file_problems(data), [],
                                 f"{path.name}: the backbar.yaml half fails on its own")

    def test_validator_refuses_an_unknown_keyword(self):
        with self.assertRaises(ValueError):
            self.validator.check_keywords({"type": "object", "minProperties": 1})


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
