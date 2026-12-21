#!/usr/bin/env python3
"""register-app.py -- add an app to this server repo from its author's handover.

It reads two kinds of handover. A file named *.yaml or *.yml is an image
handover, written by hand for any existing container image
(docs/adding-an-existing-image.md). Other names select the older JSON
handover format. For a copy declared in backbar.yaml, follow the two-file
procedure in docs/04-server-repo.md.

The JSON handover holds the published image pinned by digest, the app's
declaration (the same object its image carries in the label
org.vps-app-kit.declaration), its server bundle (deploy/apps/<name>/)
unchanged, the setting names from the bundle's .env.example files, its
address, and the author's answers: who should hold each role, and the outside
accounts the app uses.

This script checks the handover and writes apps/<name>/ for a person to
review and commit:

  docker-compose.yml   the bundle's, with the image pinned by digest
  <name>.caddy         the bundle's, unchanged (it is generated in the app)
  .env.example         the bundle's, unchanged
  backup.env.example   the bundle's, when it has one
  accounts.yaml        the declared accounts (docs/handover.md), with the
                       owner, payer and vault item left for the organisation

It never commits, never writes outside apps/<name>/, never sets a secret, and
refuses to write over an existing apps/<name>/ unless --force is given. It
then lists the steps that remain for a person.

    python3 scaffold/scripts/server/register-app.py handover.json
    python3 scaffold/scripts/server/register-app.py --check handover.json   check only
    python3 scaffold/scripts/server/register-app.py --force handover.json   replace the files it writes

From an image handover it writes the compose file with the whole CIS Docker
section 5 block, a one-shot <name>--init service that gives the app's named
volumes to its uid, the .caddy snippet with its guard and markers,
.env.example, accounts.yaml and, when the app keeps data, backup.env.example.

Exit status: 0 when the app was written (or, with --check, the handover is
sound), 1 when the handover is refused, 2 when a file cannot be read.
Standard library only for a handover.json; an image handover needs PyYAML.
"""
import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path


def load_lib():
    path = Path(__file__).resolve().parent / "backbarlib.py"
    spec = importlib.util.spec_from_file_location("backbarlib", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lib = load_lib()
VERSION = 1
MAX_FILE = 4 << 20
MAX_TEXT = 256 << 10
MAX_ITEMS = 256

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
SETTING_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}\Z")
IMAGE_RE = re.compile(r"^(ghcr\.io/[a-z0-9._-]+/[a-z0-9._-]+):main@sha256:[0-9a-f]{64}\Z")
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?\.\{\$DOMAIN\}\Z")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}\Z")
LINE_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,512}\Z")
TEXT_RE = re.compile(r"^[^\x00-\x08\x0b-\x1f\x7f]*\Z")
# Setting names that hold a credential, as check-ownership.py reads them.
SECRET_NAME = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|_PASS$|_KEY$|_KEY_B64$|ACCESS_KEY_ID|API_KEY)")
# A value in .env.example that may be a real credential rather than a
# placeholder.
LONG_RUN = re.compile(r"[A-Za-z0-9+/=_-]{32,}")

TOP = {"handover", "app", "repository", "commit", "image", "host", "declaration", "settings",
       "roles", "accounts", "bundle", "notes"}
TOP_REQUIRED = TOP - {"repository", "commit"}


class Refused(Exception):
    """The handover is not one this script will write from."""


def clean(text):
    return re.sub(r"[^\x20-\x7e]", "?", str(text))


def unique_object(pairs):
    seen = {}
    for k, v in pairs:
        if k in seen:
            raise Refused(f"the key {clean(k)!r} appears twice")
        seen[k] = v
    return seen


def refuse_constant(name):
    raise Refused(f"the JSON holds {name}")


def str_list(value, rx, what):
    if not (isinstance(value, list) and len(value) <= MAX_ITEMS
            and all(isinstance(x, str) and rx.match(x) for x in value)):
        raise Refused(f"{what} is not a list of well-formed names")
    return value


