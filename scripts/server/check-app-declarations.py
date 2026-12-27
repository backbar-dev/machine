#!/usr/bin/env python3
"""check-app-declarations.py -- compare each image's declaration with what
this server allows (docs/04 "What an app may declare").

A kit app's image carries its declaration in the label
org.vps-app-kit.declaration: its data class, the outside services and mail
server it sends to, its roles, card roles and card pages, the groups whose
members it reads, and its open paths. The digest covers the label, so it
cannot change under a reviewed pin. This check reads it without running the
image and compares it with the server repo:

  - the server's data class (provision_data_class in ansible/inventory.yml),
    lowered for one app by "# scaffold-data: <class> -- <why>" in its snippet;
  - on a demonstration server only, the server owner's statement that one
    copy holds only fictional records, "# scaffold-data-fictional: personal --
    <why>" in its .caddy snippet (never its compose file). It admits an image that declares personal
    information on a server whose class is public and which sets
    provision_demo_server: true, or behind the one gateway that
    provision_demo_gateway names, and nowhere else. It never admits health
    information, and the image's own class is still reported as it is;
  - the hosts the app may reach, from "# scaffold-egress: <hosts> -- <why>";
  - the card roles and card pages the app's snippet grants.

One build check holds an app back too, whatever its image declares:

  - an image labelled org.backbar.gateway.build=demo (the sign-in gateway's
    demonstration build) on a server whose ansible/inventory.yml does not
    set provision_demo_server: true, or on one whose provision_data_class
    is personal or health; or one labelled standard on a server marked as a
    demonstration server. A server that runs one demonstration gateway beside
    a standard one names it instead (provision_demo_gateway: auth-<name>),
    and demogateway.py keeps the two apart.

It refuses an image built while one of the app's hard-to-undo decisions (the
organisation's network, the data class, what leaves the server) was still
marked "provisional: HARD:", which the declaration lists under
hard_unconfirmed. That refusal has no switch: it is the one design choice the
platform holds back rather than warns about, because nobody with the
authority has made the decision yet.

A copy declared in backbar.yaml (apps/<copy>/backbar.yaml beside the
server's backbar-decisions.yaml, scaffold/spec/backbar-yaml/v1/) is held back
too, whatever its image, when:

  - the two files fail their schemas or the checks the definition marks
    Tool check, such as an ask without a grant or a stale grant
    (backbarlib.py, as check-backbar.py prints them);
  - its docker-compose.yml, .env.example, Caddy site (<copy>.caddy) or any
    other file render-backbar-compose.py writes differs from what it writes
    from the two files;
  - the image the decisions file pins carries the label
    run.backbar.declaration, and that declaration differs from the copy's
    backbar.yaml (A1). An image without the label is accepted, and the note
    says that the server's administrator wrote its declaration.

In registry mode it also says whether each copy's image is verified (A1):
whether gh attestation verify finds an attestation of predicate type
https://backbar.run/attestation/declaration/v1, signed by Circuit's
app-ci.yml at its main branch or a release tag, whose label_sha256 is the
sha256 of the label's exact bytes. Being verified widens nothing the server
allows, so the answer is a note and never a hold. A check that fails on one
copy holds that copy only.

It also refuses an image that widens what the server holds or sends: a data class
above the allowance, card roles or card pages the snippet grants and the image
does not declare, a host the egress marker does not list once
declarations_enforced is true in .scaffold-server.yml (egress_enforced, which
decides what an app can reach, is not read here), and a first-party image
with no readable declaration once image_signing_enforced is true. A declaration
that cannot be read is refused. Everything else that differs is a warning.

    check-app-declarations.py --labels local --holds FILE    on the box (vps-deploy)
    check-app-declarations.py --labels registry              in server CI
    check-app-declarations.py --markers-only                 marker syntax only

Exit status: 0 when nothing is refused, 1 when an image is refused (each one
is written to --holds as "app<TAB>services<TAB>reason"), 2 when the check
cannot run. vps-deploy runs it as root with python3 -I, so it uses the
standard library only, runs docker with argument lists and never a shell,
and reads each label under a size cap with a strict parser.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

sys.dont_write_bytecode = True  # a release stays as its manifest lists it

LABEL = "org.vps-app-kit.declaration"
# The sign-in gateway's build, demo or standard, and the inventory line that
# marks a demonstration server (docs/04 "What an app may declare").
BUILD_LABEL = "org.backbar.gateway.build"
BUILDS = ("demo", "standard")
SIDE_LABEL = "vps-scaffold.side"  # demogateway.py's, which an image may not carry
# The label in which an app built for Backbar carries its backbar.yaml (A1).
BACKBAR_LABEL = "run.backbar.declaration"
# The wall-clock seconds one backbar.yaml copy's check may take. A copy that
# takes longer is held, and the other copies are checked as usual (R-1).
COPY_SECONDS = int(os.environ.get("CHECK_APP_DECLARATIONS_COPY_SECONDS", "120"))


class CopyTimeout(Exception):
    pass


def within_copy_limit(fn, *args):
    """fn(*args), stopped after COPY_SECONDS by SIGALRM."""
    import signal

    def expired(signum, frame):
        raise CopyTimeout()
    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, COPY_SECONDS)
    try:
        return fn(*args)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
# The attestation that makes an image verified (A1), as Circuit's app-ci.yml
# signs it in its publish job: its predicate type, and the signer, which is
# that reusable workflow at Circuit's main branch or a release tag. The
# predicate's label_sha256 must be the sha256 of the label's exact bytes.
CIRCUIT_SIGNER_WORKFLOW = "backbar-dev/circuit/.github/workflows/app-ci.yml"
CIRCUIT_SIGNER_IDENTITY = (r"^https://github\.com/backbar-dev/circuit/\.github/workflows/app-ci\.yml"
                           r"@refs/(heads/main|tags/v[0-9]+(\.[0-9]+){0,2})$")
ATTESTATION_PREDICATE = "https://backbar.run/attestation/declaration/v1"
DEMO_MARKER = "provision_demo_server"
SCHEMA = 1
# The oldest Circuit whose declarations this check reads
# (v0.17.0 was the first to write hard_unconfirmed). Raise it, and
# scripts/server/declaration-requirements.json with it, whenever FIELDS or
# SCHEMA change; only ever to a Circuit release that exists. Apps' CI reads
# that file (kitlint all), so an app on an older Circuit fails before deploy.
MIN_CIRCUIT = "v0.17.0"
MAX_LABEL = 64 << 10        # the kit refuses to write more
MAX_INSPECT = 1 << 20       # all of an image's labels, as docker prints them
MAX_ITEMS = 256
RANK = {"none": 0, "public": 0, "personal": 1, "health": 2}
HOLDS = {0: "no personal information", 1: "personal information", 2: "health information"}

HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SERVICE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
PATH_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()+,;=:@%/*-]{0,255}$")
# A reference as compose prints it; a tag may hold capitals. Never a leading
# "-", which docker would read as an option.
IMAGE_RE = re.compile(r"^[a-z0-9][A-Za-z0-9._/:@-]{0,254}$")
TEXT_RE = re.compile(r"^[^\x00-\x1f\x7f]{0,512}$")
MARKER_RE = re.compile(r"^\s*#\s*(scaffold-[a-z-]+):\s*(.*?)\s*$")


class Unreadable(Exception):
    """The declaration is present but not one this check can trust."""


class BuildUnreadable(Exception):
    """The gateway's build label is present but not one this check can trust."""


