#!/usr/bin/env python3
"""complexity-ledger.py -- count what the platform asks a server, and a
maintainer, to carry.

The ledger measures complexity without setting limits. It counts what a
static read of the repository can count reliably, and names each measure it
does not count, with the reason. A pull request's CI run compares the
ledger at the pull request with the ledger at main, and comments the
measures that changed (.github/workflows/complexity-ledger.yml). The ledger
never fails a check.

    complexity-ledger.py [--root DIR] [--json PATH]
        Measure the repository at DIR (default: the repository holding this
        script), write the ledger as JSON to PATH (default complexity.json),
        and print the counts as a Markdown table.

    complexity-ledger.py diff BASE.json HEAD.json
        Print a Markdown comment listing the measures whose counts differ,
        or nothing when none differs.

What each count reads:

- Persistent runtime services, per server shape: the services each shape in
  docker/tests/fixtures/server-shapes/ starts and keeps running, through the
  root docker-compose.yml's include: list (scaffold/ is this repository),
  nested includes, anchors and merge keys. A service with restart "always",
  "unless-stopped" or "on-failure" is persistent; one with no restart policy
  or restart "no" runs once; one under profiles: is not started by default.
  Services a renderer generates (.generated/) are not in the shapes.
- Host daemons and timers: the systemd units under ansible/, as unit files
  or written inline by a task (a dest ending .service with content:), whose
  Type is not oneshot; and the timers in ansible/host-expectations.tsv.
- Dependencies: require lines in every go.mod (direct, and those marked
  "// indirect"); distinct module paths in each go.sum, which is the module
  graph Go verifies; lines in every requirements*.txt; the Ansible
  collections in ansible/requirements.yml; and distinct image@sha256 pins,
  with image: lines that carry no digest, outside tests and fixtures. An
  image: line set from a variable is listed as not counted, with the number.
- Privileged executables: setuid modes and u+s/g+s under ansible/, sudoers
  rule lines (a user, ALL=, and a run-as), the distinct commands those rules
  grant, the rules that grant ALL, and the systemd units (files and inline)
  that run as root.
- Configuration options: top-level keys of each role's defaults/main.yml and
  of ansible/group_vars/; per shape, the keys of each included app's
  .env.example and of .scaffold-server.yml.
- Cross-repository contracts: the scaffold-*: markers and Remote-* identity
  headers named in the renderer, the server tooling and the deploy engine
  (tests excluded), and the files server-files/MANIFEST ships to server
  repositories.
- Required external services: the bold items in docs/01-prerequisites.md,
  "What a person sets up outside the laptop".
- Recovery steps: the numbered steps of docs/09-recovery.md, "The rebuild
  drill".
- Operator interventions: the upgrade notes in upgrading.d/ that say
  "Auto-apply: no".

Reads regular files only, skipping links, and never runs anything from the tree it measures, so CI can
measure a pull request's tree with main's copy of this script. Needs PyYAML.
"""
import argparse
import json
import os
import re
import sys

import yaml

MARKER = "<!-- complexity-ledger -->"
SHAPES = os.path.join("docker", "tests", "fixtures", "server-shapes")
SKIP_DIRS = {".git", "node_modules", ".generated"}
TEST_PARTS = {"tests", "test", "fixture", "fixtures", "testdata", "molecule"}
PERSISTENT = re.compile(r"^(always|unless-stopped|on-failure(:\d+)?)$")
PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._/:-]*)@sha256:([0-9a-f]{64})")
IMAGE_LINE = re.compile(r"^\s*image:\s*['\"]?([^\s'\"#]+)")
SETUID = re.compile(r"mode:\s*['\"]?0?[4-7][0-7]{3}['\"]?\s*$|(?:mode:|chmod)\s+['\"]?[ugoa]*\+[rwx]*s")
SUDO_RULE = re.compile(r"^\s*(?:content:\s*['\"]?)?(\{\{\s*\w+\s*(?:\|\s*\w+\s*)?\}\}|[a-z_%][a-z0-9_-]*)\s+ALL\s*=\s*\(")
SUDO_CMD = re.compile(r"NOPASSWD:\s*(\S+)")
MARKER_RE = re.compile(r"\b(scaffold-[a-z][a-z-]*[a-z]):")
HEADER_RE = re.compile(r"\bRemote-[A-Z][A-Za-z]+")
ENV_KEY = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")