def env_names(text):
    """{name: (value, commented)} for each NAME=value line of an .env.example."""
    out = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^(#\s*)?([A-Z][A-Z0-9_]*)=(.*)$", line)
        if m:
            out.setdefault(m.group(2), (m.group(3), bool(m.group(1))))
        elif not line.startswith("#"):
            raise Refused(f"line {n} of .env.example is neither a comment nor NAME=value")
    return out


def check_app_name(app):
    issue = lib.app_name_issue(app)
    if issue == "form":
        raise Refused("app must be lower-case letters, digits and -, starting with a letter, at most 63 characters")
    if issue == "hyphen":
        raise Refused("app may not end in - or hold --")
    if issue == "reserved":
        raise Refused(f"the app name {app} belongs to the platform; choose another")


def check(h):
    """Check the handover; return the files to write and what the person must do."""
    if not isinstance(h, dict):
        raise Refused("it is not a JSON object")
    if set(h) - TOP or TOP_REQUIRED - set(h):
        raise Refused("its fields are not a version 1 handover's"
                      + (f"; unknown {', '.join(clean(k) for k in sorted(set(h) - TOP))}" if set(h) - TOP else "")
                      + (f"; missing {', '.join(sorted(TOP_REQUIRED - set(h)))}" if TOP_REQUIRED - set(h) else ""))
    if h["handover"] != VERSION or type(h["handover"]) is not int:
        raise Refused(f"it is handover version {clean(h['handover'])}, and this script reads version {VERSION}")
    app = h["app"]
    if not isinstance(app, str):
        raise Refused("app is not an app name")
    check_app_name(app)
    if "commit" in h and not (isinstance(h["commit"], str) and COMMIT_RE.match(h["commit"])):
        raise Refused("commit is not a full commit id")
    if "repository" in h and not (isinstance(h["repository"], str) and LINE_RE.match(h["repository"])):
        raise Refused("repository is not one line of text")
    image = h["image"]
    im = IMAGE_RE.match(image) if isinstance(image, str) else None
    if not im:
        raise Refused("image is not ghcr.io/<owner>/<repo>:main@sha256:<digest>")
    host = h["host"]
    if not (isinstance(host, str) and HOST_RE.match(host)):
        raise Refused("host is not <subdomain>.{$DOMAIN}")

    d = h["declaration"]
    if not (isinstance(d, dict) and d.get("schema") == 1 and type(d.get("schema")) is int):
        raise Refused("the declaration is not a schema 1 declaration")
    if d.get("name") != app:
        raise Refused(f"the declaration names {clean(d.get('name'))}, and the handover {app}")
    hard = d.get("hard_unconfirmed") or []
    if hard:
        raise Refused("the declaration lists hard-to-undo decisions that nobody has confirmed: "
                      + "; ".join(clean(x)[:200] for x in hard[:10] if isinstance(x, str))
                      + ". The app may not be added to a server until a person has confirmed them")
    roles = ["user"] + str_list(d.get("roles", []), NAME_RE, "the declaration's roles") \
        + str_list(d.get("card_roles", []), NAME_RE, "the declaration's card roles")
    members = str_list(d.get("members", []), NAME_RE, "the declaration's members")
    if d.get("data_class") not in ("none", "personal", "health"):
        raise Refused("the declaration's data_class is not none, personal or health")

    s = h["settings"]
    if not (isinstance(s, dict) and set(s) == {"required", "optional", "backup"}):
        raise Refused("settings must hold required, optional and backup")
    required = str_list(s["required"], SETTING_RE, "settings.required")
    optional = str_list(s["optional"], SETTING_RE, "settings.optional")
    backup = str_list(s["backup"], SETTING_RE, "settings.backup")

    hr = h["roles"]
    if not (isinstance(hr, dict) and all(isinstance(k, str) and isinstance(v, str) and LINE_RE.match(v)
                                         for k, v in hr.items())):
        raise Refused("roles must map each role to one line saying who should hold it")
    if set(hr) != set(roles):
        extra, missing = sorted(set(hr) - set(roles)), sorted(set(roles) - set(hr))
        raise Refused("roles must name exactly the app's declared roles"
                      + (f"; not declared: {', '.join(clean(x) for x in extra)}" if extra else "")
                      + (f"; no answer for: {', '.join(missing)}" if missing else ""))

    accounts = h["accounts"]
    if not (isinstance(accounts, list) and len(accounts) <= MAX_ITEMS):
        raise Refused("accounts is not a list")
    for i, a in enumerate(accounts):
        if not (isinstance(a, dict) and set(a) == {"provider", "purpose", "settings"}
                and isinstance(a["provider"], str) and LINE_RE.match(a["provider"])
                and isinstance(a["purpose"], str) and LINE_RE.match(a["purpose"])):
            raise Refused(f"account {i + 1} needs a provider, a purpose and its settings, each on one line")
        for name in str_list(a["settings"], SETTING_RE, f"account {i + 1}'s settings"):
            if name not in required and name not in optional:
                raise Refused(f"account {i + 1} names the setting {name}, which the app's .env.example does not list")

    notes = h["notes"]
    if not (isinstance(notes, list) and all(isinstance(n, str) and LINE_RE.match(n) for n in notes)):
        raise Refused("notes is not a list of lines")

    b = h["bundle"]
    allowed = {"docker-compose.yml", f"{app}.caddy", ".env.example", "backup.env.example"}
    if not (isinstance(b, dict) and set(b) <= allowed and set(b) >= allowed - {"backup.env.example"}):
        raise Refused(f"bundle must hold docker-compose.yml, {app}.caddy and .env.example, "
                      "and may hold backup.env.example, and nothing else")
    for name, text in b.items():
        if not (isinstance(text, str) and len(text.encode()) <= MAX_TEXT and TEXT_RE.match(text)):
            raise Refused(f"the bundle's {name} is not plain text of at most 256 KiB")

    compose = pin_compose(b["docker-compose.yml"], app, im.group(1), image)
    check_caddy(b[f"{app}.caddy"], app, host)
    env = env_names(b[".env.example"])
    if sorted(k for k, (_, c) in env.items() if not c) != sorted(required) \
            or sorted(k for k, (_, c) in env.items() if c) != sorted(optional):
        raise Refused("settings.required and settings.optional differ from the names in the bundle's .env.example")
    for name, (value, _) in env.items():
        if SECRET_NAME.search(name) and value and "CHANGE_ME" not in value:
            raise Refused(f".env.example gives {name} a value; a credential's value never goes in the handover")
        if LONG_RUN.search(value) and "CHANGE_ME" not in value and not value.startswith("/"):
            raise Refused(f".env.example gives {name} a value that looks like a credential")
    if "backup.env.example" in b:
        benv = env_names(b["backup.env.example"])
        if sorted(k for k, (_, c) in benv.items() if not c) != sorted(backup):
            raise Refused("settings.backup differs from the names in the bundle's backup.env.example")

    files = {"docker-compose.yml": compose, f"{app}.caddy": b[f"{app}.caddy"], ".env.example": b[".env.example"],
             "accounts.yaml": accounts_yaml(app, accounts, required + optional)}
    if "backup.env.example" in b:
        files["backup.env.example"] = b["backup.env.example"]
    return files, {"app": app, "image": image, "host": host, "required": required, "backup": backup,
                   "roles": hr, "accounts": accounts, "members": members, "data_class": d["data_class"],
                   "notes": notes, "repository": h.get("repository", ""), "commit": h.get("commit", ""),
                   "examples": {k: v for k, (v, c) in env.items() if not c}}


def pin_compose(text, app, repo, image):
    """The bundle's compose file with the app's image pinned by digest, and a
    header saying where it came from in place of the bundle's own."""
    lines = text.splitlines()
    services = [i for i, l in enumerate(lines) if l.rstrip() == "services:"]
    if len(services) != 1:
        raise Refused("the bundle's docker-compose.yml has no single services: section")
    headers = {f"  {app}:", f'  "{app}":', f"  '{app}':"}
    if not any(line.rstrip() in headers for line in lines):
        raise Refused(f"the bundle's docker-compose.yml has no service named {app}, as the folder must be")
    if any(re.match(r"^\s+ports:", l) for l in lines):
        raise Refused("the bundle's docker-compose.yml publishes ports; only Caddy publishes ports")
    hits = [i for i, l in enumerate(lines) if re.match(r"^\s+image:\s", l)]
    ours = [i for i in hits if re.fullmatch(rf"\s+image:\s*{re.escape(repo)}:main\s*", lines[i])]
    if len(ours) != 1:
        raise Refused(f"the bundle's docker-compose.yml must name {repo}:main on exactly one image line")
    i = ours[0]
    lines[i] = lines[i][:lines[i].index("image:")] + "image: " + image
    # The bundle's own header tells the platform owner to pin the image; it
    # is replaced by one saying where the file came from.
    start = 0
    while start < len(lines) and (lines[start].startswith("#") or not lines[start].strip()):
        start += 1
    head = [
        f"# Added by register-app from the handover of {app}. The image is pinned by",
        "# digest, and Renovate proposes each new digest of the main tag.",
    ]
    return "\n".join(head + lines[start:]) + "\n"


def check_caddy(text, app, host):
    """The route renderer counts braces, so a brace in a comment corrupts
    the bundle; the site must be the handover's host and reach the app."""
    depth = 0
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            if "{" in stripped or "}" in stripped:
                raise Refused(f"line {n} of the bundle's .caddy has a brace in a comment, which the route renderer cannot read")
            continue
        depth += line.count("{") - line.count("}")
        if depth < 0:
            raise Refused("the bundle's .caddy closes a brace it never opened")
    if depth != 0:
        raise Refused("the bundle's .caddy leaves a brace open")
    if not re.search(rf"(?m)^{re.escape(host)}\s*\{{\s*$", text):
        raise Refused(f"the bundle's .caddy does not serve {host}")
    if not re.search(rf"\b{re.escape(app)}:\d+\b", text):
        raise Refused(f"the bundle's .caddy never reaches the service {app}")


def q(text):
    """A YAML double-quoted scalar; JSON's string form is one."""
    return json.dumps(text, ensure_ascii=False)


def accounts_yaml(app, accounts, settings):
    out = [
        f"# apps/{app}/accounts.yaml (docs/handover.md): the outside accounts this",
        "# app uses, and the secrets the server makes for it. register-app wrote the",
        "# provider, purpose and settings from the author's handover. Record who owns",
        "# and pays for each account, and the title of its vault item.",
        "",
    ]
    if accounts:
        out.append("accounts:")
        for a in accounts:
            out += [f"  - provider: {q(a['provider'])}",
                    f"    purpose: {q(a['purpose'])}",
                    f"    settings: [{', '.join(a['settings'])}]",
                    "    owner: unknown        # organisation, person or unknown",
                    "    paid_by: unknown      # organisation, person, free or unknown",
                    "    # vault: <the title of the account's vault item>"]
    else:
        out.append("accounts: []")
    covered = {s for a in accounts for s in a["settings"]}
    loose = sorted({s for s in settings if SECRET_NAME.search(s) and s not in covered})
    out += ["",
            "# Secrets the server makes for the app, which no outside account backs."]
    if loose:
        out += ["# These settings look like credentials and belong to no account above. List",
                "# each one the server makes here, and give each other one an account:",
                f"# {', '.join(loose)}."]
    out.append("generated: []")
    return "\n".join(out) + "\n"


# --- an image handover (docs/adding-an-existing-image.md) --------------------

# The one-shot init that gives the app's named volumes to its uid. Renovate
# proposes each new digest in the server repo, as for every other image.
INIT_IMAGE = "busybox:1.38.0@sha256:a46257e06c82ad85242d0d38077d0a52d9896389ca60a1a59d3463db586e5fa4"

IMAGE_TOP = {"handover", "app", "label", "repository", "image", "host", "port", "user", "entrypoint",
             "command", "health", "writable", "memory", "pids", "tier", "data_class", "migration", "guard",
             "roles", "outbound", "environment", "settings", "accounts", "notes"}
IMAGE_OPTIONAL = {"repository", "entrypoint", "command", "writable", "tier", "environment", "notes"}
_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
REF_RE = re.compile(rf"^((?:[a-z0-9][a-z0-9.-]*(?::[0-9]{{1,5}})?/)?{_COMPONENT}(?:/{_COMPONENT})*)"
                    r":([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})@sha256:[0-9a-f]{64}\Z")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
VOLUME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")
USER_RE = re.compile(r"^(0|[1-9][0-9]{0,9}):(0|[1-9][0-9]{0,9})\Z")
WPATH_RE = re.compile(r"^(/[A-Za-z0-9._-]+)+\Z")
MATCH_RE = re.compile(r"^/[A-Za-z0-9._~%/*:@+-]{0,255}\Z")
SIZE_RE = re.compile(r"^[1-9][0-9]{0,5}[kmg]\Z")
MEM_RE = re.compile(r"^[1-9][0-9]{0,5}[mg]\Z")
DURATION_RE = re.compile(r"^(?:[1-9][0-9]{0,4}(?:ms|s|m|h))+\Z")
OUT_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:587|:465)?\Z")
# Text that becomes a comment or a quoted value in the snippet: one line, no
# brace (the route renderer counts them) and no quote.
COMMENT_RE = re.compile(r'^[^\x00-\x1f\x7f\x85\u2028\u2029{}"\\]{1,200}\Z')
# Text that becomes a quoted value in the compose file: one line.
ARG_RE = re.compile(r"^[^\x00-\x1f\x7f\x85\u2028\u2029]{0,1024}\Z")
UID_MIN, UID_MAX = 10000, 59999
# A writable path may not be one of these, nor sit under the last three.
SYSTEM_PATHS = {"/", "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/proc", "/root",
                "/sbin", "/sys", "/usr", "/var", "/var/lib", "/var/lib/docker", "/var/run", "/run", "/home"}