class BackbarUnreadable(Exception):
    """The run.backbar.declaration label is present but not one this check can trust."""


# --- the server repo ---------------------------------------------------------

def settings(root):
    """The flat key: value lines of .scaffold-server.yml (check-server-files validates them)."""
    values = {}
    path = root / ".scaffold-server.yml"
    if path.is_file():
        for raw in path.read_text(errors="replace").splitlines():
            m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*", raw.split("#", 1)[0].rstrip())
            if m:
                values[m.group(1)] = m.group(2).strip("'\"")
    return values


def enforced(values, key):
    """Off only when absent or exactly false: a value nobody can read enforces."""
    return values.get(key, "false") != "false"


def server_class(root):
    """provision_data_class from ansible/inventory.yml, or None when absent or ambiguous."""
    found = {v for v in class_lines(root) if v}
    return found.pop() if len(found) == 1 else None


def class_lines(root):
    """The value of each provision_data_class line in ansible/inventory.yml:
    public, personal or health, or None for a value that is none of them."""
    path = root / "ansible" / "inventory.yml"
    if not path.is_file():
        return []
    out = []
    for v in re.findall(r"(?m)^\s*provision_data_class:\s*(.*?)\s*(?:#.*)?$", path.read_text(errors="replace")):
        v = v.strip("'\"")
        out.append(v if v in ("public", "personal", "health") else None)
    return out


def demo_class_ok(root):
    """True when the inventory allows a demonstration build by its data
    class: it names no class at all, or names exactly public on every line."""
    lines = class_lines(root)
    return all(v == "public" for v in lines)


def demo_server(root):
    """True only when ansible/inventory.yml, parsed as YAML, sets DEMO_MARKER
    to true on every mapping that names it, and names it at least once. A
    line inside a block scalar is text, not a setting, so it never counts,
    and it leaves the server unmarked.
    Anything else, an absent, unreadable or unparsable inventory included,
    is not a demonstration server."""
    path = root / "ansible" / "inventory.yml"
    if not path.is_file():
        return False
    try:
        import yaml
        doc = yaml.safe_load(path.read_text(errors="replace"))
    except Exception:  # no PyYAML, or not YAML: not a demonstration server
        return False
    found = []

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == DEMO_MARKER:
                    found.append(v)
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(doc)
    # The spelling is held to true, "true" or 'true' on each line as written,
    # since YAML also reads yes and True as true; and every line the text
    # holds must be a setting the parser found, so a line inside a block
    # scalar leaves the server unmarked.
    lines = re.findall(r"(?m)^\s*" + DEMO_MARKER + r":\s*(.*?)\s*(?:#.*)?$", path.read_text(errors="replace"))
    return (bool(found) and len(lines) == len(found)
            and all(v is True or v == "true" for v in found)
            and all(v in ("true", "'true'", '"true"') for v in lines))


def no_markers():
    return {"data": None, "fictional": None, "egress": None, "card_roles": set(), "card_pages": set(), "roles": set(),
            "members": set(), "open": set(), "public_site": False, "errors": []}


def app_markers(root, app):
    """The markers in apps/<app>/*.caddy and apps/<app>/docker-compose.yml that
    this check compares with. The compose file is read as render-egress.py
    reads it, so that an app with no site, which has no snippet, can carry its
    scaffold-egress and scaffold-data markers there. A malformed scaffold-data
    or scaffold-egress marker is listed in "errors"."""
    mk = no_markers()
    errors = mk["errors"]
    folder = root / "apps" / app
    # The renderers list snippets with find, which skips links; a linked
    # folder or snippet is refused here too, so no listing reads a file
    # that another skipped.
    if folder.is_symlink():
        errors.append(f"{app}: apps/{app} is a link, not a folder")
        return mk
    files = []
    for f in sorted(folder.glob("*.caddy")):
        if f.is_symlink() or not f.is_file():
            errors.append(f"{app}: apps/{app}/{f.name} is not a regular file")
        else:
            files.append(f)
    compose = root / "apps" / app / "docker-compose.yml"
    if compose.is_file():
        files.append(compose)
    for snippet in files:
        for n, line in enumerate(snippet.read_text(errors="replace").splitlines(), 1):
            m = MARKER_RE.match(line)
            if not m:
                continue
            kind, body = m.groups()
            where = f"{snippet.relative_to(root)}:{n}"
            if kind == "scaffold-data":
                d = re.fullmatch(r"(none|public|personal|health)\s+--\s+\S.*", body)
                if not d:
                    errors.append(f"{where}: the marker must read \"# scaffold-data: <none, personal or health> -- <why>\"")
                elif mk["data"] is not None:
                    errors.append(f"{where}: apps/{app} carries a second scaffold-data marker")
                else:
                    mk["data"] = RANK[d.group(1)]
            elif kind == "scaffold-data-fictional" and snippet.suffix != ".caddy":
                # A compose file can hold the text inside a block scalar, where it
                # is no comment, so the statement is read from the snippet alone.
                errors.append(f"{where}: the scaffold-data-fictional marker belongs in the app's .caddy snippet")
            elif kind == "scaffold-data-fictional":
                # Only personal, and only with a reason: the statement never
                # covers health information.
                d = re.fullmatch(r"personal\s+--\s+(\S.*)", body)
                # The reason must hold a visible letter or digit, not only
                # invisible marks such as U+200B.
                if d and not any(ch.isalnum() for ch in unicodedata.normalize("NFKC", d.group(1))):
                    d = None
                if not d:
                    errors.append(f"{where}: the marker must read \"# scaffold-data-fictional: personal -- <why>\"")
                elif mk["fictional"] is not None:
                    errors.append(f"{where}: apps/{app} carries a second scaffold-data-fictional marker")
                else:
                    mk["fictional"] = d.group(1).strip()
            elif kind == "scaffold-egress":
                e = re.fullmatch(r"(\S+(?:\s+\S+)*?)\s+--\s+\S.*", body)
                # A mail relay carries its port (host:587 or host:465), as the
                # renderer's egress proxy reads it (render-egress.py); the
                # declaration names hosts alone, so the port is dropped here.
                hosts = [re.sub(r":(443|465|587)$", "", h) for h in e.group(1).lower().split()] if e else []
                bad = [h for h in hosts if not HOST_RE.match(h)]
                if not e or bad:
                    errors.append(f"{where}: the marker must read \"# scaffold-egress: <host names> -- <why>\"")
                else:
                    mk["egress"] = (mk["egress"] or set()) | set(hosts)
            elif kind == "scaffold-card-roles":
                mk["card_roles"] |= set(body.split())
            elif kind == "scaffold-card-pages":
                mk["card_pages"] |= set(re.findall(r"(/\S*)\s+\"[^\"]*\"", body))
            elif kind == "scaffold-roles":
                mk["roles"] |= set(re.findall(r"([a-z0-9][a-z0-9_-]*)\s+\"[^\"]*\"", body))
            elif kind == "scaffold-members":
                mk["members"] |= set(body.split("--", 1)[0].split())
            elif kind == "scaffold-lint":
                if body.startswith("public"):
                    mk["public_site"] = True
                elif body.startswith("open-path"):
                    paths = re.sub(r"^open-path\s*(--)?\s*", "", body).split(": ", 1)[0]
                    mk["open"] |= set(paths.split())
    return mk


