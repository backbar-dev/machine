"""backbarlib: read and check a copy's backbar.yaml and backbar-decisions.yaml
(spec/backbar-yaml/v1/README.md, the definition).

A copy lives in apps/<copy>/ of a server repo, with both files. This module:

  - reads each file strictly: one YAML document, no anchors, aliases or tags,
    no duplicate key, whole numbers in plain decimal (A7: "duplicate keys are
    refused"; a YAML parser would otherwise keep the last of two);
  - validates each file against its JSON Schema in spec/backbar-yaml/v1/,
    with a small validator for the draft 2020-12 keywords the schemas use,
    which refuses any other keyword so that nothing goes unchecked;
  - makes the checks the definition marks **Tool check**: those within
    backbar.yaml (roles, readers, route overlap, storage, services), those
    across the two files (each ask needs its grant, and each grant its ask),
    and those against the server (its data class, the subdomains and copies
    already on it).

Each check returns a list of messages, empty when the files pass. A message
names the key and, for an ask without a grant, the line to add.

It is imported by path (the deploy runs its checks with python3 -I), and needs
only the standard library and PyYAML, which every server has (python3-yaml).
"""
from __future__ import annotations

import io
import json
from collections import Counter
import re
import secrets
import stat
import subprocess
import tarfile
import threading
import unicodedata
from pathlib import Path

SPEC = Path(__file__).resolve().parents[2] / "spec" / "backbar-yaml" / "v1"
SCHEMA_FILES = {"backbar": "backbar.schema.json", "decisions": "backbar-decisions.schema.json"}
DECLARATION = "backbar.yaml"
DECISIONS = "backbar-decisions.yaml"
MAX_FILE = 256 << 10

# A8's defaults. Machine has no backbar-server.yaml yet, so these are fixed.
DEFAULT_MEMORY = "256m"
DEFAULT_PIDS = 128
DEFAULT_PORT = 8080
# A3: a max_body above 10m needs a grant.
MAX_BODY_UNGRANTED = 10_000_000

# The declaration, server copy and both handovers share A2.6. A service
# in a resolved stack is a different namespace. It can itself be a helper.
INIT_SUFFIX = "-init"
UID_INIT_SUFFIX = "-uid" + INIT_SUFFIX
IMAGE_INIT_SUFFIX = "-" + INIT_SUFFIX
EGRESS_PROXY = "egress"
PROXY_NET_SUFFIX, EGRESS_NET_SUFFIX, MEMBERS_NET_SUFFIX, PRIVATE_NET_SUFFIX = NETWORK_SUFFIXES = (
    "_proxy", "_egress", "_members", "_private",
)
SCAFFOLD_NAME = re.compile(rf"^(caddy{INIT_SUFFIX}|{EGRESS_PROXY}|{EGRESS_PROXY}-.*|.*{UID_INIT_SUFFIX})\Z")
EGRESS_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
MAIL_PORTS = ("465", "587")
APP_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
BAD_HYPHEN = re.compile(r"--|-$")
FORBIDDEN_APP = re.compile(
    rf"^(auth|caddy|ci-smoke|{EGRESS_PROXY})$|^(auth|caddy|deploy|{EGRESS_PROXY})-|{INIT_SUFFIX}$|{BAD_HYPHEN.pattern}"
)
# At most 18 digits, so that no integer reaches Python's limit on converting
# long numbers, and every one fits a signed 64-bit field.
PLAIN_INT = re.compile(r"^-?(0|[1-9][0-9]{0,17})\Z")
TEXT = re.compile(r"^[^\x00-\x08\x0b-\x1f\x7f]*\Z")
# A tab or line break is allowed only in these free-text fields, never in a
# name, path, host, command or any other value a later step writes into a
# configuration line.
FREE_TEXT = frozenset({"title", "purpose", "why", "label", "card_page", "description"})
LINE_BREAK = re.compile(r"[\t\n\r\x85\u2028\u2029]")
# A2.6's text form, held by every string in either file, keys included: no
# control character, no U+2028 or U+2029, no bidirectional control and no
# lone surrogate, so no text can add a line or a field to a manifest Machine
# writes, and every text can be written as UTF-8.
NOT_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
# A3 caps no list, so the tool does: checking routes grows with the square
# of their number, and no real app declares hundreds of patterns.
MAX_ROUTES = 300
REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# The last path segment of an image that runs PostgreSQL (A2.2).
POSTGRES_IMAGE = re.compile(r"^(postgres|postgresql|postgis|timescaledb(-ha)?)\Z")
# The seven capabilities a relaxed service may keep, each acting inside its
# container (A5).
CAPABILITIES = frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "SETUID", "SETGID"})
# The platform settings a value may name as ${NAME} (A2.1, A6): those
# Machine knows when it renders the copy.
PLATFORM_REFERENCES = frozenset({"BACKBAR_PROXY_ADDRESS"})
PG_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}\Z")
# POSTGRES_DB has at most 34 characters: the backup's own names add _drill
# or _pre_restore_ and a time, within PostgreSQL's 63 (A5).
PG_DATABASE = re.compile(r"^[a-z_][a-z0-9_]{0,33}\Z")
PG_RESERVED = frozenset({"postgres", "template0", "template1"})
MIN_MEMORY = 16 << 20
RANK = {"none": 0, "public": 0, "personal": 1, "health": 2}
UNSAFE_METHODS = ("PUT", "PATCH", "DELETE")
ALL_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


def expand_methods(methods) -> list[str]:
    """A route's methods with [any] written out (A3: [any] includes every
    method). GET includes HEAD, which no route names on its own."""
    return list(ALL_METHODS) if "any" in methods else list(methods)


class Refused(Exception):
    """A file this module will not read."""


def clean(text) -> str:
    """Printable ASCII, so that nothing from a file can forge a log line."""
    return re.sub(r"[^\x20-\x7e]", "?", str(text))


# --- reading ------------------------------------------------------------------

MAX_NESTING = 32          # [ and { open at once, and block levels
MAX_INDENT = 2 * MAX_NESTING + 8
MAX_FLOW = 4096           # [ ] { } in the whole text


def nesting_refusal(text: str):
    """Why a text nests too deeply to read, or None, found in one pass before
    any parser sees it: PyYAML's scanner takes quadratic time on deeply nested
    [ and { (R-1). Brackets inside quoted text count too, which errs only
    towards refusing."""
    depth = flow = 0
    for c in text:
        if c in "[{":
            depth += 1
            flow += 1
            if depth > MAX_NESTING:
                return f"it nests [ or {{ more than {MAX_NESTING} deep"
        elif c in "]}":
            # A ] in a quote, a comment or a block scalar must not let
            # real nesting after it pass (R-3).
            depth = max(depth - 1, 0)
            flow += 1
    if flow > MAX_FLOW:
        return f"it holds more than {MAX_FLOW} brackets"
    for line in text.split("\n"):
        if len(line) - len(line.lstrip(" -")) > MAX_INDENT:
            return f"it is indented more than {MAX_INDENT} columns"
    return None