SYSTEM_TREES = ("/proc/", "/sys/", "/dev/", "/etc/", "/usr/", "/bin/", "/sbin/", "/lib/", "/boot/",
                "/var/lib/docker/", "/run/docker", "/var/run/docker")
# A setting under environment is committed in the clear: these names, and
# SECRET_NAME's, belong in settings instead.
ENV_SECRET = re.compile(r"(CREDENTIAL|PRIVATE)", re.I)
# YAML 1.1 reads 05671 as octal and 1_000 or 1:30 as numbers; a handover
# writes a whole number in plain decimal.
PLAIN_INT = re.compile(r"^-?(0|[1-9][0-9]*)\Z")
TIERS = {"noswap": "vps-noswap.slice", "batch": "vps-batch.slice", "data": "vps-data.slice"}


def load_yaml(raw):
    """The handover as plain Python values. Anchors, aliases, explicit tags,
    duplicate keys and more than one document are refused: a handover is a
    small, flat record, and each of those exists only to make one say more
    than it seems to."""
    try:
        import yaml
    except ImportError:
        raise Refused("reading a handover.yaml needs PyYAML, which this Python does not have "
                      "(pip install -r scaffold/requirements.txt, or pip install pyyaml)")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("it is not UTF-8 text")
    if not TEXT_RE.match(text):
        raise Refused("it holds control characters")
    try:
        documents = 0
        for ev in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(ev, yaml.AliasEvent) or getattr(ev, "anchor", None):
                raise Refused("it uses a YAML anchor or alias; write each value out in full")
            if isinstance(ev, yaml.ScalarEvent) and ev.tag is not None and not ev.implicit[0] \
                    and not ev.implicit[1]:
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
                raise Refused(f"the number {clean(node.value)[:40]} is not written in plain decimal; "
                              "write it without a leading 0, an underscore or a colon, or in quotes if it is text")
            return int(node.value)

        Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
        Strict.add_constructor("tag:yaml.org,2002:int", integer)
        return yaml.load(text, Loader=Strict)
    except yaml.YAMLError as e:
        raise Refused(f"it is not valid YAML ({clean(str(e).splitlines()[0])[:120]})")
    except RecursionError:
        raise Refused("it nests too deeply")