def held_service(app, service):
    """A generated relay or a named service may be longer than the copy."""
    prefix = app + "--"
    return (SERVICE_RE.fullmatch(service) or service == "egress-" + app or
            (service.startswith(prefix) and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", service[len(prefix):])))


def compose_services(root, use_compose, config_file=None):
    """Images, app owners, the local ports in the resolved stack, and the
    stack itself (None when the compose files were read as text)."""
    owner, local, config = {}, set(), None
    # Each app's compose file first, then any other file in its folder (a
    # file the root includes beside it), which never takes a service from it.
    files = sorted((root / "apps").glob("*/docker-compose.yml"))
    files += sorted(f for ext in ("yml", "yaml") for f in (root / "apps").glob(f"*/*.{ext}") if f not in files)
    for f in files:
        for svc, _ in parse_services(f.read_text(errors="replace")):
            if svc != "caddy":
                owner.setdefault(svc, f.parent.name)
    if config_file or use_compose:
        if config_file:
            text = Path(config_file).read_text()
        else:
            r = subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=root,
                               capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                raise RuntimeError("docker compose config failed: " + r.stderr.strip()[-500:])
            text = r.stdout
        config = json.loads(text)
        services = config.get("services") or {}
        images = {s: (v or {}).get("image", "") for s, v in services.items()}
        local = {s[len("egress-"):] for s, v in services.items()
                 if s.startswith("egress-") and (v or {}).get("ports")}
    else:
        images = {}
        for f in sorted((root / "apps").glob("*/docker-compose.yml")):
            images.update(dict(parse_services(f.read_text(errors="replace"))))
    return images, owner, local, config


def build_refusal(build, demo, class_ok=True, split=None, app=None, svcs=()):
    """The refusal for an image's gateway build label against this server, or
    None. split is the server's one demonstration gateway (demogateway.py)."""
    if split and split.name and build in (None, *BUILDS):
        why = split.build(build, app, list(svcs))
        if why:
            return why
        demo = app == split.name
    if build is None:
        return None
    if build not in BUILDS:
        return f"The image's {BUILD_LABEL} label is not demo or standard."
    if build == "demo" and demo and not class_ok:
        return ("The image is the sign-in gateway's demonstration build, and this server's provision_data_class "
                "in ansible/inventory.yml is not public. A demonstration server holds no personal information; "
                "use the standard build, or record the server's class as public.")
    if build == "demo" and not demo:
        return (f"The image is the sign-in gateway's demonstration build, and this server is not marked as a "
                f"demonstration server ({DEMO_MARKER}: true in ansible/inventory.yml) and names no demonstration "
                f"gateway (provision_demo_gateway). Use the standard build.")
    if build == "standard" and demo:
        return (f"The image is the sign-in gateway's standard build, and this server is marked as a demonstration "
                f"server ({DEMO_MARKER}: true in ansible/inventory.yml). Use the demonstration build.")
    return None


def parse_services(text):
    """(service, image) pairs from a block-style compose file, without PyYAML."""
    out, svc, image = [], None, ""
    in_services, svc_indent, key_indent = False, None, None
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        lead = len(line) - len(line.lstrip())
        if lead == 0:
            if svc:
                out.append((svc, image))
            svc, image, in_services, svc_indent = None, "", line.strip() == "services:", None
            continue
        if not in_services:
            continue
        if svc_indent is None:
            svc_indent = lead
        if lead == svc_indent:
            if svc:
                out.append((svc, image))
            svc, image, key_indent = line.strip().rstrip(":").strip("'\""), "", None
        elif svc and lead > svc_indent:
            if key_indent is None:
                key_indent = lead
            m = re.fullmatch(r"\s*image:\s*(\S+)", line)
            if m and lead == key_indent:
                image = m.group(1).strip("'\"")
    if svc:
        out.append((svc, image))
    return out


# --- the image ---------------------------------------------------------------

def read_capped(cmd):
    """Run cmd (an argument list, never a shell) and return its stdout,
    refusing more than MAX_INSPECT bytes or a wait of two minutes."""
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    except subprocess.TimeoutExpired:
        raise RuntimeError("docker did not answer within two minutes")
    if r.returncode != 0:
        raise RuntimeError("docker could not read the image")
    if len(r.stdout) > MAX_INSPECT:
        raise RuntimeError("docker printed more than 1 MiB of labels")
    return r.stdout.decode("utf-8", "strict")


def labels_of(ref, mode, fixture):
    """The image's declaration label, or None when it has none. Raises RuntimeError when the image cannot be read."""
    return image_labels(ref, mode, fixture)[LABEL]


_RAW_LABELS = {}


def raw_labels(ref, mode, fixture):
    """Each platform's map of labels (or None) for the image, read once per
    run. Raises RuntimeError when the image cannot be read. A fixture maps a
    reference to the declaration text (or null), or to a map of the image's
    labels."""
    if fixture is not None:
        if ref not in fixture:
            raise RuntimeError("the image is not in the fixture")
        given = fixture[ref]
        return [given if isinstance(given, dict) else {LABEL: given}]
    if (ref, mode) not in _RAW_LABELS:
        if mode == "local":
            out = read_capped(["docker", "image", "inspect", "--format", "{{json .Config.Labels}}", "--",
                               by_digest(ref)])
            found = [json.loads(out, parse_constant=refuse_constant)]
        else:
            out = read_capped(["docker", "buildx", "imagetools", "inspect", "--format", "{{json .Image}}", "--", ref])
            img = json.loads(out, parse_constant=refuse_constant)
            imgs = [img] if isinstance(img, dict) and "config" in img else list((img or {}).values())
            found = [((i or {}).get("config") or {}).get("Labels") for i in imgs]
        _RAW_LABELS[(ref, mode)] = found
    return _RAW_LABELS[(ref, mode)]


def image_labels(ref, mode, fixture):
    """{LABEL, BUILD_LABEL and SIDE_LABEL: value or None} for the image; the
    platforms of a multi-platform image must agree on each. Raises
    RuntimeError when the image cannot be read and Unreadable when a label
    is not text."""
    found = raw_labels(ref, mode, fixture)
    return {key: agreed(found, key) for key in (LABEL, BUILD_LABEL, SIDE_LABEL)}


def agreed(found, key):
    """The one value of label key across an image's platforms (each a map of
    labels, or None), or None when none carries it."""
    values = []
    for labels in found:
        if labels is not None and not isinstance(labels, dict):
            raise Unreadable("the image's labels are not a map")
        value = (labels or {}).get(key)
        if value is not None and not isinstance(value, str):
            raise _unreadable(key, "the label is not text", f"the label {key} is not text")
        if value not in values:
            values.append(value)
    if len(values) != 1:
        raise _unreadable(key, "the image's platforms carry different declarations",
                          f"the image's platforms carry different {key} labels")
    return values[0]


def _unreadable(key, declaration, other):
    if key == LABEL:
        return Unreadable(declaration)
    if key == BACKBAR_LABEL:
        return BackbarUnreadable(other)
    return BuildUnreadable(other)


def by_digest(ref):
    """repo@sha256:... for repo:tag@sha256:..., so docker reads the bytes the
    pin names, whatever the tag now points at. A reference with no digest is
    returned as it is."""
    name, at, digest = ref.partition("@")
    if not at:
        return ref
    if ":" in name.rsplit("/", 1)[-1]:
        name = name.rsplit(":", 1)[0]
    return name + "@" + digest


# Punctuation that prose decisions often carry, shown as its nearest ASCII
# rather than as "?".
ASCII_PUNCT = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"',
                             "\u201d": '"', "\u2026": "...", "\u00a0": " "})