NOT_COUNTED = [
    ("Packaged host daemons",
     "The roles start Ubuntu's own daemons (dockerd, auditd, fail2ban and others) through loops and "
     "conditions that a static read cannot resolve; a running server's process list is the reliable source."),
    ("Python transitive dependencies",
     "The requirements files list direct pins only, and no lock file records the packages they pull in."),
    ("Identity claims",
     "The claims in the gateway's tokens are defined in Interlock, not in this repository."),
    ("Backwards-compatibility modes",
     "Nothing marks an option or a code path as a compatibility mode, so a count would be a guess; "
     "a marker convention would make the modes countable."),
]


def read(path):
    # A link, a device or a directory reads as empty: a pull request's tree
    # may hold a link to /dev/zero, which would otherwise never end.
    if os.path.islink(path) or not os.path.isfile(path):
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def walk(root):
    """Every file under root, as a path relative to root, in a stable order."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if os.path.islink(os.path.join(dirpath, name)):
                continue
            out.append(os.path.relpath(os.path.join(dirpath, name), root))
    return out


def is_test(rel):
    parts = rel.split(os.sep)
    return bool(TEST_PARTS.intersection(parts[:-1])) or parts[-1].endswith("_test.go") \
        or parts[-1].startswith("test_") or parts[-1].startswith("test-")


def load_yaml(path):
    try:
        data = yaml.safe_load(read(path))
    except yaml.YAMLError:
        return None
    return data


def top_keys(path):
    data = load_yaml(path)
    return sorted(str(k) for k in data) if isinstance(data, dict) else []


# --- Server shapes ---------------------------------------------------------

def merge_services(into, more):
    """A later file that names an existing service adds to it, as compose
    merges it, rather than replacing it."""
    for name, svc in more.items():
        merged = dict(into.get(name, {}))
        merged.update(svc if isinstance(svc, dict) else {})
        into[name] = merged


def compose_services(repo, shape_dir, rel, seen, missing):
    """{service: config} from one compose file and its nested includes."""
    if rel.startswith("scaffold/"):
        path = os.path.join(repo, rel[len("scaffold/"):])
    else:
        path = os.path.join(shape_dir, rel)
    path = os.path.normpath(path)
    if path in seen:
        return {}
    seen.add(path)
    if not os.path.isfile(path):
        missing.append(rel)
        return {}
    data = load_yaml(path)
    if not isinstance(data, dict):
        return {}
    services = {}
    for inc in data.get("include") or []:
        inc_rel = inc.get("path") if isinstance(inc, dict) else inc
        if not isinstance(inc_rel, str) or inc_rel.startswith(".generated/"):
            continue
        nested = os.path.normpath(os.path.join(os.path.dirname(rel), inc_rel))
        merge_services(services, compose_services(repo, shape_dir, nested, seen, missing))
    merge_services(services, {str(n): s for n, s in (data.get("services") or {}).items()})
    return services


def measure_shape(repo, shape_dir):
    root_file = os.path.join(shape_dir, "docker-compose.yml")
    data = load_yaml(root_file) if os.path.isfile(root_file) else None
    includes = (data or {}).get("include") or [] if isinstance(data, dict) else []
    seen, missing, services, apps = set(), [], {}, []
    for inc in includes:
        rel = inc.get("path") if isinstance(inc, dict) else inc
        if not isinstance(rel, str) or rel.startswith(".generated/"):
            continue
        m = re.match(r"^apps/([^/]+)/", rel)
        if m and m.group(1) not in apps:
            apps.append(m.group(1))
        merge_services(services, compose_services(repo, shape_dir, rel, seen, missing))
    persistent, one_shot, profile_only = [], [], []
    for name, svc in services.items():
        if svc.get("profiles"):
            profile_only.append(name)
        elif PERSISTENT.match(str(svc.get("restart", "no"))):
            persistent.append(name)
        else:
            one_shot.append(name)
    settings = set()
    for app in apps:
        for line in read(os.path.join(shape_dir, "apps", app, ".env.example")).splitlines():
            m = ENV_KEY.match(line)
            if m:
                settings.add(f"{app}:{m.group(1)}")
    return {
        "persistent": sorted(persistent),
        "one_shot": sorted(one_shot),
        "profile_only": sorted(profile_only),
        "missing_includes": missing,
        "app_settings": len(settings),
        "server_settings": len(top_keys(os.path.join(shape_dir, ".scaffold-server.yml"))),
    }


# --- The rest of the repository -------------------------------------------

def go_modules(root, files):
    mods = []
    for rel in files:
        if os.path.basename(rel) != "go.mod":
            continue
        direct = indirect = 0
        in_block = False
        for line in read(os.path.join(root, rel)).splitlines():
            s = line.strip()
            if s.startswith("require ("):
                in_block = True
                continue
            if in_block and s == ")":
                in_block = False
                continue
            body = s[len("require "):] if s.startswith("require ") and not in_block else (s if in_block else "")
            if not body or body.startswith("//"):
                continue
            if "// indirect" in body:
                indirect += 1
            else:
                direct += 1
        sum_mods = set()
        for line in read(os.path.join(root, os.path.dirname(rel), "go.sum")).splitlines():
            parts = line.split()
            if len(parts) >= 2:
                sum_mods.add(parts[0])
        mods.append({"path": os.path.dirname(rel) or ".", "direct": direct, "indirect": indirect,
                     "go_sum_modules": len(sum_mods)})
    return mods


def section(text, heading):
    """The lines of a Markdown section, up to the next heading of its level or higher."""
    level = len(heading) - len(heading.lstrip("#"))
    out, inside = [], False
    for line in text.splitlines():
        if line.strip() == heading:
            inside = True
            continue
        if inside:
            m = re.match(r"^(#+)\s", line)
            if m and len(m.group(1)) <= level:
                break
            out.append(line)
    return out


def unit_entry(name, text):
    unit_type = re.search(r"^\s*Type=(\S+)", text, re.M)
    user = re.search(r"^\s*User=(\S+)", text, re.M)
    return {"unit": name, "type": unit_type.group(1) if unit_type else "simple",
            "user": user.group(1) if user else "root"}


def inline_units(node, out):
    """Units a task writes from content: (a copy whose dest is a .service file)."""
    if isinstance(node, dict):
        dest, content = node.get("dest"), node.get("content")
        if isinstance(dest, str) and isinstance(content, str) and re.search(r"/[^/]+\.service$", dest):
            out.append(unit_entry(os.path.basename(dest), content))
        for value in node.values():
            inline_units(value, out)
    elif isinstance(node, list):
        for value in node:
            inline_units(value, out)


def units(root, files):
    found = {}
    for rel in files:
        r = rel.replace(os.sep, "/")
        if not r.startswith("ansible/") or is_test(rel):
            continue
        if re.search(r"\.service(\.j2)?$", r):
            entry = unit_entry(re.sub(r"\.j2$", "", os.path.basename(r)), read(os.path.join(root, rel)))
            found.setdefault(entry["unit"], entry)
        elif r.endswith((".yml", ".yaml")):
            inline = []
            inline_units(load_yaml(os.path.join(root, rel)), inline)
            for entry in inline:
                found.setdefault(entry["unit"], entry)
    return [found[name] for name in sorted(found)]


def measure(root):
    root = os.path.abspath(root)
    files = walk(root)
    code = [f for f in files if not is_test(f)]

    shapes = {}
    shapes_dir = os.path.join(root, SHAPES)
    if os.path.isdir(shapes_dir):
        for name in sorted(os.listdir(shapes_dir)):
            if os.path.isdir(os.path.join(shapes_dir, name)):
                shapes[name] = measure_shape(root, os.path.join(shapes_dir, name))

    unit_list = units(root, files)
    daemons = [u for u in unit_list if u["type"] != "oneshot"]
    root_units = [u for u in unit_list if u["user"] in ("root", "0")]
    timers = 0
    for line in read(os.path.join(root, "ansible", "host-expectations.tsv")).splitlines():
        s = line.strip()
        if s and not s.startswith("#") and not s.startswith("exempt"):
            timers += 1

    mods = go_modules(root, files)
    py = 0
    for rel in files:
        if re.match(r"^requirements[^/]*\.txt$", os.path.basename(rel)) and not is_test(rel):
            py += sum(1 for line in read(os.path.join(root, rel)).splitlines()
                      if line.strip() and not line.strip().startswith("#"))
    collections = (load_yaml(os.path.join(root, "ansible", "requirements.yml")) or {})
    collections = collections.get("collections") or [] if isinstance(collections, dict) else []

    pins, unpinned, from_vars = set(), set(), 0
    for rel in code:
        if rel.endswith(".md"):
            continue
        text = read(os.path.join(root, rel))
        for m in PIN.finditer(text):
            pins.add(f"{m.group(1)}@sha256:{m.group(2)}")
        if rel.endswith((".yml", ".yaml", ".j2")):
            for line in text.splitlines():
                m = IMAGE_LINE.match(line)
                if not m or "@sha256:" in line:
                    continue
                if "${" in line or "{{" in line:
                    from_vars += 1
                else:
                    unpinned.add(m.group(1))

    setuid = sudo_rules = unrestricted = 0
    sudo_cmds = set()
    for rel in files:
        if not rel.startswith("ansible" + os.sep) or is_test(rel):
            continue
        for line in read(os.path.join(root, rel)).splitlines():
            if SETUID.search(line):
                setuid += 1
            if SUDO_RULE.match(line):
                sudo_rules += 1
                for cmd in SUDO_CMD.findall(line):
                    cmd = re.sub(r'(\\n)?["\']*$', "", cmd)
                    if cmd == "ALL":
                        unrestricted += 1
                    else:
                        sudo_cmds.add(cmd)

    inventory = sum(len(top_keys(os.path.join(root, rel))) for rel in files
                    if re.match(r"^ansible/roles/[^/]+/defaults/main\.ya?ml$", rel.replace(os.sep, "/")))
    group_vars = sum(len(top_keys(os.path.join(root, rel))) for rel in files
                     if re.match(r"^ansible/group_vars/[^/]+\.ya?ml$", rel.replace(os.sep, "/")))

    markers, headers = set(), set()
    for rel in code:
        r = rel.replace(os.sep, "/")
        if not (r.startswith(("docker/", "scripts/server/", "deployd/"))) or r.endswith(".md"):
            continue
        text = read(os.path.join(root, rel))
        markers.update(MARKER_RE.findall(text))
        headers.update(HEADER_RE.findall(text))
    server_files = 0
    for line in read(os.path.join(root, "server-files", "MANIFEST")).splitlines():
        parts = line.split()
        if parts and not parts[0].startswith("#") and parts[0] != "retired":
            server_files += 1

    external = sum(1 for line in section(read(os.path.join(root, "docs", "01-prerequisites.md")),
                                         "## What a person sets up outside the laptop")
                   if line.startswith("- **"))
    steps = sum(1 for line in section(read(os.path.join(root, "docs", "09-recovery.md")), "## The rebuild drill")
                if re.match(r"^\d+\.\s", line))

    notes = no = 0
    notes_dir = os.path.join(root, "upgrading.d")
    if os.path.isdir(notes_dir):
        for name in sorted(os.listdir(notes_dir)):
            if not name.endswith(".md"):
                continue
            text = read(os.path.join(notes_dir, name))
            if re.search(r"^Auto-apply:", text, re.M):
                notes += 1
                if re.search(r"^Auto-apply:\s*no\b", text, re.M):
                    no += 1

    counts = []
    for name, shape in shapes.items():
        counts.append([f"services.persistent.{name}", f"Persistent services, shape {name}", len(shape["persistent"])])
    counts += [
        ["services.host_daemons", "Host daemons shipped as units", len(daemons)],
        ["services.host_timers", "Host timers", timers],
        ["deps.go.direct", "Go direct requirements (all modules)", sum(m["direct"] for m in mods)],
        ["deps.go.modules", "Go modules in go.sum (all modules)", sum(m["go_sum_modules"] for m in mods)],
        ["deps.python.direct", "Python direct requirements", py],
        ["deps.ansible.collections", "Ansible collections", len(collections)],
        ["deps.images.pinned", "Pinned images (distinct)", len(pins)],
        ["deps.images.unpinned", "Images without a digest", len(unpinned)],
        ["privileged.setuid", "Setuid grants", setuid],
        ["privileged.sudoers_rules", "Sudoers rules", sudo_rules],
        ["privileged.sudo_commands", "Commands granted through sudo", len(sudo_cmds)],
        ["privileged.sudo_unrestricted", "Unrestricted sudo grants (NOPASSWD:ALL)", unrestricted],
        ["privileged.root_units", "Systemd units run as root", len(root_units)],
        ["config.inventory_variables", "Inventory variables (role defaults)", inventory],
        ["config.group_vars", "Settings in group_vars", group_vars],
    ]
    for name, shape in shapes.items():
        counts.append([f"config.app_settings.{name}", f"App settings, shape {name}", shape["app_settings"]])
        counts.append([f"config.server_settings.{name}", f"Server settings, shape {name}", shape["server_settings"]])
    counts += [
        ["contracts.caddy_markers", "Caddy marker formats", len(markers)],
        ["contracts.identity_headers", "Identity headers", len(headers)],
        ["contracts.server_files", "Files shipped to server repos", server_files],
        ["external.services", "Required external services", external],
        ["recovery.rebuild_steps", "Rebuild steps", steps],
        ["upgrades.auto_apply_no", "Upgrade notes needing a person", no],
        ["upgrades.notes", "Upgrade notes", notes],
    ]
    not_counted = [list(item) for item in NOT_COUNTED]
    not_counted.append(["Images set from a variable",
                        (f"1 image line takes" if from_vars == 1 else f"{from_vars} image lines take") + " the image from a variable, "
                        "whose value a static read cannot see, so those images are neither pinned nor unpinned in the counts."])
    return {
        "schema": 1,
        "counts": counts,
        "not_counted": not_counted,
        "details": {
            "shapes": shapes,
            "go_modules": mods,
            "host_daemons": [u["unit"] for u in daemons],
            "root_units": [u["unit"] for u in root_units],
            "images_from_variables": from_vars,
            "sudo_commands": sorted(sudo_cmds),
            "caddy_markers": sorted(markers),
            "identity_headers": sorted(headers),
            "unpinned_images": sorted(unpinned),
        },
    }


def table(result):
    lines = ["| Measure | Count |", "|---|---|"]
    lines += [f"| {label} | {value} |" for _key, label, value in result["counts"]]
    lines += ["", "Not counted:", ""]
    lines += [f"- {label}: {reason}" for label, reason in result["not_counted"]]
    return "\n".join(lines) + "\n"


def diff(base, head):
    old = {k: (label, v) for k, label, v in base.get("counts", [])}
    new = {k: (label, v) for k, label, v in head.get("counts", [])}
    rows = []
    for key in list(new) + [k for k in old if k not in new]:
        if key in old and key in new:
            if old[key][1] == new[key][1]:
                continue
            change = new[key][1] - old[key][1]
            rows.append(f"| {new[key][0]} | {old[key][1]} | {new[key][1]} | {change:+d} |")
        elif key in new:
            rows.append(f"| {new[key][0]} | – | {new[key][1]} | new |")
        else:
            rows.append(f"| {old[key][0]} | {old[key][1]} | – | removed |")
    if not rows:
        return ""
    return "\n".join([
        MARKER,
        "### Complexity ledger",
        "",
        "This pull request changes the counts below against main. The ledger informs the review and never blocks a merge "
        "(`scripts/complexity-ledger.py`).",
        "",
        "| Measure | main | This pull request | Change |",
        "|---|---|---|---|",
        *rows,
    ]) + "\n"


def main(argv):
    if len(argv) > 1 and argv[1] == "diff":
        if len(argv) != 4:
            print("usage: complexity-ledger.py diff BASE.json HEAD.json", file=sys.stderr)
            return 2
        with open(argv[2], encoding="utf-8") as b, open(argv[3], encoding="utf-8") as h:
            sys.stdout.write(diff(json.load(b), json.load(h)))
        return 0
    parser = argparse.ArgumentParser(description="Count the platform's complexity.")
    parser.add_argument("--root", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    parser.add_argument("--json", default="complexity.json")
    args = parser.parse_args(argv[1:])
    result = measure(args.root)
    with open(args.json, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, sort_keys=False)
        f.write("\n")
    sys.stdout.write(table(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