def want(value, kind, what, fix=""):
    """value when it has the Python type kind (bool is never an int here)."""
    ok = isinstance(value, kind) and not (kind is int and isinstance(value, bool))
    if not ok:
        names = {str: "text", int: "a whole number", list: "a list", dict: "a mapping", bool: "true or false"}
        raise Refused(f"{what} is not {names.get(kind, kind.__name__)}" + (f"; {fix}" if fix else ""))
    return value


def fields(d, allowed, required, what):
    want(d, dict, what)
    unknown = sorted(set(d) - allowed)
    if unknown:
        raise Refused(f"{what} has fields this format does not have: {', '.join(clean(k)[:40] for k in unknown[:10])}")
    missing = sorted(required - set(d))
    if missing:
        raise Refused(f"{what} is missing {', '.join(missing)}")


def comment_text(value, what):
    want(value, str, what)
    if not COMMENT_RE.match(value) or value != value.strip():
        raise Refused(f"{what} must be one line of at most 200 characters, without braces, quotes or "
                      "backslashes, because it is written into a snippet comment that the route renderer reads")
    return value


def arg_list(value, what):
    want(value, list, what)
    if not value or len(value) > 64:
        raise Refused(f"{what} must be a list of 1 to 64 strings")
    for x in value:
        if not (isinstance(x, str) and ARG_RE.match(x)):
            raise Refused(f"{what} must hold strings of one line each")
    return value


def compose_arg(text):
    """A string as a quoted compose value: compose interpolates $, so each one
    is doubled and reaches the container as written."""
    return q(text.replace("$", "$$"))