def clean(text):
    """Printable ASCII only, so nothing from a label can forge a log line or a hold."""
    # Accents are dropped (é becomes e) and common punctuation mapped first,
    # so a decision written in prose stays readable; anything else outside
    # printable ASCII, controls and direction marks included, is still "?".
    text = unicodedata.normalize("NFKD", text.translate(ASCII_PUNCT))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^\x20-\x7e]", "?", text)


def refuse_constant(name):
    raise Unreadable(f"the JSON holds {name}")


def unique_object(pairs):
    seen = {}
    for k, v in pairs:
        if k in seen:
            raise Unreadable(f"the key {k!r} appears twice")
        seen[k] = v
    return seen


LIST_FIELDS = {"card_pages": PATH_RE, "card_roles": NAME_RE, "members": NAME_RE, "network": PATH_RE,
               "outbound": HOST_RE, "roles": NAME_RE}
ROUTE_FIELDS = ("public", "webhooks")
# hard_unconfirmed is required: the kit always writes it, as [] when nothing
# waits, so a declaration from a kit that could not list these decisions is
# refused rather than read as one with nothing waiting.
FIELDS = set(LIST_FIELDS) | set(ROUTE_FIELDS) | {"data_class", "hard_unconfirmed", "name", "schema", "smtp"}


def parse_declaration(text):
    """The declaration as a dict of checked values; None for an unknown schema. Raises Unreadable."""
    if len(text.encode("utf-8")) > MAX_LABEL:
        raise Unreadable("it is larger than 64 KiB")
    try:
        d = json.loads(text, object_pairs_hook=unique_object, parse_constant=refuse_constant)
    except (ValueError, RecursionError) as e:
        raise Unreadable(f"it is not valid JSON ({str(e)[:80]})")
    if not isinstance(d, dict):
        raise Unreadable("it is not a JSON object")
    if type(d.get("schema")) is not int:
        raise Unreadable("it carries no schema number")
    if d["schema"] != SCHEMA:
        # Whatever the schema, a declaration that lists hard-to-undo
        # decisions nobody has confirmed is never deployed.
        if d.get("hard_unconfirmed", []) != []:
            raise Unreadable(f"it uses schema {d['schema']}, which this check does not read, and lists "
                             "hard-to-undo decisions that nobody has confirmed")
        return None
    if set(d) != FIELDS:
        missing, extra = sorted(FIELDS - set(d)), sorted(set(d) - FIELDS)
        if missing:
            hint = f"; rebuild the app with Circuit (the vps-app-kit) {MIN_CIRCUIT} or later"
        else:
            hint = "; the app was built with a newer Circuit than this server's scaffold reads, so update the scaffold"
        raise Unreadable("its fields differ from schema 1"
                         + (f"; missing the field {', '.join(missing)}" if missing else "")
                         + (f"; unknown {', '.join(e[:40] for e in extra[:5])}" if extra else "") + hint)
    if d["data_class"] not in ("none", "personal", "health"):
        raise Unreadable("data_class is not none, personal or health")
    if not (isinstance(d["name"], str) and NAME_RE.match(d["name"])):
        raise Unreadable("name is not an app name")
    if not (isinstance(d["smtp"], str) and (d["smtp"] == "" or HOST_RE.match(d["smtp"]))):
        raise Unreadable("smtp is not a host name")
    for key, rx in LIST_FIELDS.items():
        v = d[key]
        if not (isinstance(v, list) and len(v) <= MAX_ITEMS and all(isinstance(x, str) and rx.match(x) for x in v)):
            raise Unreadable(f"{key} is not a list of well-formed values")
    for key in ROUTE_FIELDS:
        v = d[key]
        if not (isinstance(v, list) and len(v) <= MAX_ITEMS and all(
                isinstance(r, dict) and set(r) == {"path", "reason"} and isinstance(r["path"], str)
                and PATH_RE.match(r["path"]) and isinstance(r["reason"], str) and TEXT_RE.match(r["reason"])
                for r in v)):
            raise Unreadable(f"{key} is not a list of paths with reasons")
    hard = d["hard_unconfirmed"]
    if not (isinstance(hard, list) and len(hard) <= MAX_ITEMS and all(
            isinstance(x, str) and x.strip() and TEXT_RE.match(x) for x in hard)):
        raise Unreadable("hard_unconfirmed is not a list of decisions")
    return d