def load_yaml(text: str):
    """The document as plain values. Anchors, aliases, explicit tags, a
    duplicate key, a key that is not text, more than one document and a
    number not written in plain decimal are refused."""
    try:
        import yaml
    except ImportError:
        raise Refused("reading backbar.yaml needs PyYAML, which this Python does not have "
                      "(apt install python3-yaml, or pip install pyyaml)")
    if "\r" in text:
        raise Refused("it has Windows line endings (CR LF); save it with LF line endings")
    if not TEXT.match(text):
        raise Refused("it holds control characters")
    why = nesting_refusal(text)
    if why:
        raise Refused(why)
    try:
        documents = 0
        for ev in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(ev, yaml.AliasEvent) or getattr(ev, "anchor", None):
                raise Refused("it uses a YAML anchor or alias; write each value out in full")
            if isinstance(ev, yaml.ScalarEvent) and ev.tag is not None and not any(ev.implicit):
                raise Refused(f"it uses the YAML tag {clean(ev.tag)[:40]}; write plain values")
            if isinstance(ev, (yaml.MappingStartEvent, yaml.SequenceStartEvent)) and ev.tag is not None \
                    and not ev.implicit:
                raise Refused(f"it uses the YAML tag {clean(ev.tag)[:40]}; write plain values")
            if isinstance(ev, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1:
                    raise Refused("it holds more than one YAML document")

        class Strict(yaml.SafeLoader):
            pass

        def mapping(loader, node, deep=False):
            out = {}
            for k_node, v_node in node.value:
                k = loader.construct_object(k_node, deep=True)
                if not isinstance(k, str):
                    raise Refused(f"the key {clean(k)[:40]!r} is not text")
                if k in out:
                    raise Refused(f"the key {clean(k)!r} appears twice")
                out[k] = loader.construct_object(v_node, deep=True)
            return out

        def integer(loader, node):
            if not PLAIN_INT.match(node.value):
                raise Refused(f"the number {clean(node.value)[:40]} is not written in plain decimal")
            return int(node.value)

        def refuse_kind(what):
            def construct(loader, node):
                raise Refused(f"the value {clean(node.value)[:40]} is read as {what}, which no key takes; "
                              "put it in quotes if it is text")
            return construct

        Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
        Strict.add_constructor("tag:yaml.org,2002:int", integer)
        Strict.add_constructor("tag:yaml.org,2002:float", refuse_kind("a decimal number"))
        Strict.add_constructor("tag:yaml.org,2002:timestamp", refuse_kind("a date"))
        Strict.add_constructor("tag:yaml.org,2002:binary", refuse_kind("binary data"))
        Strict.add_constructor("tag:yaml.org,2002:set", refuse_kind("a set"))
        Strict.add_constructor("tag:yaml.org,2002:merge", refuse_kind("a merge key"))
        data = yaml.load(text, Loader=Strict)
    except yaml.YAMLError as e:
        raise Refused(f"it is not valid YAML ({clean(str(e).splitlines()[0])[:120]})")
    except RecursionError:
        raise Refused("it nests too deeply")
    except (ValueError, TypeError, OverflowError) as e:
        raise Refused(f"a value could not be read ({clean(e)[:80]})")
    _no_line_breaks(data, None)
    return data


def _no_line_breaks(node, key, depth=0):
    """Refuse a control character, a line or paragraph separator, or a
    bidirectional control in any text, keys included (A2.6)."""
    if depth > 64:
        raise Refused("it nests too deeply")
    if isinstance(node, dict):
        for k, v in node.items():
            if NOT_TEXT.search(k):
                raise Refused(f"the key {clean(k)[:40]!r} holds a control character, a line break or a "
                              "bidirectional control")
            _no_line_breaks(v, k, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _no_line_breaks(v, key, depth + 1)
    elif isinstance(node, str) and NOT_TEXT.search(node):
        raise Refused(f"the value {clean(node)[:40]!r} under {clean(key)[:40]} holds a control character, a "
                      "line break or a bidirectional control, which no text may hold, free text included (A2.6)")


def read_file(path: Path):
    """A file's document, read under a size cap. Raises Refused or OSError."""
    raw = path.read_bytes()
    if len(raw) > MAX_FILE:
        raise Refused("it is larger than 256 KiB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("it is not UTF-8 text")
    return load_yaml(text)


# --- the schemas ----------------------------------------------------------------

ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description"}
KEYWORDS = ANNOTATIONS | {
    "$defs", "$ref", "type", "enum", "const", "required", "properties",
    "additionalProperties", "propertyNames", "items", "prefixItems",
    "minItems", "maxItems", "uniqueItems", "contains", "pattern", "minLength", "maxLength", "minimum", "maximum",
    "allOf", "anyOf", "not", "if", "then", "else",
}


def ecma_pattern(pattern: str) -> re.Pattern:
    """A schema pattern compiled with ECMA-262's meaning of $, the end of the
    string. Python's $ also matches before a final newline, so each $ outside
    a character class and not escaped becomes \\Z."""
    out, i, in_class = [], 0, False
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "$":
            c = r"\Z"
        out.append(c)
        i += 1
    return re.compile("".join(out))


# Nobody's promise decides whether an update is safe for the data.
REMOVED_MIGRATION = "Remove deploy.migration from backbar.yaml and delete deploy if it is empty."
DEPLOY_IN_APP = ("Remove the deploy block from backbar.yaml. "
                 "The server owner chooses deploy.strategy in backbar-decisions.yaml.")


class Validator:
    """The draft 2020-12 keywords the two schemas use, and no others. The
    same subset as scripts/tests/test_backbar_yaml_spec.py, which also
    compares its verdicts with jsonschema's when that is installed."""

    def __init__(self, spec: Path = SPEC):
        self.schemas = {kind: json.loads((spec / name).read_text(encoding="utf-8"))
                        for kind, name in SCHEMA_FILES.items()}
        self.by_id = {s["$id"]: s for s in self.schemas.values()}
        self._patterns = {}
        for s in self.schemas.values():
            self.check_keywords(s)

    def check_keywords(self, node, where="#"):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            raise ValueError(f"{where}: a schema must be an object")
        for key, value in node.items():
            if key not in KEYWORDS:
                raise ValueError(f"{where}: keyword {key!r} is not supported")
            if key in ("$defs", "properties"):
                for name, sub in value.items():
                    self.check_keywords(sub, f"{where}/{key}/{name}")
            elif key in ("allOf", "anyOf", "prefixItems"):
                for i, sub in enumerate(value):
                    self.check_keywords(sub, f"{where}/{key}/{i}")
            elif key in ("additionalProperties", "propertyNames", "items", "contains", "not", "if", "then", "else"):
                self.check_keywords(value, f"{where}/{key}")

    def pattern(self, text: str) -> re.Pattern:
        if text not in self._patterns:
            self._patterns[text] = ecma_pattern(text)
        return self._patterns[text]

    def validate(self, instance, kind: str) -> list[str]:
        schema = self.schemas[kind]
        if kind == "backbar" and isinstance(instance, dict):
            deploy = instance.get("deploy")
            if isinstance(deploy, dict) and "migration" in deploy:
                rest = {k: v for k, v in instance.items() if k != "deploy"}
                left = {k: v for k, v in deploy.items() if k != "migration"}
                return [REMOVED_MIGRATION] + self.validate({**rest, "deploy": left} if left else rest, kind)
        errors = self.errors(instance, schema, schema["$id"])
        if kind == "backbar":
            return [DEPLOY_IN_APP if e == "$: unknown key 'deploy'" else e for e in errors]
        return errors

    def resolve(self, ref, base):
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
            out.append(f"{path}: {clean(instance)[:60]!r} is not one of {schema['enum']}")
        if "const" in schema and not _same(instance, schema["const"]):
            out.append(f"{path}: expected {schema['const']!r}")
        if isinstance(instance, str):
            if len(instance) < schema.get("minLength", 0):
                out.append(f"{path}: too short")
            if "maxLength" in schema and len(instance) > schema["maxLength"]:
                out.append(f"{path}: longer than {schema['maxLength']} characters")
            if "pattern" in schema and not self.pattern(schema["pattern"]).search(instance):
                out.append(f"{path}: {clean(instance)[:60]!r} is not of the allowed form")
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
                where = f"{path}.{clean(key)[:40]}"
                if "propertyNames" in schema:
                    out += self.errors(key, schema["propertyNames"], base, f"{where} (name)")
                if key in props:
                    out += self.errors(value, props[key], base, where)
                elif "additionalProperties" in schema:
                    extra = schema["additionalProperties"]
                    if extra is False:
                        out.append(f"{path}: unknown key {clean(key)[:40]!r}")
                    else:
                        out += self.errors(value, extra, base, where)
        if isinstance(instance, list):
            if len(instance) < schema.get("minItems", 0):
                out.append(f"{path}: needs at least {schema['minItems']} items")
            if len(instance) > schema.get("maxItems", len(instance)):
                out.append(f"{path}: has more than {schema['maxItems']} items")
            if schema.get("uniqueItems"):
                seen = [json.dumps(v, sort_keys=True, default=repr) for v in instance]
                if len(seen) != len(set(seen)):
                    out.append(f"{path}: items are not unique")
            prefix = schema.get("prefixItems", [])
            for i, (item, sub) in enumerate(zip(instance, prefix)):
                out += self.errors(item, sub, base, f"{path}[{i}]")
            if "items" in schema:
                for i, item in enumerate(instance[len(prefix):], start=len(prefix)):
                    out += self.errors(item, schema["items"], base, f"{path}[{i}]")
            if "contains" in schema and not any(not self.errors(item, schema["contains"], base) for item in instance):
                out.append(f"{path}: contains no matching item")
        for sub in schema.get("allOf", []):
            out += self.errors(instance, sub, base, path)
        if "anyOf" in schema and all(self.errors(instance, sub, base, path) for sub in schema["anyOf"]):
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
    return isinstance(value, {"string": str, "boolean": bool, "object": dict, "array": list,
                              "null": type(None)}[name])


def _same(a, b) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


# --- sizes -----------------------------------------------------------------------

def size_bytes(size: str) -> int:
    """A size (A2.6) in bytes. Sizes are decimal: k is 1,000 bytes."""
    return int(size[:-1]) * {"k": 1000, "m": 1000_000, "g": 1000_000_000}[size[-1]]


def memory_bytes(memory: str) -> int:
    """A memory size (A2.6) in bytes. Memory sizes are binary, as Docker reads
    them: k is 1,024 bytes."""
    return int(memory[:-1]) << {"k": 10, "m": 20, "g": 30}[memory[-1]]


def image_repository(image: str) -> str:
    """The last part of an image's repository: postgres for
    docker.io/library/postgres:16-alpine@sha256:..."""
    return image.split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0]


# Why passwd_uid() has no answer. The first is the image's own doing. After the
# others the image has not been read, and another computer may know more.
NO_PLAIN_UID = "the image's list of users does not give it a plain number"
IMAGE_ABSENT = "the image is not on this computer"
NO_ANSWER = "Docker did not answer in time"
NOT_READ = "Docker could not read the image"
PASSWD_LIMIT = 1 << 20
DOCKER_WAIT = 60


def passwd_uid(image: str, name: str) -> tuple[int | None, str]:
    """The uid of a user name in an image's own /etc/passwd, or None and the
    reason. The file is read from a container that is created and never
    started. Whatever is not plainly readable has no uid here: this does not
    guess how Docker would read it."""
    if name in ("", "root"):
        return 0, ""
    names = []
    try:
        for _ in range(2):  # Docker can be slow once, on a small server
            names.append("vps-name-look-up-" + secrets.token_hex(8))
            try:
                return _passwd_uid(image, name, names[-1])
            except subprocess.TimeoutExpired:
                _remove_containers(names)
            except OSError:
                return None, NOT_READ
        return None, NO_ANSWER
    finally:
        _remove_containers(names)


def _remove_containers(names):
    """Remove the look-up's containers and the volumes that the image gave
    them. By name, because a create that ran out of time gave no ID."""
    try:
        subprocess.run(["docker", "rm", "-f", "-v", *names], capture_output=True, timeout=DOCKER_WAIT)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _passwd_uid(image, name, container):
    # An entrypoint is named so that an image with none can still be created.
    c = subprocess.run(["docker", "create", "--pull", "never", "--name", container, "--network", "none",
                        "--entrypoint", "/nonexistent", "--", image], capture_output=True, timeout=DOCKER_WAIT)
    if c.returncode != 0:
        return None, IMAGE_ABSENT if b"no such image" in c.stderr.lower() else NOT_READ
    # -L: in some images the file is a link.
    p = subprocess.Popen(["docker", "cp", "-L", f"{container}:/etc/passwd", "-"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    late = threading.Event()
    clock = threading.Timer(DOCKER_WAIT, lambda: (late.set(), p.kill()))
    clock.start()
    try:
        data = p.stdout.read(PASSWD_LIMIT + 1)
    finally:
        clock.cancel()
        p.kill()
        p.stdout.close()
        p.wait()
    if late.is_set():
        raise subprocess.TimeoutExpired("docker cp", DOCKER_WAIT)
    if len(data) > PASSWD_LIMIT:
        return None, NO_PLAIN_UID
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            first = t.next()
            if first is None or not first.isreg():
                return None, NO_PLAIN_UID
            text = t.extractfile(first).read(PASSWD_LIMIT).decode("utf-8")
    except (tarfile.TarError, ValueError, EOFError):  # ValueError: not UTF-8
        return None, NO_PLAIN_UID
    uid = plain_uid(text, name)
    return uid, "" if uid is not None else NO_PLAIN_UID


def plain_uid(passwd: str, name: str) -> int | None:
    """The uid that the first line for this name gives, if the file has no
    control character and the line's uid is a plain number that Docker takes."""
    if any(unicodedata.category(ch) == "Cc" and ch not in "\t\n\r" for ch in passwd):
        return None
    for line in passwd.split("\n"):
        f = line.strip().split(":")
        if f[0] == name:
            plain = len(f) > 2 and line.startswith(name) and re.fullmatch(r"0|[1-9][0-9]{0,9}", f[2])
            return int(f[2]) if plain and int(f[2]) < 1 << 31 else None
    return None


# A2.2's known database engines: the last component of an image's
# repository, after any registry and before the tag, is one of these names
# or begins with one of these prefixes. Neither files nor sqlite may back up
# such a container's folders, and it declares no cache folder. One with no
# data folder keeps nothing, which is allowed.
DATABASE_ENGINES = frozenset({
    "postgres", "postgresql", "postgis", "timescaledb", "pgvector", "mariadb", "mysql", "mysql-server",
    "community-server", "percona", "percona-server", "mongo", "mongodb", "mongodb-community-server",
    "mongodb-enterprise-server", "redis", "redis-stack", "redis-stack-server", "valkey", "keydb", "dragonfly",
    "couchdb", "cassandra", "neo4j", "influxdb", "clickhouse-server", "elasticsearch", "opensearch", "cockroach",
})
DATABASE_ENGINE_PREFIXES = ("postgres-", "postgresql-", "mariadb-", "mysql-", "mongodb-", "redis-", "percona-")


def repository_name(image: str) -> str:
    """The last component of an image's repository, after any registry and
    before the tag: postgres for ghcr.io/immich-app/postgres:14, and for
    localhost:5000/postgres:16@sha256:..."""
    name = image.split("@", 1)[0].rsplit("/", 1)[-1]
    return name.split(":", 1)[0]


def is_database_engine(image: str) -> bool:
    name = repository_name(image)
    return name in DATABASE_ENGINES or name.startswith(DATABASE_ENGINE_PREFIXES)


# --- route patterns (A3) ------------------------------------------------------------

def is_role_route(route) -> bool:
    return route["who"] not in ("public", "webhook")


FRAMABLE_PRODUCT = ("A third-party product cannot ask browser.framable in version 1. "
                    "Remove browser.framable from backbar.yaml, and its grant from backbar-decisions.yaml (A2.5).")


# --- the checks within backbar.yaml ---------------------------------------------------

def check_declaration(d) -> list[str]:
    """The Tool checks of backbar.yaml on its own. d has passed its schema."""
    out = []
    roles = {}
    for r in d.get("roles", []):
        if r["name"] in roles:
            out.append(f"roles: the role {r['name']} is declared twice.")
        roles[r["name"]] = r
    names = [s["name"] for s in d.get("settings", [])]
    for n in sorted(n for n, k in Counter(names).items() if k > 1):
        out.append(f"settings: the setting {n} is declared twice.")
    settings = set(names)
    services = [s["name"] for s in d.get("services", [])]
    for n in sorted(n for n, k in Counter(services).items() if k > 1):
        out.append(f"services: the service {n} is declared twice.")
    # A form of A4 makes the file a third-party product's, which no grant may
    # make framable, so backbar.yaml alone settles the refusal (A2.5).
    if asks_framable_as_product(d):
        out.append(FRAMABLE_PRODUCT)

    routes = d.get("routes", [])
    if len(routes) > MAX_ROUTES:
        return out + [f"routes: {len(routes)} routes are declared, and the tool reads at most {MAX_ROUTES}. "
                      "Cover related paths with one pattern."]
    for r in routes:
        who = r["who"]
        if who not in ("user", "public", "webhook", "platform") and who not in roles:
            out.append(f"routes: {r['path']} names the role {who}, which roles does not declare (A2.3).")
        if "card" in r.get("readers", []):
            out.append(f"routes: {r['path']} writes card in readers, and the author never does; Machine adds card to "
                       "the routes of a card role and of user in an app with card pages (A3).")
        if "card_page" in r and who != "user" and not roles.get(who, {}).get("card"):
            out.append(f"routes: {r['path']} carries card_page, so its who must be user or a role with card: true, "
                       "which a card can hold (A3).")
        if "readers" in r and "person" not in r["readers"]:
            out.append(f"routes: {r['path']} lists readers without person; a readers list that is given must "
                       "include person, and network and card add to the people the route admits (A3).")
    card_roles = sorted(n for n, r in roles.items() if r.get("card"))
    if card_roles and not any("card_page" in r for r in routes):
        out.append(f"roles: {', '.join(card_roles)} has card: true, and a card can be made only for an app that "
                   "declares at least one card page; add card_page to an address of the role, or remove card: true "
                   "(A3).")
    out += check_routes(routes)
    if coarse_forms(d):
        # A third-party product's whole-site rule is one route, never split
        # by method: its own forms post across the site (A4).
        site = [r for r in routes if r["path"] == "/**" and r["who"] != "public"]
        if len(site) > 1 or any(r["methods"] != ["any"] for r in site):
            out.append("routes: a third-party product's whole-site rule is one route on /** with methods: [any], and "
                       "is not split by method, because the product's own pages post across the site (A4).")

    run_env = d.get("run", {}).get("environment", {})
    for key in sorted(set(run_env) & settings):
        out.append(f"run.environment sets {key}, which settings also declares; the operator's value would be "
                   "replaced by the file's. Remove one of them (A5).")
    for key, value in sorted(run_env.items()):
        for ref in REFERENCE.findall(value):
            if ref not in settings and ref not in PLATFORM_REFERENCES:
                out.append(f"run.environment names ${{{ref}}} in {key}, which settings does not declare (A2.1).")
    memory = d.get("resources", {}).get("memory")
    if memory is not None and memory_bytes(memory) < MIN_MEMORY:
        out.append(f"resources.memory: {memory} is below 16m, the smallest ceiling (A2.6).")
    out += check_storage("storage", d.get("storage", []))
    for e in d.get("storage", []):
        if e.get("backup") == "postgres":
            out.append(f"storage: {e['path']} uses backup: postgres, which is for a folder of a service that runs "
                       "PostgreSQL; the app's own folders use files, sqlite or none (A2.2).")
    out += check_relax("the web service", d)
    for s in d.get("services", []):
        where = f"services: {s['name']}"
        entries = s.get("storage", [])
        out += check_storage(where + "'s storage", entries)
        image, base = s["image"], image_repository(s["image"])
        postgres = s["image"] != "app" and POSTGRES_IMAGE.match(base)
        if any(e.get("backup") == "postgres" for e in entries) and not postgres:
            out.append(f"{where} uses backup: postgres, which is a dump for a service that runs PostgreSQL, "
                       f"and its image {clean(image)} does not (A2.2).")
        env = s.get("environment", {})
        own_image = s["image"] != "app"
        if own_image and is_database_engine(image):
            # A2.2: a copy of an engine's files taken while it writes may not
            # restore, so files and sqlite, written or by default, never apply.
            for e in entries:
                kind, backup = e.get("kind"), e.get("backup", "files" if e.get("kind") == "data" else None)
                if kind == "cache":
                    out.append(f"{where}'s folder {e['path']} is a cache folder, and its image {clean(image)} is a "
                               "known database engine, which declares no cache folder; a Redis used only as a cache "
                               "declares the folder as data with backup: none and its grant (A2.2).")
                elif backup in ("files", "sqlite"):
                    how = f"uses backup: {backup}" if "backup" in e else "takes the default backup, files"
                    out.append(f"{where}'s folder {e['path']} {how}, and its image {clean(image)} is a known "
                               "database engine, whose files copied while it writes may not restore; state "
                               "backup: postgres where it applies, or none with its grant (A2.2).")
        if sum(e.get("backup") == "postgres" for e in entries) > 1:
            out.append(f"{where} has more than one backup: postgres folder, and a PostgreSQL service keeps its "
                       "data in one; list that folder alone (A2.2).")
        out += check_relax(where, s)
        if not own_image and ("relax" in s or "capabilities" in s):
            out.append(f"{where} runs the app's image, so it shares the web service's relax and capabilities and "
                       "declares none of its own (A5).")
        if postgres:
            name, user = env.get("POSTGRES_DB"), env.get("POSTGRES_USER", "postgres")
            if name is None or not PG_DATABASE.match(name) or not PG_IDENTIFIER.match(user):
                out.append(f"{where} runs PostgreSQL, so it must set POSTGRES_DB, and any POSTGRES_USER, to a plain "
                           "name of lower-case letters, digits and _ that does not begin with a digit, such as "
                           "POSTGRES_DB: records; the backup dumps that database by name (A5).")
            elif name in PG_RESERVED:
                out.append(f"{where} keeps its data in the database {name}, which a restore cannot replace while "
                           "the server holds it; set POSTGRES_DB to a name of the app's own, such as "
                           "POSTGRES_DB: records (A5).")
        if "memory" in s and memory_bytes(s["memory"]) < MIN_MEMORY:
            out.append(f"{where} asks for memory: {s['memory']}, below 16m, the smallest ceiling (A2.6).")
        for key, value in sorted(env.items()):
            for ref in REFERENCE.findall(value):
                if ref not in settings and ref not in PLATFORM_REFERENCES:
                    out.append(f"{where}'s environment names ${{{ref}}} in {key}, which settings does not declare (A5).")
    return out


def check_relax(where, c) -> list[str]:
    """A container's capabilities: from the seven only, and only beside
    relax: [root] (A2.3, A5)."""
    out = []
    caps = c.get("capabilities", [])
    if caps and "root" not in c.get("relax", []):
        out.append(f"{where} keeps capabilities without relax: [root], and a capability does nothing for a "
                   "container that runs as its own user; add root or remove the capabilities (A2.3, A5).")
    for cap in caps:
        if cap not in CAPABILITIES:
            out.append(f"{where} keeps the capability {clean(cap)}, and a container may keep only "
                       f"{', '.join(sorted(CAPABILITIES))} (A5).")
    return out


def volume_slug(path: str) -> str:
    """The part of a volume's name that a folder gives it, as Machine's
    renderer writes it (render-backbar-compose.py, slug)."""
    return re.sub(r"[^a-z0-9]+", "_", path.lower()).strip("_") or "root"


def check_storage(where, entries) -> list[str]:
    """Each entry is a folder, whatever its name (A2.2), listed once, and no
    two of a container's volumes take one name."""
    out, seen, slugs = [], [], {}
    for e in entries:
        path = e["path"]
        for other in seen:
            if path == other or path.startswith(other + "/") or other.startswith(path + "/"):
                out.append(f"{where}: {other} and {path} are the same folder or one holds the other; "
                           "list each folder once.")
        seen.append(path)
        if e["kind"] == "temp":
            continue
        name = volume_slug(path)
        if name in slugs and slugs[name] != path:
            out.append(f"{where}: the folders {slugs[name]} and {path} would be kept in volumes of the same "
                       f"name, which ends {name}; rename one folder (A2.2).")
        slugs.setdefault(name, path)
    return out


def check_routes(routes) -> list[str]:
    """One method per pattern (A3). The three route rules, which need the
    grants, are route_rules."""
    out = []
    by_path = {}
    for r in routes:
        by_path.setdefault(r["path"], []).append(r)
    for path, group in by_path.items():
        seen = {}
        for r in group:
            for m in expand_methods(r["methods"]):
                if m in seen:
                    out.append(f"routes: two routes for {path} both allow {m}; no method may be allowed by two "
                               "routes on one pattern, and [any] includes every method (A3).")
                seen[m] = r
    return out


def readers_of(route) -> list[str]:
    return sorted(route.get("readers", ["person"]))


# --- A3's three route rules (revision 16), as the bench's render16.file_check ---

CLASS_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
LITERAL_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+\Z")


def _stem(seg: str) -> str:
    """The stem of a final segment: its leading dots, then the text up to the
    next dot (A3, addendum 2). 'report.json' is 'report', '.all.csv' is
    '.all', '.well-known' is itself, and '*.csv' is '*'."""
    if seg in ("*", "**"):
        return seg
    if seg.startswith("*."):
        return "*"
    lead = len(seg) - len(seg.lstrip("."))
    rest = seg[lead:]
    return seg[:lead] + rest.split(".")[0] if rest else seg


def _stem_pattern(p: str) -> str:
    if p == "/":
        return p
    segs = p.strip("/").split("/")
    return "/" + "/".join(segs[:-1] + [_stem(segs[-1])])


def _contains_written(big: str, small: str) -> bool:
    """Every path of pattern small, as written, is a path of pattern big, as written."""
    b = [] if big == "/" else big.strip("/").split("/")
    t = [] if small == "/" else small.strip("/").split("/")
    for i, x in enumerate(b):
        if x == "**":
            return len(t) >= i
        if i >= len(t) or t[i] == "**":
            return False
        y = t[i]
        if x == y or x == "*":
            continue
        if x.startswith("*.") and i == len(b) - 1 and (y.endswith(x[1:]) and not y.startswith("*") or y == x):
            continue
        return False
    return len(t) == len(b)


def _class_methods(methods) -> frozenset:
    if "any" in methods:
        return CLASS_METHODS
    return frozenset(methods) | ({"HEAD"} if "GET" in methods else frozenset())


def _admits_all(a, b) -> bool:
    """Route a admits every request that route b admits (A3). A webhook
    counts as public here. Rule 3 uses _admits_all_for_post."""
    if a["who"] == "webhook":
        a = dict(a, who="public")
    if b["who"] == "webhook":
        b = dict(b, who="public")
    if b["who"] == "platform" or a["who"] == "public":
        return True
    if a["who"] == "platform":
        return False
    wider = set(readers_of(a)) >= set(readers_of(b))
    if a["who"] == b["who"]:
        return wider
    return a["who"] == "user" and b["who"] not in ("public", "user") and wider


def _admits_all_for_post(a, b) -> bool:
    """Rule 3's comparison: route a admits every request that route b
    admits, where a webhook admits only its own senders, not everyone (owner,
    16 December 2026). A public route or another webhook admits those senders."""
    if "webhook" not in (a["who"], b["who"]):
        return _admits_all(a, b)
    if b["who"] == "platform":
        return True
    if a["who"] == "webhook":
        return b["who"] == "webhook"
    return a["who"] == "public"


def _segs(p: str) -> list[str]:
    return [] if p == "/" else p.strip("/").split("/")


def pattern_kind(p: str) -> str:
    """address (literal segments), folder (literal segments, then /**), or
    wildcard (any other pattern the schema accepts) (A3)."""
    ss = _segs(p)
    if ss and ss[-1] == "**" and p == p.lower() and all(LITERAL_SEGMENT.match(x) for x in ss[:-1]):
        return "folder"
    if all(LITERAL_SEGMENT.match(x) for x in ss):
        return "address"
    return "wildcard"


def _class_alternatives(p: str):
    """A pattern's class as alternatives (segments, tail): its stem pattern,
    case folded, a format suffix allowed on the final literal, and for a
    folder also its own address, with a suffix. A segment is ("lit", text,
    suffix) or ("any",); a tail of True stands for one or more segments."""
    ss = _segs(_stem_pattern(p))
    if ss and ss[-1] == "**":
        pre = [("any",) if x == "*" else ("lit", x.lower(), False) for x in ss[:-1]]
        alts = [(pre, True), (pre, False)]
        if pre and pre[-1][0] == "lit":
            alts.append((pre[:-1] + [("lit", pre[-1][1], True)], False))
        return alts
    segs = [("any",) if x == "*" else ("lit", x.lower(), i == len(ss) - 1) for i, x in enumerate(ss)]
    return [(segs, False)]


def _segments_meet(a, b) -> bool:
    """One segment of a request path can be in both."""
    if a[0] == "any" or b[0] == "any":
        return True
    (_, x, xs), (_, y, ys) = a, b
    return x == y or (xs and y.startswith(x + ".")) or (ys and x.startswith(y + "."))


def _alternatives_meet(a, b) -> bool:
    (asg, at), (bsg, bt) = a, b
    if not at and not bt and len(asg) != len(bsg):
        return False
    if at and not bt and len(bsg) < len(asg) + 1:
        return False
    if bt and not at and len(asg) < len(bsg) + 1:
        return False
    return all(_segments_meet(x, y) for x, y in zip(asg, bsg))


def classes_meet(p: str, q: str) -> bool:
    """A3, rule 1: two patterns can name the same path, segment by segment,
    final segments compared by stem, in any case."""
    return any(_alternatives_meet(a, b) for a in _class_alternatives(p) for b in _class_alternatives(q))


def _webhook_check_errors(x):
    return [f"backbar-decisions.yaml grants the webhook {e['path']}, which must name check: app (A3)."
            for e in (x or {}).get("grants", {}).get("webhooks", []) if e.get("check") != "app"]


def _route_rule(r):
    """Every webhook has the same app check. The route rule compares who and readers."""
    return r["who"], tuple(readers_of(r))


def _is_opening(routes, r) -> bool:
    """r admits someone that a route on its pattern, or on a folder that
    contains it, does not admit (A3's one definition of an opening)."""
    return any(c is not r and _route_rule(c) != _route_rule(r) and classes_meet(r["path"], c["path"])
               and (c["path"] == r["path"] or _contains_written(c["path"], r["path"]))
               and not _admits_all(c, r) for c in routes)


def openings(routes, x) -> list[bool]:
    """For each route, whether it is an opening (A3), as the file check and
    the proxy renderer both judge it. routes are as the proxy renders them,
    with card added to the readers where A3 says Machine adds it."""
    errors = _webhook_check_errors(x)
    if errors:
        raise Refused("\n".join(errors))
    return [_is_opening(routes, r) for r in routes]


def route_rules(d, x) -> list[str]:
    """A3's rules (revision 17), as the bench's render17.file_check. Each
    compares patterns, with no probes and no limit on the work. x is
    backbar-decisions.yaml, or None. A pattern is an address or a folder. A
    webhook is a public route with a check: an address, counted as public.
    - A webhook sits only inside a public folder or outside every folder
      (round 19, W1), and its address carries no other route (owner, 16
      December 2026).
    1. A role changes only at a folder or an address: two routes whose
       patterns overlap have the same who and readers, unless one lies
       inside the other as written and either admits no more than the route
       around it or admits everyone that route admits (an opening). An
       address may also differ from an overlapping route that admits
       everyone it admits. Two nested routes neither of which admits everyone
       the other admits are refused. Two routes on the same address or folder
       must be comparable: one admits everyone the other admits (owner, 16
       December 2026); a pair with a webhook is left to the webhook's rule.
    2. Addresses and folders in the same folder whose names share a stem
       share one rule.
    3. A route that allows POST admits no more than every other route on its
       pattern, or on a folder that contains it, whatever methods that route
       allows; in this comparison a webhook admits only its own senders
       (owner, 16 December 2026).
    4. An opening contains no route, apart from the opening folder's own
       address with the same rule, readers and methods. Like
       render17.file_check, it is judged once the rules above hold."""
    out = _webhook_check_errors(x)
    if out:
        return out
    routes = d.get("routes", [])

    def name(r):
        return f"{r['path']} for {r['who']}"
    by = {}
    for r in routes:
        by.setdefault(r["path"], []).append(r)
    for r in routes:
        if r["who"] != "webhook":
            continue
        for c in routes:
            if pattern_kind(c["path"]) == "folder" and c["who"] != "public" and _contains_written(c["path"], r["path"]):
                out.append(f"routes: the webhook {r['path']} lies inside {name(c)}; a webhook sits only inside a "
                           "public folder or outside every folder, because a POST to it can name, through _method, "
                           "any action the framework keeps on that path (A3).")
                break
    for p, rs in by.items():
        hooks = [r for r in rs if r["who"] == "webhook"]
        if hooks and len(rs) > 1:
            others = ", ".join(name(r) for r in rs if r is not hooks[0])
            out.append(f"routes: the address of the webhook {p} carries another route, {others}; a webhook's address "
                       "carries no other route, because a POST to the address can name the webhook's method through "
                       "_method without passing the app's sender check (A3).")
        for i, r in enumerate(rs):
            for c in rs[i + 1:]:
                if "webhook" in (r["who"], c["who"]) or _route_rule(r) == _route_rule(c):
                    continue
                if not _admits_all(r, c) and not _admits_all(c, r):
                    out.append(f"routes: {name(r)} and {name(c)} share one pattern, and neither admits everyone the "
                               "other admits, so each would count as an opening against the other (A3, rule 1).")
    pats = sorted(by)
    for i, p in enumerate(pats):
        for q in pats[i + 1:]:
            kp, kq = pattern_kind(p), pattern_kind(q)
            if not classes_meet(p, q):
                continue
            # A capitalised address reserves its whole class. No other
            # address may answer an alias before the proxy's 404 (A3).
            if kp == kq == "address" and (p != p.lower() or q != q.lower()):
                out.append(f"routes: {p} and {q} overlap. An address with capitals reserves its whole class (A3).")
                continue
            for r in by[p]:
                for c in by[q]:
                    if _route_rule(r) == _route_rule(c):
                        continue
                    ok = False
                    for a, b, k in ((r, c, kp), (c, r, kq)):
                        inside = a["path"] != b["path"] and _contains_written(b["path"], a["path"])
                        if (k == "address" or inside) and _admits_all(b, a):
                            ok = True   # a admits no more than b
                        if inside and _admits_all(a, b):
                            ok = True   # a is an opening in b
                    if not ok:
                        out.append(f"routes: {name(r)} and {name(c)} can name the same path, and neither lies inside "
                                   "the other as a stricter route or an opening; a role changes only at a folder or "
                                   "an address (A3, rule 1).")
    groups = {}
    for p in by:
        ss = _segs(p)
        kind = pattern_kind(p)
        if kind == "wildcard" or not ss or (kind == "folder" and len(ss) == 1):
            continue
        leaf, parent = (ss[-2], ss[:-2]) if kind == "folder" else (ss[-1], ss[:-1])
        groups.setdefault((tuple(parent), _stem(leaf)), []).append(p)
    for ps in groups.values():
        if len(ps) > 1 and len({_route_rule(r) for p in ps for r in by[p]}) > 1:
            out.append(f"routes: {', '.join(sorted(ps))} differ only in a suffix, so they share one who and "
                       "readers (A3, rule 2).")
    for r in routes:
        if "POST" not in expand_methods(r["methods"]):
            continue
        for q in routes:
            if q is r or not (q["path"] == r["path"] or (pattern_kind(q["path"]) == "folder"
                                                         and _contains_written(q["path"], r["path"]))):
                continue
            if not _admits_all_for_post(q, r):
                out.append(f"routes: {name(r)} allows POST and admits more than {name(q)}, which covers it, and a "
                           "POST can name through _method any action the framework keeps there (A3, rule 3).")
    if out:
        return out

    for o in routes:
        if pattern_kind(o["path"]) != "folder" or not _is_opening(routes, o):
            continue
        own = o["path"][:-3] or "/"
        for r in routes:
            if r["path"] == own and _route_rule(r) == _route_rule(o) and \
                    set(expand_methods(r["methods"])) == set(expand_methods(o["methods"])):
                continue   # the opening folder's own address, with its rule and methods
            if r["path"] != o["path"] and _contains_written(o["path"], r["path"]):
                out.append(f"routes: {name(r)} lies inside {name(o)}, an opening, and an opening contains no route, "
                           "because the route's loose spellings would be answered by the opening (A3, rule 4).")
    return out


# --- the checks across the two files ---------------------------------------------------

def is_third_party(x) -> bool:
    return "third_party" in x.get("grants", {})


def default_max_body(who: str) -> str:
    """A3's route default, distinct from the 10m grant threshold."""
    return "256k" if who == "webhook" else "1m"


def site_websocket_applies(who: str) -> bool:
    return who not in ("public", "webhook")


def address_order(path: str):
    """The proxy tries addresses with more literal characters first (A3)."""
    return -len(path.replace("*", "")), path


def _serving_routes(routes):
    """A platform route never reaches the app. Among addresses that match a
    whole stem, the first owns every method, even when it answers 405."""
    if len(routes) > MAX_ROUTES:
        return []  # Already refused by check_declaration.
    siblings = {}
    for r in routes:
        p = r["path"]
        if (r["who"] not in ("platform", "public", "webhook") and p == p.lower()
                and pattern_kind(p) == "address"):
            siblings.setdefault(_stem_pattern(p), {})[p] = r
    # A3 rule 2 gives siblings one access rule. Openings match only their
    # exact address, so they do not take ownership of the other spellings.
    hidden = set()
    for group in siblings.values():
        if len(group) < 2:
            continue
        paths = sorted(group, key=address_order)
        for i, p in enumerate(paths):
            if not _is_opening(routes, group[p]):
                hidden.update(paths[i + 1:])
                break
    return [r for r in routes if r["who"] != "platform" and r["path"] not in hidden]


def coarse_forms(d, *, effective_only=False) -> list[str]:
    """Site-wide keys are reserved to products even when redundant. Only an
    effective request can justify the broader browser policy of a grant."""
    out = []
    routes = d.get("routes", [])
    if effective_only:
        routes = _serving_routes(routes)
    if any(r["methods"] == ["any"] for r in routes):
        out.append("methods: [any]")
    for key, value in (("login", "own"), ("outbound", "any")):
        if d.get(key) == value:
            out.append(f"{key}: {value}")
    if "websocket" in d and (not effective_only or d["websocket"] and any(
            site_websocket_applies(r["who"]) and not r.get("websocket") and "GET" in r["methods"]
            for r in routes)):
        out.append("websocket at the top level")
    if "max_body" in d and (not effective_only or any(
            "max_body" not in r and size_bytes(d["max_body"]) > size_bytes(default_max_body(r["who"]))
            for r in routes)):
        out.append("max_body at the top level")
    return out


def asks_framable_as_product(d) -> bool:
    """backbar.yaml asks browser.framable and uses a form of A4, which only a
    third_party grant allows: no decisions file can make it valid (A2.5)."""
    return d.get("browser", {}).get("framable") is True and bool(coarse_forms(d))


def check_pair(d, x, default_memory: str = DEFAULT_MEMORY) -> list[str]:
    """The Tool checks across backbar.yaml (d) and backbar-decisions.yaml (x):
    every ask needs its grant, and every grant its ask (A7). Both have passed
    their schemas."""
    out = _webhook_check_errors(x)
    g = x.get("grants", {})

    def missing(ask, line):
        out.append(f"backbar.yaml asks for {ask}, and backbar-decisions.yaml does not grant it. "
                   f"Add under grants: {line}")

    def stale(grant):
        out.append(f"backbar-decisions.yaml grants {grant}, which backbar.yaml does not ask for. "
                   "Remove the grant, which is stale (A7).")

    # A service's own tier (A7): only a declared service, never the web
    # service, which Caddy reaches (the schema refuses the name app).
    names = {s["name"] for s in d.get("services", [])}
    for name in sorted(set((x.get("deploy") or {}).get("tiers", {})) - names):
        out.append(f"backbar-decisions.yaml puts the service {name} in a tier of its own, and backbar.yaml "
                   "declares no service of that name. Only a service may have its own tier (A7).")

    # Third-party treatment (A1, A4).
    if not is_third_party(x):
        for form in coarse_forms(d):
            missing(f"the third-party form {form}", "third_party: { why: ... }")
    elif not coarse_forms(d, effective_only=True):
        stale("third_party")

    # The data class (A7).
    cls = d["data"]["class"]
    if cls == "none":
        if "data" in g:
            stale(f"data: {{ class: {g['data']['class']} }}")
    elif "data" not in g:
        missing(f"data.class: {cls}", f"data: {{ class: {cls}, why: ... }}")
    elif g["data"]["class"] != cls:
        out.append(f"backbar.yaml declares data.class: {cls}, and backbar-decisions.yaml grants "
                   f"data: {{ class: {g['data']['class']} }}. A grant is spelt as its ask, so they must be the same (A7).")

    # Public routes and webhooks, by path and method (A7: each grant names its methods).
    for who, key in (("public", "public"), ("webhook", "webhooks")):
        asked = {(r["path"], m) for r in d.get("routes", []) if r["who"] == who for m in r["methods"]}
        granted = {(e["path"], m) for e in g.get(key, [])
                   if key != "webhooks" or e.get("check") == "app" for m in e["methods"]}
        for path, m in sorted(asked - granted):
            extra = ", check: app" if key == "webhooks" else ""
            missing(f"the {who} route {path} with {m}", f"{key}: [{{ path: {path}, methods: [{m}]{extra}, why: ... }}]")
        for path, m in sorted(granted - asked):
            stale(f"{key} for {path} with {m}")
    # Readers, for the copy (A3, A7).
    readers = {k for r in d.get("routes", []) for k in r.get("readers", [])}
    if any("card_page" in r for r in d.get("routes", [])):
        readers.add("card")   # Machine adds card to the readers of an app with card pages (A3)
    for kind, line in (("network", "readers: { network: { networks: [...], why: ... } }"),
                       ("card", "readers: { card: { why: ... } }")):
        has = kind in g.get("readers", {})
        if kind in readers and not has:
            missing(f"{kind} readers", line)
        elif has and kind not in readers:
            stale(f"readers.{kind}")

    # Outbound (A2.1, A4).
    ask, grant = d.get("outbound"), g.get("outbound")
    if ask == "any":
        if not (isinstance(grant, dict) and grant.get("any") is True):
            missing("outbound: any", "outbound: { any: true, why: ... }")
    else:
        hosts = {o["host"] for o in ask or []}
        given = set() if isinstance(grant, dict) or grant is None else {o["host"] for o in grant}
        if isinstance(grant, dict):
            stale("outbound: { any: true }")
        for h in sorted(hosts - given):
            missing(f"the outbound host {h}", f"outbound: [{{ host: {h}, why: ... }}]")
        for h in sorted(given - hosts):
            stale(f"the outbound host {h}")

    # The browser (A2.5).
    b, gb = d.get("browser", {}), g.get("browser", {})
    if "browser" not in d and gb:
        stale("browser")
    asked = {(h["host"], u) for h in b.get("hosts", []) for u in h["use"]}
    given = {(h["host"], u) for h in gb.get("hosts", []) for u in h["use"]}
    for host, use in sorted(asked - given):
        missing(f"the browser host {host} for {use}", f"browser: {{ hosts: [{{ host: {host}, use: [{use}], why: ... }}] }}")
    for host, use in sorted(given - asked):
        stale(f"the browser host {host} for {use}")
    # The file check has already refused a product's backbar.yaml that asks
    # framable, so the pair reports the refusal only when the file could not.
    product_asks = asks_framable_as_product(d)
    if is_third_party(x) and (b.get("framable") is True or "framable" in gb) and not product_asks:
        out.append(FRAMABLE_PRODUCT)
    for key in ("inline_scripts", "inline_styles", "framable"):
        if key == "framable" and (is_third_party(x) or product_asks):
            continue
        line = "browser: { framable: { copies: [...], why: ... } }" if key == "framable" \
            else f"browser: {{ {key}: {{ why: ... }} }}"
        if b.get(key) is True and key not in gb:
            missing(f"browser.{key}", line)
        elif key in gb and b.get(key) is not True:
            stale(f"browser.{key}")

    # Email and the directory (A2.1).
    if "email" in d and "email" not in g:
        missing("email", "email: { why: ... }")
    elif "email" in g and "email" not in d:
        stale("email")
    asked = {e["group"] for e in d.get("directory", [])}
    given = {e["group"] for e in g.get("directory", [])}
    for grp in sorted(asked - given):
        missing(f"the directory group {grp}", f"directory: [{{ group: {grp}, why: ... }}]")
    for grp in sorted(given - asked):
        stale(f"the directory group {grp}")

    # max_body above 10m, per route, and for a third-party product the site (A3, A4).
    asked = {(r["path"], r["max_body"]) for r in d.get("routes", [])
             if "max_body" in r and size_bytes(r["max_body"]) > MAX_BODY_UNGRANTED}
    if "max_body" in d and size_bytes(d["max_body"]) > MAX_BODY_UNGRANTED:
        asked.add(("/**", d["max_body"]))
    given = {(e["path"], e["size"]) for e in g.get("max_body", [])}
    for path, size in sorted(asked - given):
        missing(f"max_body {size} at {path}", f"max_body: [{{ path: {path}, size: {size}, why: ... }}]")
    for path, size in sorted(given - asked):
        stale(f"max_body {size} at {path}")

    # Memory above the server's default, for the web service and for each
    # service (A7: resources.memory and resources.services).
    limit = memory_bytes(default_memory)
    gr = g.get("resources", {})
    memory = d.get("resources", {}).get("memory")
    above = memory is not None and memory_bytes(memory) > limit
    if above and gr.get("memory") != memory:
        missing(f"resources.memory: {memory}, above the server's default of {default_memory}",
                f"resources: {{ memory: {memory}, why: ... }}")
    elif "memory" in gr and not above:
        stale(f"resources.memory: {gr['memory']}")
    asked = {s["name"]: s["memory"] for s in d.get("services", [])
             if "memory" in s and memory_bytes(s["memory"]) > limit}
    given = gr.get("services", {})
    for name, size in sorted(asked.items()):
        if given.get(name) != size:
            missing(f"memory: {size} for the service {name}, above the server's default of {default_memory}",
                    f"resources: {{ services: {{ {name}: {size} }}, why: ... }}")
    for name in sorted(set(given) - set(asked)):
        stale(f"resources.services.{name}: {given[name]}")

    # A container's relax and capabilities, and a data folder with backup:
    # none, each by grant, spelt as asked (A5, A7). A relax grant with no
    # service is the web service's. Each is compared as a set, so the order of
    # the words and of the capabilities does not change it.
    def container(e):
        return e.get("service") or "the web service"
    def canon(c):
        return (frozenset(c.get("relax", [])), frozenset(c.get("capabilities", [])))
    def spelt(c, svc):
        parts = ([f"service: {svc}"] if svc else []) + [f"relax: {json.dumps(sorted(c.get('relax', [])))}"]
        if c.get("capabilities"):
            parts.append(f"capabilities: {json.dumps(sorted(c['capabilities']))}")
        return "relax: [{ " + ", ".join(parts) + ", why: ... }]"
    for name, n in sorted(Counter(container(e) for e in g.get("relax", [])).items()):
        if n > 1:
            out.append(f"backbar-decisions.yaml grants relax for {name} {n} times; keep one grant (A7).")
    for (svc, path), n in sorted(Counter((e["service"], e["path"]) for e in g.get("unbacked", [])).items()):
        if n > 1:
            out.append(f"backbar-decisions.yaml grants unbacked for {path} of {svc} {n} times; keep one grant (A7).")
    asked = {s["name"]: (s, s["name"]) for s in d.get("services", []) if s.get("relax") or s.get("capabilities")}
    if d.get("relax") or d.get("capabilities"):
        asked["the web service"] = (d, None)
    given = {}
    for e in g.get("relax", []):
        given.setdefault(container(e), e)   # a second grant is refused above
    for name, (c, svc) in sorted(asked.items()):
        if name not in given or canon(given[name]) != canon(c):
            missing(f"relax for {name}", spelt(c, svc))
    for name in sorted(set(given) - set(asked)):
        stale(f"relax for {name}")
    asked = {("app", e["path"]) for e in d.get("storage", []) if e.get("backup") == "none"}
    asked |= {(s["name"], e["path"]) for s in d.get("services", []) for e in s.get("storage", [])
              if e.get("backup") == "none"}
    given = {(e["service"], e["path"]) for e in g.get("unbacked", [])}
    for service, path in sorted(asked - given):
        missing(f"backup: none for {path} of {service}", f"unbacked: [{{ service: {service}, path: {path}, why: ... }}]")
    for service, path in sorted(given - asked):
        stale(f"unbacked for {path} of {service}")

    # Each service with an image of its own is pinned, and only those (A5).
    own = {s["name"]: s["image"] for s in d.get("services", []) if s["image"] != "app"}
    pins = x.get("services", {})
    for name, image in sorted(own.items()):
        if name not in pins:
            out.append(f"backbar-decisions.yaml pins no image for the service {name}. Add under services: "
                       f"{name}: {image}@sha256:<digest> (A5).")
        elif not image_matches(image, pins[name]):
            out.append(f"backbar-decisions.yaml pins {clean(pins[name])} for the service {name}, which "
                       f"backbar.yaml runs as {clean(image)}. The pin must name the same image.")
    for name in sorted(set(pins) - set(own)):
        stale(f"a pin for the service {name}")
    # A4: a product's main container counts as a container with its own image,
    # so A2.2's engine rules apply to it, read from the image the decisions
    # file pins (round 21, I1). Its own folders take files, sqlite or none, so
    # an engine's folder states none with its grant.
    web = str(x.get("image", "")).split("@", 1)[0]
    if is_database_engine(web):
        for e in d.get("storage", []):
            kind, backup = e.get("kind"), e.get("backup", "files" if e.get("kind") == "data" else None)
            if kind == "cache":
                out.append(f"storage: the folder {e['path']} is a cache folder, and the app's image {clean(web)} is a "
                           "known database engine, which declares no cache folder; declare the folder as data with "
                           "backup: none and its grant (A2.2, A4).")
            elif backup in ("files", "sqlite"):
                how = f"uses backup: {backup}" if "backup" in e else "takes the default backup, files"
                out.append(f"storage: the folder {e['path']} {how}, and the app's image {clean(web)} is a known "
                           "database engine, whose files copied while it writes may not restore; state backup: none "
                           "with its grant (A2.2, A4).")
    return out


def image_matches(declared: str, pin: str) -> bool:
    """Whether a pin (name:tag@sha256:...) pins the image backbar.yaml names."""
    if "@" in declared:
        return pin == declared
    return pin.split("@", 1)[0] == declared


# --- the checks against the server ----------------------------------------------------

def mail_relay(root: Path, grants):
    """A6 and A8. The one server's relay, only for a copy granted email."""
    if "email" not in grants:
        return None
    import yaml
    path = root / "ansible" / "inventory.yml"
    try:
        if path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
            raise Refused("ansible/inventory.yml must be a regular file")
        # Inventory allows dates and multiline values the app files do not.
        inventory = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError, ValueError) as e:
        raise Refused("cannot read the mail relay from ansible/inventory.yml") from e

    hosts = inventory
    for key in ("all", "children", "servers", "hosts"):
        if not isinstance(hosts, dict) or key not in hosts:
            return None
        hosts = hosts[key]
    if not isinstance(hosts, dict) or len(hosts) != 1:
        raise Refused("ansible/inventory.yml must list one server")
    settings, = hosts.values()
    if settings is None:
        return None
    if not isinstance(settings, dict):
        raise Refused("ansible/inventory.yml must list the server's settings as a mapping")
    if "mail_relay" not in settings:
        return None
    value = settings["mail_relay"]
    if isinstance(value, str):
        host, _, port = value.partition(":")
        # Only a DNS name goes through the copy's host mapping to the proxy.
        if EGRESS_HOST.fullmatch(host) and not re.fullmatch(r"[0-9.]+", host) and port in MAIL_PORTS:
            return host, port
    raise Refused("mail_relay must name a server and port, for example smtp.example.org:587")


def server_class(root: Path):
    """provision_data_class from ansible/inventory.yml, or None when absent or ambiguous."""
    path = root / "ansible" / "inventory.yml"
    if not path.is_file():
        return None
    found = set(re.findall(r"(?m)^\s*provision_data_class:\s*[\"']?(public|personal|health)[\"']?\s*(?:#.*)?$",
                           path.read_text(errors="replace")))
    return found.pop() if len(found) == 1 else None


def services_in_use(root: Path, copy: str):
    """(app, service) for each service another app's compose file declares,
    read leniently: a file that cannot be read adds nothing."""
    found = []
    try:
        import yaml
    except ImportError:
        return found
    for path in sorted((root / "apps").glob("*/docker-compose.yml")):
        app = path.parent.name
        if app == copy or path.is_symlink():
            continue
        try:
            doc = yaml.safe_load(path.read_text(errors="replace")[:MAX_FILE])
        except Exception:
            continue
        services = doc.get("services") if isinstance(doc, dict) else None
        if isinstance(services, dict):
            found += [(app, str(name)) for name in services]
    return found


def subdomain_of(copy: str, x) -> str:
    """The copy's subdomain: the one the tool writes in its decisions file,
    or the copy's name (A7)."""
    return x.get("subdomain", copy)


def snippet_sites(text, *, require_explicit=False):
    """Names in the server's Caddy address lists, including the apex.

    Site addresses can precede the opening brace by several lines.
    Read each top-level token, including quoted addresses and continued
    lists. A port or path matcher does not free the name for another site.
    """
    def with_default(match):
        # Keep the server domain symbolic. A default may include its own
        # separator, as in {$SCHEME:https://} or {$PORT::443}.
        name, value = match.groups()
        return "{$DOMAIN}" if name == "DOMAIN" else (value or "")

    # Only a brace that is itself an unquoted token opens or closes a
    # block. Response text can contain comments, braces and whole lines
    # that look like sites. An address inside a block can be an upstream.
    text = re.sub(r"\{\$([^:{}\s]+)(?::([^{}\n]*))?\}", with_default, text)
    # Caddy ends a heredoc as soon as it reads the marker, even if a
    # comment follows without a space.
    words = re.compile(r'#[^\n]*|"(?:\\.|[^"\\])*"|`[^`]*`|'
                       r'<<([\w-]+)\r?\n.*?\1|\S+', re.DOTALL)
    depth = 0
    skip_until = 0
    text = text.removeprefix("\ufeff")
    for word in words.finditer(text):
        # A continuation can touch the preceding token.
        token = word.group().removesuffix("\\")
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
        if depth or word.start() < skip_until or token.startswith(("#", "(", "@")) or token == "}":
            continue
        if token.startswith("<<"):
            if require_explicit:
                raise Refused("a top-level heredoc can hide a site address. Write the address "
                              "in the site header and use heredocs only inside the site.")
            continue
        token = token.strip('"`')
        if token == "import":
            # An import can supply an entire site through another file
            # or an argument. Its address is absent from the access table.
            if require_explicit:
                raise Refused("a top-level import can hide a site address. Write the address "
                              "in the site header and import only inside the site.")
            # Import arguments can include destinations. Skip the whole
            # logical line without losing the following site's address.
            skip_until = word.end()
            while True:
                end = text.find("\n", skip_until)
                if end == -1:
                    return
                skip_until = end + 1
                if text[end - 1] != "\\":
                    break
            continue
        for addr in token.split(","):
            # Follow Caddy's address order: scheme, host and port, path.
            # The host can be bracketed even when it is a DNS name.
            authority = addr.strip().split("://", 1)[-1].partition("/")[0]
            host = authority.partition(":")[0]
            if host.startswith("[") and host.endswith("]"):
                host = host[1:-1]
            m = re.fullmatch(r"(?:([A-Za-z0-9-]+)\.)?\{\$DOMAIN\}\.?", host.strip())
            if m:
                yield (m.group(1) or "@").lower()


def sites_in_use(root: Path, copy: str, *, require_explicit=False) -> dict[str, str]:
    """Map each name to its owner. Caddy loads the root site's configuration
    first, then the applications' sites. The apex has the name @.
    """
    used = {}

    def include(file, owner):
        try:
            for sub in snippet_sites(file.read_text(errors="replace"), require_explicit=require_explicit):
                used.setdefault(sub, owner)
        except Refused as e:
            raise Refused(f"{clean(str(file.relative_to(root)))}: {e}") from e

    mounted = root / "Caddyfile"
    if mounted.is_file():
        include(mounted, "Caddyfile")
    apps = root / "apps"
    if not apps.is_dir():
        return used
    for folder in sorted(p for p in apps.iterdir() if p.is_dir() and p.name != copy):
        try:
            read_file(folder / DECLARATION)
            x = read_file(folder / DECISIONS)
            used.setdefault(subdomain_of(folder.name, x), f"apps/{clean(folder.name)}")
        except (OSError, Refused, KeyError, TypeError, AttributeError):
            pass
        for f in sorted(folder.glob("*.caddy")):
            include(f, f"apps/{clean(folder.name)}")
    return used


def _publishes_tcp(binding, port: int) -> bool:
    """Compose short and long syntax. A lone target has no fixed host port.
    A port range reserves every number in it. Refuse an unresolved host port."""
    if isinstance(binding, dict):
        if binding.get("protocol", "tcp") in ("udp", "sctp"):
            return False
        host = binding.get("published")
        if host is None:
            return False
        host = str(host)
    elif isinstance(binding, (str, int)) and not isinstance(binding, bool):
        spec, _, protocol = str(binding).partition("/")
        if protocol in ("udp", "sctp"):
            return False
        if "$" in spec:
            raise Refused("a port is set by a variable")
        parts = spec.rsplit(":", 2)
        if len(parts) == 1:
            return False
        host = parts[-2]
    else:
        raise Refused("the port format is unknown")
    if not re.fullmatch(r"[0-9]{1,5}(?:-[0-9]{1,5})?", host):
        raise Refused("the published port is not a number or a range")
    low, _, high = host.partition("-")
    return int(low) <= port <= int(high or low)


def check_loopback(root: Path, copy: str, grant) -> list[str]:
    """A7. A grant names its own copy. A move must release the old port first."""
    if grant["copy"] != copy:
        return [f"apps/{copy}: grants.loopback names {grant['copy']}. It must name this copy (A7)."]
    port = grant["port"]
    for other in declared_copies(root):
        if other == copy:
            continue
        decisions = root / "apps" / other / DECISIONS
        try:
            if decisions.is_symlink() or decisions.parent.is_symlink():
                continue
            x = read_file(decisions)
            if "loopback" in x.get("grants", {}):
                return [f"apps/{other} also has a loopback grant. Only one copy on a server may have one (A7)."]
        except (OSError, Refused, AttributeError, TypeError):
            # An unreadable decision grants nothing. That copy has its
            # own check, and the resolved gate rejects any ungranted port.
            continue
    # Also check ports of older services with no declaration. The copy's own
    # generated file is about to be replaced, so its old binding is irrelevant.
    import yaml
    main = root / "docker-compose.yml"
    own = root / "apps" / copy / "docker-compose.yml"
    files = [main, *sorted(p for p in (root / "apps").glob("*/docker-compose.yml") if p != own)]
    for compose in files:
        if compose.parent == root and not compose.exists() and not compose.is_symlink():
            continue
        name = compose.relative_to(root)
        try:
            if compose.is_symlink() or compose.parent.is_symlink() or compose.stat().st_size > MAX_FILE:
                raise Refused("cannot read the compose file")
            doc = yaml.safe_load(compose.read_text(encoding="utf-8"))
            if compose == main:
                for rel in doc.get("include", []):
                    if isinstance(rel, str) and re.fullmatch(r"apps/[a-z][a-z0-9-]*/[^/\s]+[.]ya?ml", rel):
                        target = root / rel
                        # A declared neighbour may still be awaiting its first
                        # render. Its grant was checked above. The stack gate
                        # checks every resolved file before a deploy.
                        if target.name == "docker-compose.yml" and not target.exists() and (target.parent / DECLARATION).is_file():
                            continue
                        if target != own and target not in files:
                            files.append(target)
            for service in doc.get("services", {}).values():
                ports = service.get("ports", [])
                if not isinstance(ports, list):
                    raise Refused("the published ports are not a list")
                if any(_publishes_tcp(b, port) for b in ports):
                    return [f"TCP port {port} is already published by {name}. Choose a free loopback port (A7)."]
        except (OSError, Refused, UnicodeError, yaml.YAMLError, AttributeError, TypeError, ValueError):
            return [f"Cannot check whether {name} already uses TCP port {port} (A7)."]
    return []


def compose_service_key(name: str) -> str:
    """Keep service names as strings in Compose and PyYAML without rewriting other keys."""
    if name.lower() in {"null", "true", "false", "yes", "no", "on", "off"}:
        return json.dumps(name)
    return name


def app_name_issue(name: str) -> str | None:
    if not APP_NAME.fullmatch(name):
        return "form"
    if FORBIDDEN_APP.search(name):
        return "hyphen" if BAD_HYPHEN.search(name) else "reserved"
    return None


def uid_owner(name: str) -> str | None:
    return name.removesuffix(UID_INIT_SUFFIX) if name.endswith(UID_INIT_SUFFIX) else None


def check_server(root: Path, copy: str, d, x) -> list[str]:
    """The checks of one copy against the server repo it is in."""
    out = []
    issue = app_name_issue(copy)
    if issue in ("form", "hyphen"):
        out.append(f"apps/{clean(copy)}: the folder's name is the copy's name, which must be lower-case letters, "
                   "digits and -, starting with a letter (A2.6).")
    elif issue == "reserved":
        out.append(f"apps/{copy}: the name {copy} belongs to the platform; choose another (A2.6).")
    sub = subdomain_of(copy, x)
    if sub == "auth":
        out.append("The subdomain auth belongs to the sign-in service; choose another.")
    if "loopback" in x.get("grants", {}):
        out.extend(check_loopback(root, copy, x["grants"]["loopback"]))
    try:
        other = sites_in_use(root, copy, require_explicit=sub == "@").get(sub)
    except Refused as e:
        out.append(str(e))
        other = None
    if other:
        out.append(f"The subdomain {sub} is already served by {other}; set another subdomain in "
                   "backbar-decisions.yaml.")
    for other, svc in services_in_use(root, copy):
        if svc == copy or svc.startswith(copy + "--"):
            out.append(f"apps/{other}'s compose file declares the service {svc}, a name this copy's containers "
                       f"use (<copy> and <copy>--<service>); rename one of them.")
    cls = server_class(root)
    want = d["data"]["class"]
    if cls is None and RANK[want] > 0:
        out.append(f"backbar.yaml declares data.class: {want}, and this server's data class cannot be read: "
                   "ansible/inventory.yml sets no single provision_data_class. Set it, because a copy above none "
                   "cannot be shown to fit the server (A8).")
    elif cls is not None and RANK[want] > RANK[cls]:
        out.append(f"backbar.yaml declares data.class: {want}, and this server is set up for {cls} at most "
                   "(provision_data_class in ansible/inventory.yml). The server's ceiling wins (A8).")
    framers = x.get("grants", {}).get("browser", {}).get("framable", {}).get("copies", [])
    for c in framers:
        if c == copy:
            out.append(f"browser.framable names {c}, the copy itself; name the other copies that frame it.")
        elif not (root / "apps" / c / "docker-compose.yml").is_file():
            out.append(f"browser.framable names the copy {c}, which this server does not have.")
    return out


# --- one copy -------------------------------------------------------------------------

class Copy:
    """A copy's two files, read and checked. errors lists every refusal."""

    def __init__(self, name: str):
        self.name = name
        self.declaration = None
        self.decisions = None
        self.errors: list[str] = []

    @property
    def ok(self) -> bool:
        return not self.errors


def check_files(declaration: Path, decisions: Path | None, validator: Validator | None = None,
                default_memory: str = DEFAULT_MEMORY) -> Copy:
    """Read and check two files on their own: each schema, the Tool checks
    within backbar.yaml and, with decisions, those across the two."""
    validator = validator or Validator()
    c = Copy(declaration.parent.name)
    for path, kind, attr in ((declaration, "backbar", "declaration"), (decisions, "decisions", "decisions")):
        if path is None:
            continue
        try:
            data = read_file(path)
        except OSError as e:
            c.errors.append(f"{path.name} cannot be read ({e.strerror}).")
            continue
        except Refused as e:
            c.errors.append(f"{path.name} is refused: {e}.")
            continue
        problems = validator.validate(data, kind)
        if problems:
            c.errors += [f"{path.name}: {p}" for p in problems[:20]]
            continue
        setattr(c, attr, data)
    if c.declaration is not None:
        c.errors += check_declaration(c.declaration)
    if c.declaration is not None and c.decisions is not None:
        c.errors += check_pair(c.declaration, c.decisions, default_memory)
        c.errors += route_rules(c.declaration, c.decisions)
    elif c.declaration is not None and decisions is None:
        c.errors += route_rules(c.declaration, None)
        # With no decisions file there is no grant, third_party included.
        c.errors += [f"backbar.yaml uses the third-party form {form}, which only the third_party grant allows, and "
                     "there is no backbar-decisions.yaml (A4)." for form in coarse_forms(c.declaration)]
    return c


def check_copy(root: Path, copy: str, validator: Validator | None = None) -> Copy:
    """Every check of apps/<copy>/ in the server repo at root. A check that
    fails unexpectedly refuses the copy rather than stopping the caller."""
    try:
        return _check_copy(root, copy, validator)
    except Exception as e:  # a refusal, never a crash: the caller holds this copy only
        c = Copy(copy)
        c.errors.append(f"apps/{clean(copy)} could not be checked ({type(e).__name__}: {clean(e)[:120]}), "
                        "so it is refused.")
        return c


def _check_copy(root: Path, copy: str, validator: Validator | None) -> Copy:
    folder = root / "apps" / copy
    decisions = folder / DECISIONS
    if decisions.is_symlink() or (folder / DECLARATION).is_symlink():
        c = Copy(copy)
        c.errors.append(f"apps/{copy}: {DECLARATION} and {DECISIONS} must be files of the repo, not links.")
        return c
    c = check_files(folder / DECLARATION, decisions if decisions.exists() else None, validator)
    if not decisions.exists():
        c.errors.append(f"apps/{copy} has {DECLARATION} and no {DECISIONS}, which says what this server "
                        "allows the copy.")
    if c.ok:
        c.errors += check_server(root, copy, c.declaration, c.decisions)
    return c


def declared_copies(root: Path) -> list[str]:
    """The folders under apps/ that hold a backbar.yaml."""
    apps = root / "apps"
    return sorted(p.parent.name for p in apps.glob(f"*/{DECLARATION}")) if apps.is_dir() else []