def check_image(h, root):
    """Check an image handover; return the files to write and what the person must do."""
    want(h, dict, "the handover", "the file must be a YAML mapping of the fields in "
                                  "docs/adding-an-existing-image.md")
    unknown = sorted(set(h) - IMAGE_TOP)
    if unknown:
        raise Refused("it has fields this format does not have: " + ", ".join(clean(k)[:40] for k in unknown[:10])
                      + ". A published port, a capability, a privileged container and other mounts cannot be "
                      "asked for (docs/adding-an-existing-image.md, \"When the image needs what the rules forbid\")")
    missing = sorted(IMAGE_TOP - IMAGE_OPTIONAL - set(h))
    if missing:
        raise Refused(f"it is missing {', '.join(missing)}")
    if type(h["handover"]) is not int or h["handover"] != VERSION:
        raise Refused(f"it is handover version {clean(h['handover'])}, and this script reads version {VERSION}")

    app = want(h["app"], str, "app")
    check_app_name(app)
    label = comment_text(h["label"], "label")
    repository = ""
    if "repository" in h:
        repository = want(h["repository"], str, "repository")
        if not (LINE_RE.match(repository) and re.match(r"^https://[^\s]+\Z", repository)):
            raise Refused("repository must be the https address of the image's source")

    image = want(h["image"], str, "image")
    m = REF_RE.match(image)
    if not m:
        if "@sha256:" not in image:
            raise Refused(f"image {clean(image)[:120]} is not pinned by digest. Find the digest with "
                          "docker buildx imagetools inspect <name>:<tag> and write <name>:<tag>@sha256:<digest>")
        raise Refused("image must be <name>:<tag>@sha256:<64 hex digits>, in lower case, with both the tag "
                      "(which Renovate follows) and the digest")
    repo, tag = m.group(1), m.group(2)

    host = want(h["host"], str, "host")
    if not HOST_RE.match(host):
        raise Refused("host is not <subdomain>.{$DOMAIN}")
    if host.split(".", 1)[0] == "auth":
        raise Refused("host auth.{$DOMAIN} belongs to the sign-in gateway; choose another subdomain")
    served = hosts_in_use(root, app)
    if host in served:
        raise Refused(f"host {host} is already served by apps/{served[host]}; choose another subdomain")

    port = want(h["port"], int, "port")
    if not 1 <= port <= 65535:
        raise Refused("port is not a port number")
    if port < 1024:
        raise Refused(f"port {port} is below 1024, which a non-root app cannot listen on without a capability. "
                      "Set the app's own listening port to 1024 or above through its setting "
                      "(often PORT, or a --port argument in command), and write that port here")

    user = want(h["user"], str, "user", 'write it in quotes, such as "10050:10050"')
    um = USER_RE.match(user)
    if not um:
        raise Refused('user must be a numeric uid and gid, such as "10050:10050"; a name hides the uid from the '
                      "compose audit")
    uid, gid = int(um.group(1)), int(um.group(2))
    if uid != gid:
        raise Refused(f'user gives the uid {uid} and the gid {gid}; use the same number for both, such as "{uid}:{uid}"')
    for n, what in ((uid, "uid"), (gid, "gid")):
        if n == 0:
            raise Refused(f"the {what} is 0, which is root. Choose an unused number from {UID_MIN} to {UID_MAX}, "
                          "and see docs/adding-an-existing-image.md, \"Run as a uid of the app's own\"")
        if n in (1000, 65532):
            raise Refused(f"the {what} {n} is the host's deploy account or the uid the kit's apps share. "
                          f"Choose an unused number from {UID_MIN} to {UID_MAX}")
        if not UID_MIN <= n <= UID_MAX:
            raise Refused(f"the {what} {n} is outside {UID_MIN} to {UID_MAX}, the range kept for apps that bring "
                          "their own image, clear of the host's accounts and the kit's shared uid")
    taken = uids_in_use(root, app)
    if uid in taken:
        free = next(n for n in range(UID_MIN, UID_MAX + 1) if n not in taken)
        raise Refused(f"the uid {uid} is already used by apps/{taken[uid]}, and two apps with one uid can read each "
                      f"other's files. Choose another, such as {free}")

    entrypoint = arg_list(h["entrypoint"], "entrypoint") if "entrypoint" in h else None
    command = arg_list(h["command"], "command") if "command" in h else None

    health = h["health"]
    fields(health, {"test", "start_period", "interval", "timeout", "retries"}, {"test"}, "health")
    test = arg_list(health["test"], "health.test")
    if test[0] not in ("CMD", "CMD-SHELL") or len(test) < 2 or (test[0] == "CMD-SHELL" and len(test) != 2) \
            or not test[1].strip():
        raise Refused("health.test must be [CMD, <program>, <arguments>...] or [CMD-SHELL, <one command line>]. "
                      "An image without curl can use its own runtime; docs/adding-an-existing-image.md, "
                      "\"A health check\", has examples")
    timing = {"start_period": "120s", "interval": "30s", "timeout": "5s"}
    for k in timing:
        if k in health:
            v = want(health[k], str, f"health.{k}", "write it as text, such as 120s or 2m")
            if not DURATION_RE.match(v):
                raise Refused(f"health.{k} is not a duration such as 30s, 2m or 1m30s")
            timing[k] = v
    retries = 3
    if "retries" in health:
        retries = want(health["retries"], int, "health.retries")
        if not 1 <= retries <= 20:
            raise Refused("health.retries must be from 1 to 20")

    writable = h.get("writable", [])
    want(writable, list, "writable")
    if len(writable) > 32:
        raise Refused("writable lists more than 32 paths")
    paths, volumes, tmpfs = [], [], []
    for i, w in enumerate(writable, 1):
        kind = w.get("as") if isinstance(w, dict) else None
        allowed = {"path", "as", "size"} if kind == "tmpfs" else {"path", "as", "volume"}
        fields(w, allowed, allowed - {"size"}, f"writable entry {i}")
        path = want(w["path"], str, f"writable entry {i}'s path")
        if not WPATH_RE.match(path) or any(part in (".", "..") for part in path.split("/")):
            raise Refused(f"writable entry {i}'s path must be an absolute path of letters, digits, '.', '_' and '-', "
                          "without . or .. parts or a trailing /")
        if path in SYSTEM_PATHS or any((path + "/").startswith(t) for t in SYSTEM_TREES) or "docker.sock" in path:
            raise Refused(f"writable entry {i} makes {path} writable, which is a system directory. List the app's "
                          "own directories instead, as docker diff shows them")
        for other in paths:
            if path == other or path.startswith(other + "/") or other.startswith(path + "/"):
                raise Refused(f"writable lists {other} and {path}, one inside the other or twice; list each "
                              "directory once")
        paths.append(path)
        if kind not in ("data", "cache", "tmpfs"):
            raise Refused(f"writable entry {i}'s as must be data, cache or tmpfs")
        if kind == "tmpfs":
            size = "64m"
            if "size" in w:
                size = want(w["size"], str, f"writable entry {i}'s size", "write it as text, such as 64m")
                if not SIZE_RE.match(size):
                    raise Refused(f"writable entry {i}'s size is not a size such as 64m")
            tmpfs.append((path, size))
        else:
            vol = want(w["volume"], str, f"writable entry {i}'s volume")
            if not VOLUME_RE.match(vol):
                raise Refused(f"writable entry {i}'s volume must be lower-case letters, digits and _, "
                              "starting with a letter")
            if any(vol == v for v, _, _ in volumes):
                raise Refused(f"the volume {vol} is named twice; give each writable path a volume of its own")
            volumes.append((vol, path, kind))

    memory = want(h["memory"], str, "memory", "write it as text, such as 256m")
    if not MEM_RE.match(memory):
        raise Refused("memory is not a size such as 256m or 1g")
    mem_mib = int(memory[:-1]) * (1024 if memory.endswith("g") else 1)
    if mem_mib < 16:
        raise Refused("memory is below 16m, which no app starts in")
    pids = want(h["pids"], int, "pids")
    if not 16 <= pids <= 4096:
        raise Refused("pids must be from 16 to 4096")
    tier = h.get("tier", "noswap")
    if tier not in TIERS:
        raise Refused("tier must be noswap, batch or data")

    data_class = h["data_class"]
    if data_class not in ("none", "personal", "health"):
        raise Refused("data_class must be none, personal or health")
    migration = h["migration"]
    if migration not in ("none", "compatible", "incompatible"):
        raise Refused("migration must be none, compatible or incompatible. Say incompatible unless the app's "
                      "release notes promise that an older version reads what a newer one writes")

    guard = h["guard"]
    fields(guard, {"site", "reason", "paths"}, {"site"}, "guard")
    site = want(guard["site"], str, "guard.site")
    if site != "public" and not ROLE_RE.match(site):
        raise Refused("guard.site must be a role name, such as user, or public")
    if site == "public":
        if "reason" not in guard:
            raise Refused("guard.site is public, so guard.reason must say why anyone may read the site")
        reason = comment_text(guard["reason"], "guard.reason")
    elif "reason" in guard:
        raise Refused("guard.reason is read only for a public site; remove it")
    else:
        reason = ""
    rules, used = [], ({site} if site != "public" else set())
    gpaths = guard.get("paths", [])
    want(gpaths, list, "guard.paths")
    if len(gpaths) > 64:
        raise Refused("guard.paths lists more than 64 entries")
    for i, p in enumerate(gpaths, 1):
        want(p, dict, f"guard.paths entry {i}")
        if ("role" in p) == ("public" in p):
            raise Refused(f"guard.paths entry {i} must give either role or public, and not both")
        fields(p, {"match", "role", "public"}, {"match"}, f"guard.paths entry {i}")
        match = want(p["match"], str, f"guard.paths entry {i}'s match")
        pats = match.split(" ")
        if not pats or len(pats) > 16 or not all(MATCH_RE.match(x) for x in pats):
            raise Refused(f"guard.paths entry {i}'s match must be one to 16 paths starting with /, separated by "
                          "single spaces, such as /admin /admin/*")
        if "role" in p:
            role = want(p["role"], str, f"guard.paths entry {i}'s role")
            if not ROLE_RE.match(role) or role == "public":
                raise Refused(f"guard.paths entry {i}'s role is not a role name; a public path gives public: "
                              "and its reason instead")
            used.add(role)
            rules.append((pats, "role", role))
        elif site == "public":
            raise Refused(f"guard.paths entry {i} is public on a site that is already public; remove it")
        else:
            rules.append((pats, "public", comment_text(p["public"], f"guard.paths entry {i}'s public reason")))

    hr = want(h["roles"], dict, "roles")
    if set(hr) != used:
        extra, missing = sorted(set(hr) - used), sorted(used - set(hr))
        raise Refused("roles must answer exactly the roles that guard names"
                      + (f"; guard names no {', '.join(clean(x)[:40] for x in extra)}" if extra else "")
                      + (f"; no answer for: {', '.join(missing)}" if missing else ""))
    labels, who = {}, {}
    for r, v in hr.items():
        if r == "user":
            who[r] = comment_text(v, "roles.user")
            continue
        fields(v, {"label", "who"}, {"label", "who"}, f"roles.{r}",)
        labels[r] = comment_text(v["label"], f"roles.{r}.label")
        who[r] = comment_text(v["who"], f"roles.{r}.who")

    out = h["outbound"]
    want(out, dict, "outbound", "write outbound: {hosts: []} for an app that sends nothing outside")
    if out.get("any") is not None:
        fields(out, {"any", "reason"}, {"any", "reason"}, "outbound")
        if out["any"] is not True:
            raise Refused("outbound.any must be true, or left out")
        egress = ("open", [], comment_text(out["reason"], "outbound.reason"))
    else:
        fields(out, {"hosts", "reason"}, {"hosts"}, "outbound")
        hosts = want(out["hosts"], list, "outbound.hosts")
        if len(hosts) > 64 or not all(isinstance(x, str) and OUT_HOST_RE.match(x) for x in hosts):
            raise Refused("outbound.hosts must list host names in lower case, each optionally with :587 or :465 "
                          "for a mail relay")
        if len(set(hosts)) != len(hosts):
            raise Refused("outbound.hosts names a host twice")
        if hosts and "reason" not in out:
            raise Refused("outbound.reason must say what the app sends to those hosts")
        egress = ("hosts", hosts, comment_text(out["reason"], "outbound.reason") if hosts else "")

    s = h["settings"]
    fields(s, {"required", "optional"}, {"required", "optional"}, "settings")
    required = str_list(s["required"], SETTING_RE, "settings.required")
    optional = str_list(s["optional"], SETTING_RE, "settings.optional")
    names = required + optional
    if len(set(names)) != len(names):
        raise Refused("settings names a setting twice, or in both required and optional")

    env = h.get("environment", {})
    want(env, dict, "environment")
    if len(env) > MAX_ITEMS:
        raise Refused("environment holds too many settings")
    for k, v in env.items():
        if not SETTING_RE.match(k):
            raise Refused(f"environment's {clean(k)[:40]} is not a setting name in capitals")
        if SECRET_NAME.search(k.upper()) or ENV_SECRET.search(k):
            raise Refused(f"environment's {k} looks like a credential, and the compose file is committed in the "
                          f"clear. Move it to settings.required and set it with scripts/set-app-secret.sh {app} {k} "
                          "--prompt")
        if k in names:
            raise Refused(f"{k} is under both environment and settings; keep it in one")
        want(v, str, f"environment's {k}", 'write the value in quotes, such as "false" or "3000"')
        if not ARG_RE.match(v):
            raise Refused(f"environment's {k} must be one line")
        if "$" in v.replace("$$", "").replace("${DOMAIN}", ""):
            raise Refused(f"environment's {k} uses $; ${{DOMAIN}} is the only substitution, and $$ writes a "
                          "literal $")
        if LONG_RUN.search(v) and not v.startswith("/") and "://" not in v:
            raise Refused(f"environment's {k} has a value that looks like a credential; move it to settings and set "
                          "it with scripts/set-app-secret.sh")

    accounts = h["accounts"]
    if not (isinstance(accounts, list) and len(accounts) <= MAX_ITEMS):
        raise Refused("accounts is not a list")
    for i, a in enumerate(accounts):
        if not (isinstance(a, dict) and set(a) == {"provider", "purpose", "settings"}
                and isinstance(a["provider"], str) and LINE_RE.match(a["provider"])
                and isinstance(a["purpose"], str) and LINE_RE.match(a["purpose"])):
            raise Refused(f"account {i + 1} needs a provider, a purpose and its settings, each on one line")
        for name in str_list(a["settings"], SETTING_RE, f"account {i + 1}'s settings"):
            if name not in names:
                raise Refused(f"account {i + 1} names the setting {name}, which settings does not list")

    notes = h.get("notes", [])
    if not (isinstance(notes, list) and len(notes) <= MAX_ITEMS
            and all(isinstance(n, str) and LINE_RE.match(n) for n in notes)):
        raise Refused("notes is not a list of lines")

    spec = {"app": app, "label": label, "image": image, "host": host, "port": port, "uid": uid, "gid": gid,
            "entrypoint": entrypoint, "command": command, "test": test, "timing": timing, "retries": retries,
            "volumes": volumes, "tmpfs": tmpfs, "memory": memory, "pids": pids, "tier": tier,
            "data_class": data_class, "migration": migration, "site": site, "reason": reason, "rules": rules,
            "labels": labels, "egress": egress, "env": env, "required": required, "optional": optional}
    files = {"docker-compose.yml": image_compose(spec), f"{app}.caddy": image_caddy(spec),
             ".env.example": image_env(app, required, optional),
             "accounts.yaml": accounts_yaml(app, accounts, names)}
    data = [v for v in volumes if v[2] == "data"]
    if data:
        files["backup.env.example"] = image_backup_env(app, data)
    warnings = []
    if mem_mib > 1024:
        warnings.append(f"memory is {memory}, more than a quarter of a 2 GB server. Measure the app with "
                        "docker stats and lower it if you can")
    return files, {"app": app, "image": image, "host": host, "required": required,
                   "backup": ["SERVICE_NAME", "RESTIC_REPOSITORY", "RESTIC_PASSWORD", "BACKUP_PATHS"] if data else [],
                   "roles": who, "accounts": accounts, "members": [], "data_class": data_class,
                   "notes": notes, "repository": repository, "commit": "", "examples": {},
                   "kind": "image", "caches": [f"{app}_{v}" for v, _, k in volumes if k == "cache"],
                   "registry": repo.split("/", 1)[0] if "." in repo.split("/", 1)[0] and "/" in repo else "",
                   "tag": tag, "warnings": warnings}