# --- the comparison ----------------------------------------------------------

def fictional_honoured(mk, cls, demo, class_ok):
    """The server owner's reason when the app's scaffold-data-fictional marker
    counts: on a demonstration server whose class is public on every line."""
    if mk.get("fictional") and cls == "public" and demo and class_ok:
        return mk["fictional"]
    return None


def fictional_line(why):
    """The A line that records the marker, in A11's form (subject: line)."""
    end = "" if why.endswith((".", "!", "?")) else "."
    return f"Data class: The server owner states that this copy holds only fictional records: {why}{end}"


def compare(d, app, mk, cls, egress_on, demo=False, class_ok=True):
    """(refusals, warnings) for one declaration against one app's allowance."""
    refuse, warn = [], []
    fictional = fictional_honoured(mk, cls, demo, class_ok)
    hard = d.get("hard_unconfirmed") or []
    if hard:
        shown = "; ".join(hard[:3]) + (f"; and {len(hard) - 3} more" if len(hard) > 3 else "")
        refuse.append(f"The new image was built before a person confirmed the app's hard-to-undo decisions: "
                      f"{shown}. The app's author must confirm each decision and remove its "
                      "provisional: HARD: marker, then publish a new image.")
    want = RANK[d["data_class"]]
    if mk["data"] is not None and (cls is None or mk["data"] < RANK[cls]) and want > mk["data"]:
        refuse.append(f"The new image declares {HOLDS[want]}, and the server repo limits apps/{app} to "
                      f"{HOLDS[mk['data']]} (its scaffold-data marker).")
    elif cls is not None and want > RANK[cls] and not (fictional and want == RANK["personal"]):
        why = ""
        if mk.get("fictional"):
            why = (" The scaffold-data-fictional marker in apps/" + app + " does not count here: it counts only "
                   "on a server whose provision_data_class is public and which sets provision_demo_server: true, "
                   "or behind the gateway that provision_demo_gateway names"
                   + (", and never for health information" if want > RANK["personal"] else "") + ".")
        refuse.append(f"The new image declares {HOLDS[want]}, and this server is set up for "
                      f"{HOLDS[RANK[cls]]} at most (provision_data_class in ansible/inventory.yml).{why}")
    elif cls is None and mk["data"] is None and want > 0:
        warn.append("This server's data class is not recorded in ansible/inventory.yml, so the image's data "
                    "class was not compared with it.")
    hosts = set(d["outbound"]) | ({d["smtp"]} if d["smtp"] else set())
    new = sorted(hosts - (mk["egress"] or set()))
    if new:
        where = f"the scaffold-egress marker in apps/{app} does not list" if mk["egress"] is not None \
            else f"apps/{app} has no scaffold-egress marker listing"
        msg = f"The new image sends information to hosts that {where}: {', '.join(new)}."
        (refuse if egress_on else warn).append(msg)
    for kind, granted, declared in (("card roles", mk["card_roles"], d["card_roles"]),
                                    ("card pages", mk["card_pages"], d["card_pages"])):
        extra = sorted(granted - set(declared))
        if extra:
            refuse.append(f"The server repo grants {kind} that the new image does not declare: {', '.join(extra)}.")
    missing_roles = sorted(set(d["roles"]) - mk["roles"])
    if missing_roles:
        warn.append(f"The new image declares roles that the snippet in apps/{app} does not list: {', '.join(missing_roles)}.")
    missing_groups = sorted(set(d["members"]) - mk["members"])
    if missing_groups:
        warn.append(f"The new image reads the members of groups that the snippet in apps/{app} does not list: "
                    f"{', '.join(missing_groups)}.")
    if not mk["public_site"]:
        opened = {r["path"] for r in d["public"] + d["webhooks"]}
        if opened - mk["open"]:
            warn.append(f"The new image opens paths that the snippet in apps/{app} does not mark open: "
                        f"{', '.join(sorted(opened - mk['open']))}.")
        if mk["open"] - opened:
            warn.append(f"The snippet in apps/{app} marks paths open that the new image does not open: "
                        f"{', '.join(sorted(mk['open'] - opened))}.")
    if d["name"] != app:
        warn.append(f"The image declares the name {d['name']}, and this server runs it as {app}.")
    return refuse, warn


# --- backbar.yaml -------------------------------------------------------------

def load_by_path(name, file):
    """A module beside this script, imported by path (the deploy runs python3 -I)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def live_release(args):
    """What the release is compared with: on the server, when it deploys."""
    return args.live or ("/opt/deploy" if args.labels == "local" and args.holds else None)


def demo_split(root, parse):
    """demogateway.py's reading of the server. Without that file the server
    counts as declaring no demonstration of either kind."""
    try:
        return load_by_path("demogateway", "demogateway.py").Split(root, parse)
    except Exception as e:
        from types import SimpleNamespace
        why = f"the demonstration gateway checks could not be loaded ({clean(str(e))[:120]})"

        def named(release):
            path = release / "ansible" / "inventory.yml"
            return path.is_file() and "provision_demo_gateway" in path.read_text(errors="replace")
        refusals = []
        return SimpleNamespace(name=None, problem=why if named(root) else None, apps=set(), faults=[], refusals=refusals,
                               warnings=[], stack=lambda *_, **__: None,
                               moved=lambda live, *_: named(live) and refusals.append(("the live release", why)),
                               marked=lambda app: f"The scaffold-data-fictional marker in apps/{app} does not count: {why}.")


def backbar_copies(root):
    """The folders under apps/ that hold a backbar.yaml."""
    return sorted(p.parent.name for p in (root / "apps").glob("*/backbar.yaml"))


def load_label(lib, text):
    """The run.backbar.declaration label as data. Revision 11 has the label
    written as JSON, so it is read as JSON, never by the YAML reader (R-1):
    nesting is counted before parsing, and a float, NaN or Infinity, a whole
    number of more than 18 digits and a repeated key are refused, as the
    file's own reader refuses them."""
    why = lib.nesting_refusal(text)
    if why:
        raise lib.Refused(why)

    def no_float(v):
        raise lib.Refused(f"it holds the number {v[:20]}; numbers are whole")

    def whole(v):
        if not lib.PLAIN_INT.match(v):
            raise lib.Refused("it holds a whole number of more than 18 digits")
        return int(v)

    def pairs(items):
        keys = [k for k, _ in items]
        if len(set(keys)) != len(keys):
            raise lib.Refused("it repeats a key")
        return dict(items)
    try:
        return json.loads(text, parse_float=no_float, parse_int=whole, parse_constant=no_float,
                          object_pairs_hook=pairs)
    except json.JSONDecodeError as e:
        raise lib.Refused(f"it is not JSON ({e.msg})")


def label_refusal(lib, validator, declaration, text):
    """Why an image's run.backbar.declaration label refuses the copy, or None
    when it equals the copy's backbar.yaml (A1)."""
    try:
        if len(text.encode("utf-8")) > lib.MAX_FILE:
            raise lib.Refused("it is larger than 256 KiB")
        label = load_label(lib, text)
        problems = validator.validate(label, "backbar")
    except lib.Refused as e:
        return f"The image's {BACKBAR_LABEL} label could not be read: {e}."
    except (ValueError, TypeError, RecursionError, OverflowError) as e:
        return f"The image's {BACKBAR_LABEL} label could not be read ({type(e).__name__})."
    if problems:
        return f"The image's {BACKBAR_LABEL} label fails its schema: {problems[0]}."
    if not isinstance(label, dict):
        return f"The image's {BACKBAR_LABEL} label is not a mapping."
    exact = lambda v: json.dumps(v, sort_keys=True, ensure_ascii=True)  # true is not 1, 1 is not 1.0
    if exact(label) != exact(declaration):
        keys = sorted({k for k in set(label) | set(declaration) if exact(label.get(k)) != exact(declaration.get(k))})
        return (f"The image's {BACKBAR_LABEL} label differs from apps/<copy>/backbar.yaml in "
                f"{', '.join(keys[:8])}, compared exactly, so a default written out in one and not the other counts. "
                "The copy's file must be the one the app's CI wrote into the image (A1).")
    return None


def source_repository(ref):
    """https://github.com/<owner>/<repo> for an image ghcr.io/<owner>/<repo>,
    the repository whose build the attestation must name; None for any other
    registry, whose images Circuit's CI does not publish."""
    m = re.match(r"^ghcr\.io/([a-z0-9][a-z0-9-]*)/([a-z0-9][a-z0-9._-]*)(?::[^@/]+)?(?:@sha256:[0-9a-f]{64})?\Z", ref)
    return f"https://github.com/{m.group(1)}/{m.group(2)}" if m else None


def attested(ref, owner, label_text):
    """True when the image carries Circuit's declaration attestation (A7) for
    this exact label: signed by Circuit's app-ci.yml from main or a release
    tag, with Backbar's predicate type, for the image's own source
    repository, and with label_sha256 the SHA-256 of the label's exact bytes.
    False when it carries none, None when it cannot be asked (no gh, no token,
    or no answer that can be read). Only ever a note: being verified loosens
    nothing, and not being verified refuses nothing."""
    if not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"):
        return None
    source = source_repository(ref)
    if source is None:
        return False
    cmd = ["gh", "attestation", "verify", f"oci://{ref}", "--owner", owner,
           "--cert-identity-regex", CIRCUIT_SIGNER_IDENTITY, "--predicate-type", ATTESTATION_PREDICATE,
           "--format", "json"]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return False
    try:
        results = json.loads(r.stdout[:4 << 20], parse_constant=refuse_constant)
    except ValueError:
        return None
    want = hashlib.sha256(label_text.encode("utf-8")).hexdigest()
    for item in results if isinstance(results, list) else []:
        result = (item if isinstance(item, dict) else {}).get("verificationResult") or {}
        statement = result.get("statement") or {}
        predicate = statement.get("predicate") or {}
        cert = (result.get("signature") or {}).get("certificate") or {}
        if (statement.get("predicateType") == ATTESTATION_PREDICATE and predicate.get("label_sha256") == want
                and str(cert.get("sourceRepositoryURI", "")).lower() == source.lower()):
            return True
    return False