def hosts_in_use(root, app):
    """{site address: app} for the sites other apps' snippets serve."""
    served = {}
    apps = root / "apps"
    if not apps.is_dir():
        return served
    for f in sorted(apps.glob("*/*.caddy")):
        if f.parent.name == app:
            continue
        try:
            text = f.read_text(errors="replace")
        except OSError:
            continue
        for m in re.finditer(r"(?m)^([^\s#(][^\s{]*)\s*\{", text):
            for addr in m.group(1).split(","):
                served.setdefault(addr.strip(), f.parent.name)
    return served


def uids_in_use(root, app):
    """{uid: app} for the uids other apps' compose files run as."""
    taken = {}
    apps = root / "apps"
    if not apps.is_dir():
        return taken
    for f in sorted(apps.glob("*/docker-compose.yml")):
        if f.parent.name == app:
            continue
        try:
            text = f.read_text(errors="replace")
        except OSError:
            continue
        for m in re.finditer(r"(?m)^\s*user:\s*[\"']?([0-9]+)", text):
            taken.setdefault(int(m.group(1)), f.parent.name)
    return taken


def image_compose(sp):
    app, uid_gid = sp["app"], f"{sp['uid']}:{sp['gid']}"
    out = [f"# Added by register-app from the image handover of {app}", "# (scaffold/docs/adding-an-existing-image.md). "
           "The image is pinned by digest,", "# and Renovate proposes each new digest of its tag.", "services:"]
    if sp["volumes"]:
        checks = "; ".join(f'[ "$$(stat -c %u:%g {p})" = "{uid_gid}" ] || chown -R {uid_gid} {p}'
                           for _, p, _ in sp["volumes"])
        out += [f"  # One-shot: a fresh named volume belongs to root, and {app} runs as",
                f"  # {uid_gid}. This gives each volume to that uid when it is not already",
                "  # the owner, with no network and only the capabilities chown needs.",
                f"  {app}{lib.IMAGE_INIT_SUFFIX}:",
                f"    image: {INIT_IMAGE}",
                '    restart: "no"',
                '    user: "0:0"',
                "    cap_drop:", "      - ALL",
                "    cap_add:", "      - CHOWN", "      - DAC_OVERRIDE",
                "    security_opt:", "      - no-new-privileges:true",
                "    read_only: true",
                "    mem_limit: 64m",
                "    pids_limit: 32",
                "    network_mode: none",
                f"    entrypoint: [\"/bin/sh\", \"-c\", {q(checks)}]",
                "    volumes:"]
        out += [f"      - {app}_{v}:{p}" for v, p, _ in sp["volumes"]]
        out += ["    labels:", '      - "vps-scaffold.audit=init-volume-owner"', ""]
    out += [f"  {lib.compose_service_key(app)}:",
            f"    image: {sp['image']}",
            "    restart: unless-stopped"]
    if sp["volumes"]:
        out += ["    depends_on:", f"      {app}{lib.IMAGE_INIT_SUFFIX}:", "        condition: service_completed_successfully"]
    if sp["entrypoint"] is not None:
        out.append(f"    entrypoint: [{', '.join(compose_arg(x) for x in sp['entrypoint'])}]")
    if sp["command"] is not None:
        out.append(f"    command: [{', '.join(compose_arg(x) for x in sp['command'])}]")
    out += ["    # CIS Docker section 5 hardening. The audit and CI check every line.",
            f'    user: "{uid_gid}"',
            "    cap_drop:", "      - ALL",
            "    security_opt:", "      - no-new-privileges:true",
            "    read_only: true"]
    if sp["tmpfs"]:
        out.append("    tmpfs:")
        out += [f"      - {p}:size={size}" for p, size in sp["tmpfs"]]
    out += ["    # The deploy writes .env from secrets/apps/" + app + "/.env.sops. It is optional",
            "    # here so that docker compose config works without it.",
            "    env_file:", "      - path: ./.env", "        required: false"]
    if sp["env"]:
        out.append("    environment:")
        out += [f"      {k}: {q(v)}" for k, v in sorted(sp["env"].items())]
    if sp["volumes"]:
        out += ["    # nocopy: the volume starts empty rather than taking the image's files",
                "    # and their owner, which would undo the init's chown.",
                "    volumes:"]
        for v, p, _ in sp["volumes"]:
            out += ["      - type: volume", f"        source: {app}_{v}", f"        target: {p}",
                    "        volume:", "          nocopy: true"]
    out += [f"    cgroup_parent: {TIERS[sp['tier']]}",
            f"    mem_limit: {sp['memory']}",
            f"    pids_limit: {sp['pids']}",
            "    healthcheck:",
            f"      test: [{', '.join(compose_arg(x) for x in sp['test'])}]",
            f"      interval: {sp['timing']['interval']}",
            f"      timeout: {sp['timing']['timeout']}",
            f"      retries: {sp['retries']}",
            f"      start_period: {sp['timing']['start_period']}",
            "    labels:",
            "      # Whether the previous image can read what this one writes, which decides",
            "      # whether a failed deploy may go back by itself (docs/04).",
            f'      vps-scaffold.deploy.migration: "{sp["migration"]}"',
            "    # No ports: Caddy reaches the app on its generated proxy network."]
    if sp["volumes"]:
        out += ["", "volumes:"] + [f"  {app}_{v}:" for v, _, _ in sp["volumes"]]
    return "\n".join(out) + "\n"


def image_caddy(sp):
    app, up = sp["app"], f"{sp['app']}:{sp['port']}"
    out = [f"# Added by register-app from the image handover of {app}.",
           "# Keep comments free of braces: the server's route renderer counts them.",
           f"# scaffold-app: {app}",
           f'# scaffold-app-label: "{sp["label"]}"']
    if sp["labels"]:
        out.append("# scaffold-roles: " + " ".join(f'{r} "{lbl}"' for r, lbl in sorted(sp["labels"].items())))
    out.append(f"# scaffold-data: {sp['data_class']} -- the class the app's handover declares")
    kind, hosts, why = sp["egress"]
    if kind == "open":
        out.append(f"# scaffold-egress-open -- {why}")
    elif hosts:
        out.append(f"# scaffold-egress: {' '.join(hosts)} -- {why}")
    else:
        out.append("# The app sends nothing outside the server (its handover lists no outbound hosts).")

    def public_proxy(indent):
        return [f"{indent}reverse_proxy {up} {{", f"{indent}\timport strip_public", f"{indent}}}"]

    if sp["site"] == "public" and not sp["rules"]:
        out.append(f"# scaffold-lint: public -- {sp['reason']}")
        out += [f"{sp['host']} {{"] + public_proxy("\t") + ["}"]
        return "\n".join(out) + "\n"
    out.append(f"{sp['host']} {{")
    for n, (pats, kind, val) in enumerate(sp["rules"], 1):
        out += [f"\t@p{n} path {' '.join(pats)}", f"\thandle @p{n} {{"]
        if kind == "role":
            out.append(f'\t\timport role "{app}" "{val}" {up}')
        else:
            out.append(f"\t\t# scaffold-lint: open-path -- {' '.join(pats)}: {val}")
            out += public_proxy("\t\t")
        out.append("\t}")
    out.append("\thandle {")
    if sp["site"] == "public":
        out.append(f"\t\t# scaffold-lint: open-path -- /*: {sp['reason']}")
        out += public_proxy("\t\t")
    else:
        out.append(f'\t\timport role "{app}" "{sp["site"]}" {up}')
    out += ["\t}", "}"]
    return "\n".join(out) + "\n"


def image_env(app, required, optional):
    out = [f"# The setting names {app} reads. Set each one in the server repo's",
           f"# secrets/apps/{app}/.env.sops with scripts/set-app-secret.sh, and the deploy",
           "# writes the .env on the server. A commented name is optional."]
    if not required and not optional:
        out.append("# The app reads no settings from its .env.")
    out += [f"{n}=" for n in required] + [f"#{n}=" for n in optional]
    return "\n".join(out) + "\n"


def image_backup_env(app, data):
    paths = ":".join(f"/var/lib/docker/volumes/deploy_{app}_{v}/_data" for v, _, _ in data)
    return "\n".join([
        f"# The backup settings for {app}. Set each one in the server repo's",
        f"# secrets/backup/services/{app}.env.sops with scripts/set-app-secret.sh",
        "# --prompt --backup, and the deploy installs the file for restic. A SQLite database",
        "# under BACKUP_PATHS is copied from a consistent snapshot, never the live file.",
        f"SERVICE_NAME={app}",
        f"RESTIC_REPOSITORY=s3:s3.amazonaws.com/CHANGE_ME/backups/{app}-backup",
        "# python3 -c \"import secrets; print(secrets.token_urlsafe(32))\", and keep a",
        "# copy in the password manager: without it the backups cannot be read.",
        "RESTIC_PASSWORD=",
        f"BACKUP_PATHS={paths}",
    ]) + "\n"