def check_backbar(root, copy, mode, fixture, owners, lib, render, validator):
    """(refusals, notes) for one copy declared in backbar.yaml."""
    c = lib.check_copy(root, copy, validator)
    if not c.ok:
        shown = " ".join(lib.clean(e) for e in c.errors[:5])
        more = f" And {len(c.errors) - 5} more." if len(c.errors) > 5 else ""
        return [f"apps/{copy}/backbar.yaml and backbar-decisions.yaml are refused: {shown}{more} "
                f"check-backbar.py {copy} lists every reason."], []
    refuse, notes = [], []
    try:
        files, _ = render.render(lib, root, copy, c.declaration, c.decisions)
    except render.Refused as e:
        return [f"apps/{copy}'s compose file cannot be written from its backbar files: {e}."], []
    for name, text in sorted(files.items()):
        path = root / "apps" / copy / name
        # A file the render does not write (None) must be absent.
        current = None if not path.is_file() or path.is_symlink() else path.read_text(errors="replace")
        if path.is_symlink() or current != text:
            refuse.append(f"apps/{copy}/{name} differs from what backbar.yaml, backbar-decisions.yaml "
                          "and ansible/inventory.yml specify. "
                          f"Run python3 scaffold/scripts/server/render-backbar-compose.py {copy} and commit the result.")
    ref = c.decisions["image"]
    parts = ref.split("/")
    owner = parts[1].lower() if len(parts) > 2 and parts[0] == "ghcr.io" else ""
    first_party = bool(owner) and (not owners or owner in owners)
    if mode == "registry" and fixture is None and not first_party:
        notes.append(f"{copy}: the image is not first-party, so its {BACKBAR_LABEL} label was not read here; "
                     "the deploy reads it.")
        return refuse, notes
    try:
        text = agreed(raw_labels(ref, mode, fixture), BACKBAR_LABEL)
    except BackbarUnreadable as e:
        return refuse + [f"The image's {BACKBAR_LABEL} label could not be read: {e}."], notes
    except Exception as e:  # the image could not be read
        detail = clean(str(e))[:120]
        if mode == "registry":
            return refuse, notes  # the image loop has already warned that the registry could not be read
        return refuse + [f"The image's labels could not be read ({detail})."], notes
    if text is None:
        notes.append(f"{copy}: the image carries no {BACKBAR_LABEL} label, so the server's administrator wrote "
                     "its backbar.yaml.")
    else:
        why = label_refusal(lib, validator, c.declaration, text)
        if why:
            refuse.append(why.replace("<copy>", copy))
        elif mode == "registry" and fixture is None:
            verdict = attested(ref, owner, text)
            if verdict is True:
                notes.append(f"{copy}: verified, by a build attestation from Circuit's CI.")
            elif verdict is False:
                notes.append(f"{copy}: connected, not verified: the image carries no build attestation from "
                             "Circuit's CI.")
                if "circuit" in c.declaration:
                    notes.append(f"{copy}: its circuit section is ignored, because the image is not verified.")
            else:
                notes.append(f"{copy}: whether the image is verified could not be asked (gh attestation verify).")
        elif mode == "local":
            # Verification happens in CI only; the deploy never asks, so a
            # digest it runs is recorded as connected (A7, revision 13).
            notes.append(f"{copy}: connected; whether the image is verified is checked in the server "
                         "repository's CI, not at deploy.")
    return refuse, notes


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--labels", default="registry",
                    help="local (docker image inspect), registry (docker buildx imagetools inspect), or a JSON fixture file")
    ap.add_argument("--holds", help="write each refused image here as app<TAB>services<TAB>reason")
    ap.add_argument("--markers-only", action="store_true", help="check the server's own markers and stop")
    ap.add_argument("--owner", action="append", default=[], help="a first-party GitHub owner (repeatable)")
    ap.add_argument("--live", help="the live release, to compare with (default /opt/deploy with --labels local --holds)")
    ap.add_argument("--compose-config", help="the stack as docker compose config --format json printed it, read "
                    "instead of running compose")
    ap.add_argument("--caddy-config", help="the configuration as check-caddy-adapt.sh --adapted wrote it, read instead "
                    "of running Caddy")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    gha = os.environ.get("GITHUB_ACTIONS") == "true"

    def say(level, app, msg):
        msg = clean(msg)
        if gha and level in ("error", "warning"):
            print(f"::{level} title=App declaration ({app})::{msg}")
        else:
            print(f"check-app-declarations: {'refused' if level == 'error' else level}: {app}: {msg}")

    apps = sorted(p.parent.name for p in (root / "apps").glob("*/docker-compose.yml"))
    markers = {a: app_markers(root, a) for a in apps}
    errors = [e for a in apps for e in markers[a]["errors"]]
    for e in errors:
        print(f"check-app-declarations: {e}", file=sys.stderr)
    # The one gateway that runs the demonstration build beside a standard one.
    split = demo_split(root, parse=not args.markers_only)
    if split.problem and args.markers_only:
        errors.append(split.problem)
        print(f"check-app-declarations: {split.problem}.", file=sys.stderr)
    if args.markers_only:
        for app, why in split.refusals:
            print(f"check-app-declarations: {app}: {why}", file=sys.stderr)
        return 1 if errors or split.refusals else 0

    cfg = settings(root)
    egress_on, signing_on = enforced(cfg, "declarations_enforced"), enforced(cfg, "image_signing_enforced")
    owners = {o.lower() for o in re.split(r"[\s,]+", cfg.get("first_party_owners", "").strip()) + args.owner} - {""}
    cls = server_class(root)
    demo, class_ok = demo_server(root) and not split.problem, demo_class_ok(root)
    if split.name and not class_ok:
        split.refusals.append((split.name, "provision_demo_gateway counts only on a server whose provision_data_class "
                                           "in ansible/inventory.yml is public."))
    fixture = None
    if args.labels not in ("local", "registry"):
        fixture = json.loads(Path(args.labels).read_text())
    try:
        images, owner_of, local, config = compose_services(root, use_compose=args.labels == "local",
                                                           config_file=args.compose_config)
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        print(f"check-app-declarations: cannot list the stack's images: {e}", file=sys.stderr)
        return 2

    # Each copy is checked on its own, even when two copies run one image, so
    # that one copy's markers (such as scaffold-data-fictional) never admit
    # another copy.
    by_copy = {}
    for svc, ref in sorted(images.items()):
        by_copy.setdefault((ref, owner_of.get(svc) or svc), []).append(svc)
    holds, quiet = [], []
    for (ref, app), svcs in sorted(by_copy.items()):
        mk = markers.get(app) or no_markers()
        parts = ref.split("/")
        first_party = len(parts) > 2 and parts[0] == "ghcr.io" and (not owners or parts[1].lower() in owners)
        refuse, warn = [], []
        if not ref or not IMAGE_RE.match(ref) or "${" in ref:
            # Never handed to docker: a reference could otherwise be read as an option.
            msg = f"The image reference of {', '.join(svcs)} is not one this check reads."
            if args.labels == "local":
                say("error", app, msg)
                holds.append((app, svcs, msg))
            else:
                say("warning", app, msg)
            continue
        if args.labels == "registry" and not first_party:
            quiet.extend(svcs)
            continue
        try:
            found = image_labels(ref, args.labels, fixture)
            why = build_refusal(found[BUILD_LABEL], demo, class_ok, split, app, svcs)
            if why and found[BUILD_LABEL] == "demo" and app.startswith("auth-") and app in markers \
                    and not demo and app != split.name:
                # A hold would leave the container of a gateway that an
                # earlier release declared, with this release's routes.
                split.refusals.append((app, f"{why} Or name {app} in provision_demo_gateway."))
            if why:
                refuse.append(why)
            if found[SIDE_LABEL] is not None:
                # Docker would copy it to the container, which would then say it
                # is the demonstration's.
                refuse.append(f"The image carries the label {SIDE_LABEL}, which only this server's own release may give. "
                              "Build the image without it.")
            text = found[LABEL]
            d = parse_declaration(text) if text is not None else None
            if text is None and app in backbar_copies(root) and any(
                    isinstance(l, dict) and l.get(BACKBAR_LABEL) for l in raw_labels(ref, args.labels, fixture)):
                pass  # declared in backbar.yaml, which check_backbar compares below
            elif text is None or d is None:
                why = ("The image carries no declaration" if text is None
                       else "The image's declaration uses a schema this check does not read")
                if not first_party:
                    quiet.extend(svcs)
                elif signing_on:
                    refuse.append(f"{why}, and this server enforces image signing, which requires one.")
                else:
                    warn.append(f"{why}, so it was not compared with what this server allows.")
            elif mk["errors"]:
                refuse.append(f"A scaffold-data, scaffold-data-fictional or scaffold-egress marker in apps/{app} is malformed, so the "
                              "image's declaration could not be compared with it.")
            else:
                fictional_here = demo or app in split.apps
                more, warn = compare(d, app, mk, cls, egress_on, fictional_here, class_ok)
                refuse += more
                why = fictional_honoured(mk, cls, fictional_here, class_ok)
                if why and RANK[d["data_class"]] == RANK["personal"] and not more:
                    print(f"check-app-declarations: note: {app}: [A] {clean(fictional_line(why))} "
                          f"The image declares {HOLDS[RANK['personal']]}.")
        except Unreadable as e:
            refuse.append(f"The image's declaration could not be read: {e}.")
        except BuildUnreadable as e:
            refuse.append(f"The image's {BUILD_LABEL} or {SIDE_LABEL} label could not be read: {e}.")
        except Exception as e:  # any other failure holds this image back, never the rest
            detail = clean(str(e))[:120]
            if args.labels == "registry":
                warn.append(f"The image could not be read from the registry ({detail}).")
            else:
                refuse.append(f"The image's labels could not be read ({detail}).")
        for msg in warn:
            say("warning", app, msg)
        for msg in refuse:
            say("error", app, msg)
        if refuse:
            holds.append((app, svcs, " ".join(refuse)))
    # What the build label and the declaration of one image cannot show: where
    # each marked app stands, and what the two sides share.
    if config is not None:
        split.stack(config, owner_of, values=args.labels != "registry", adapted=args.caddy_config)
    live = live_release(args)
    if live and not split.problem:
        split.moved(Path(live), config or {}, owner_of)
    for why in split.warnings:
        print(f"check-app-declarations: warning: {clean(why)}")
    held = {app for app, _, _ in holds}
    faults = split.faults + [(a, split.marked(a)) for a in apps if markers[a]["fictional"] and not demo
                             and a not in held and split.marked(a)]
    for app, why in faults:
        svcs = sorted(s for s in images if (owner_of.get(s) or s) == app)
        if svcs:
            say("error", app, why)
            holds.append((app, svcs, why))
    # A held app keeps its container, and Caddy loads the new routes all the
    # same. So a site on the wrong side refuses the deploy, and the release
    # that is live stays whole.
    whole = [split.problem + "."] if split.problem else []
    whole += [f"{app}: {why}" for app, why in split.refusals]
    if whole:
        for why in whole:
            print(f"check-app-declarations: refused: {clean(why)}")
        print("check-app-declarations: a hold cannot keep the two gateways apart here, so nothing of this release may deploy.")
        return 2 if args.holds else 1
    copies = backbar_copies(root)
    if copies:
        try:
            lib = load_by_path("backbarlib", "backbarlib.py")
            render = load_by_path("render_backbar_compose", "render-backbar-compose.py")
            validator = lib.Validator()
        except Exception as e:  # without the checks, no copy may deploy
            lib = None
            why = f"The backbar.yaml checks could not be loaded ({clean(str(e))[:120]})."
        for copy in copies:
            if lib is None:
                refuse, notes = [why], []
            else:
                try:
                    refuse, notes = within_copy_limit(check_backbar, root, copy,
                                                      args.labels if fixture is None else "fixture",
                                                      fixture, owners, lib, render, validator)
                except CopyTimeout:
                    refuse, notes = [f"The check of this copy took more than {COPY_SECONDS} seconds, so it is held."], []
                except Exception as e:  # one copy's failure holds that copy, never the whole release
                    refuse, notes = [f"The check could not read this copy ({type(e).__name__}: "
                                     f"{clean(str(e))[:120]}), so it is held."], []
            for msg in notes:
                print(f"check-app-declarations: note: {clean(msg)}")
            # The image loop above may already have refused this copy for the same reason.
            said = " ".join(reason for app, _, reason in holds if app == copy)
            refuse = [msg for msg in refuse if msg not in said]
            if said and not refuse:
                continue
            for msg in refuse:
                say("error", copy, msg)
            if refuse:
                # Only the resolved stack names services. The ownership
                # scan also sees services lists in app declarations.
                svcs = sorted(s for s in images if owner_of.get(s) == copy) or [copy]
                holds.append((copy, svcs, " ".join(refuse)))
    if quiet:
        print(f"check-app-declarations: note: images built outside the kit carry no declaration: {', '.join(sorted(set(quiet)))}.")
    # A local relay must use the web listener declared by this image.
    # Keep both on hold under the copy's name, even when the relay was
    # refused. Both deploy engines use that name for backups and hooks.
    merged = {}
    for app, svcs, why in holds:
        for copy in sorted(local):
            pair = (copy, f"egress-{copy}")
            if app in pair or any(s in svcs for s in pair):
                app = copy
                svcs = [*pair, *(s for s in svcs if s not in pair)]
        s, w = merged.setdefault(app, ([], []))
        s.extend(x for x in svcs if x not in s)
        w.append(why)
    holds = [(app, svcs, " ".join(whys)) for app, (svcs, whys) in merged.items()]
    # Never drop an unrepresentable name from a hold. Both deploy engines
    # would otherwise include the refused image in the remaining services.
    if any(not SERVICE_RE.fullmatch(app) or not svcs or not all(held_service(app, s) for s in svcs)
           for app, svcs, _ in holds):
        print("check-app-declarations: cannot represent a service in the hold list", file=sys.stderr)
        return 2
    if args.holds:
        with open(args.holds, "w") as f:
            for app, svcs, why in holds:
                f.write(f"{app}\t{' '.join(svcs)}\t{clean(why)}\n")
    if not holds:
        print("check-app-declarations: OK, no image asks for more than this server allows.")
    return 1 if holds else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:  # exit 1 means "images held"; a crash must not look like that
        print(f"check-app-declarations: the check could not run: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(2)