def server_class(root):
    path = root / "ansible" / "inventory.yml"
    if not path.is_file():
        return None
    found = set(re.findall(r"(?m)^\s*provision_data_class:\s*[\"']?(public|personal|health)[\"']?\s*(?:#.*)?$",
                           path.read_text(errors="replace")))
    return found.pop() if len(found) == 1 else None


def next_steps(root, info):
    app, steps = info["app"], []
    sub = info["host"].split(".", 1)[0]
    compose = root / "docker-compose.yml"
    included = compose.is_file() and re.search(rf"(?m)^\s*-\s*apps/{re.escape(app)}/docker-compose\.yml\s*$",
                                               compose.read_text(errors="replace"))
    steps.append(f"Review apps/{app}/ with git status and git diff.")
    if not included:
        steps.append(f"Add \"  - apps/{app}/docker-compose.yml\" to the include: list in docker-compose.yml.")
    steps.append("Render the routes: bash scaffold/docker/render-caddy-routes.sh && git add .generated")
    for name in info["required"]:
        value = info["examples"].get(name, "")
        hint = ""
        if name == "PUBLIC_URL":
            hint = f" (https://{sub}.<the server's domain>)"
        elif value and "CHANGE_ME" not in value and not SECRET_NAME.search(name):
            hint = f" (the app's example is {clean(value)[:80]})"
        steps.append(f"Set {name}{hint}: bash scripts/set-app-secret.sh {app} {name} --prompt")
    if info["backup"]:
        steps.append(f"If the app holds anything worth keeping, set the backup settings with "
                     f"bash scripts/set-app-secret.sh --prompt --backup {app} <NAME>: {', '.join(info['backup'])}.")
    if info["accounts"]:
        steps.append(f"Record who owns and pays for each account in apps/{app}/accounts.yaml, and its vault item, "
                     "then set its settings as above.")
    for name in info.get("caches", []):
        steps.append(f"The volume {name} holds a cache, which is not backed up: add the line "
                     f"\"{name}  a cache the app fills again\" to backup/exempt-volumes.txt.")
    if info["members"]:
        steps.append(f"The app reads the members of {', '.join(info['members'])}: set the shared token as "
                     "\"Group members\" in the app template's docs/DEPLOYING.md describes.")
    cls = server_class(root)
    rank = {"none": 0, "public": 0, "personal": 1, "health": 2}
    if cls is not None and rank[info["data_class"]] > rank[cls]:
        steps.append(f"The app declares {info['data_class']} information, and this server is set up for {cls} at most "
                     "(provision_data_class in ansible/inventory.yml). The deploy's declaration check refuses it "
                     "until the server's class is raised.")
    image_handover = info.get("kind") == "image"
    if image_handover:
        if info["registry"]:
            steps.append(f"If the image on {info['registry']} is private, the server must be signed in to that "
                         "registry before the first deploy (docs/04-server-repo.md).")
        steps.append(f"Point {sub}.<the server's domain> at the server.")
        steps.append("Push a signed commit to a branch and open a pull request. "
                     "Wait for its Compose Smoke check to pass before merging.")
    else:
        steps.append(f"Point {sub}.<the server's domain> at the server, then commit signed and push.")
    steps.append("Once the app is deployed, give its roles on the sign-in service's admin pages, as the author asked:")
    steps += [f"    {r}: {clean(who)}" for r, who in sorted(info["roles"].items())]
    if not image_handover:
        steps.append("If the image is private, the server must be signed in to GHCR before the first deploy "
                     "(the app template's docs/DEPLOYING.md, \"A private image\").")
    return steps


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("handover", help="an image handover in YAML or an existing handover.json")
    ap.add_argument("--root", default=".", help="the server repo (default: the current directory)")
    ap.add_argument("--check", action="store_true", help="check the handover and write nothing")
    ap.add_argument("--force", action="store_true", help="replace the files it writes in an existing apps/<name>/")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    inside = Path(args.handover).resolve()
    if (root / "apps") in inside.parents:
        print("register-app: refused: the handover is inside apps/, where it would be committed with the app. "
              "Move it to the root of the server repo, outside apps/.", file=sys.stderr)
        return 1
    try:
        raw = Path(args.handover).read_bytes()
    except OSError as e:
        print(f"register-app: cannot read {args.handover}: {e.strerror}", file=sys.stderr)
        return 2
    if not (root / "apps").is_dir() and not args.check:
        print(f"register-app: {root} has no apps/ folder; run it from the server repo, or give --root", file=sys.stderr)
        return 2
    try:
        if len(raw) > MAX_FILE:
            raise Refused("it is larger than 4 MiB")
        if Path(args.handover).suffix.lower() in (".yaml", ".yml"):
            if len(raw) > MAX_TEXT:
                raise Refused("it is larger than 256 KiB")
            files, info = check_image(load_yaml(raw), root)
        else:
            try:
                h = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=refuse_constant)
            except (ValueError, RecursionError) as e:
                raise Refused(f"it is not valid JSON ({clean(e)[:80]})")
            files, info = check(h)
    except Refused as e:
        print(f"register-app: refused: {clean(e)}.", file=sys.stderr)
        return 1
    for n in info["notes"]:
        print(f"register-app: note from the author's handover: {clean(n)}")
    for w in info.get("warnings", []):
        print(f"register-app: warning: {clean(w)}.")
    if args.check:
        print(f"register-app: the handover of {info['app']} is sound.")
        return 0
    target = root / "apps" / info["app"]
    links = [p for p in [root / "apps", target, *(target / name for name in files)] if p.is_symlink()]
    if links:
        print(f"register-app: refused: {links[0].relative_to(root)} is a symbolic link, and register-app writes "
              "only real files inside the repo. Remove the link first.", file=sys.stderr)
        return 1
    if target.exists() and not args.force:
        print(f"register-app: refused: apps/{info['app']} already exists. Give --force to replace the files "
              "register-app writes, and check git diff before committing.", file=sys.stderr)
        return 1
    target.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (target / name).write_text(text)
    source = info["repository"] + (f" at {info['commit'][:12]}" if info["commit"] else "")
    print(f"register-app: wrote apps/{info['app']}/ ({', '.join(sorted(files))})"
          + (f" from {clean(source)}" if source else "") + ". Nothing has been committed.")
    print("\nWhat remains:")
    n = 0
    for step in next_steps(root, info):
        if step.startswith("    "):
            print(step)
        else:
            n += 1
            print(f"{n}. {step}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
