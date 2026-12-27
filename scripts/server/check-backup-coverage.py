#!/usr/bin/env python3
"""check-backup-coverage.py -- warn when an app's named volume has no backup.

A named volume is where an app keeps what it cannot rebuild: a SQLite file,
uploads, a gateway's role assignments and second factors. The 2026-12-06
rebuild drill found such a volume that no restic service covered, so a
rebuild would have lost it without a word. This check lists every named
volume an app declares and warns about each one that no backup service
covers and that backup/exempt-volumes.txt does not exempt with a reason.

It warns, and its exit status is 0, about anything whose remedy is a
choice, because whether a volume is worth keeping is the server owner's
call. The one error, exit 1, is a copy declared in backbar.yaml whose
backup.plan has no backup service file on a server that keeps backups
(backup/config.env), since that copy's declared backup has nowhere to go (docs/14 "Backup
coverage"). check-server-files.sh runs it, so every server's CI shows the
warnings, as annotations on the pull request.

    python3 scaffold/scripts/server/check-backup-coverage.py            warnings only
    python3 scaffold/scripts/server/check-backup-coverage.py --report   every volume and its status

How a volume counts as covered:

  - a service's BACKUP_PATHS names the volume's directory
    (/var/lib/docker/volumes/<project>_<volume>/_data, or a path inside it);
  - a database service's CONTAINER_NAME is the compose service that mounts
    the volume, whose pg_dump is the backup;
  - when a service file cannot be read here (a SOPS file without the key, as
    in CI), by name: a service named after the app covers that app's volumes;
  - a copy declared in backbar.yaml carries apps/<copy>/backup.plan, which
    render-backbar-compose.py writes from its storage. Its folders and
    dumps count only with a service file for that copy. Each volume in
    CACHE_VOLUMES (kind cache) or UNBACKED_VOLUMES (backup: none, by the
    owner's grant) counts as exempt. The platform leaves those volumes
    out of the backup.

A service that backs up only a folder in which the app puts copies of its
database (such as .../_data/snapshot) gets a warning too, because a restore
then brings back the last of those copies, and not the database as it was at
the backup. SQLITE_LIVE in the service file says that this is on purpose.

The service files are secrets/backup/services/*.env.sops, or on a server
not yet on SOPS, backup/services/*.env. A SOPS file is decrypted in memory
with the operator's key when sops can do so; only BACKUP_PATHS,
SQLITE_LIVE, CONTAINER_NAME and DB_NAME are read, and nothing is printed or written.
Set BACKUP_COVERAGE_NO_DECRYPT=1 to skip decryption and match by name.

A volume behind the server's demonstration gateway (docs/07, "The reset") is
never backed up: it needs no exemption, and a service that names it is an
error, exit 1.

The exemptions file holds one volume per line, the compose name first and
the reason after it:

    myapp_cache     a cache that myapp fills again on start
    demo_data       demonstration data the owner accepts losing

The parser reads the compose subset the server repos use (block style, short
or long volume syntax). It needs no PyYAML, because the shared CI runs it
with the runner's plain Python.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # a cache file would fail the release's verification

EXEMPT_FILE = "backup/exempt-volumes.txt"
WANTED_KEYS = ("BACKUP_PATHS", "CONTAINER_NAME", "DB_NAME", "BACKUP_DUMPS", "SQLITE_LIVE")
# A folder's name that is for copies, as sqlite-live.py knows them.
COPIES = re.compile(r"(?i)(^|[^a-z0-9])(snapshots?|backups?|dumps?|cop(y|ies)|exports?|bak)([^a-z0-9]|$)")


def strip_comment(line):
    """Drop a YAML comment: '#' at the start or after whitespace, outside quotes."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def parse_compose(text):
    """Return ({volume: explicit name or None}, {service: {"container": str, "volumes": set}})."""
    volumes, services = {}, {}
    top = None
    vol_indent = svc_indent = None
    current_vol = current_svc = None
    svc_key_indent = None
    in_svc_volumes = False
    list_indent = None
    pending_long = None  # long-syntax mount being read: {"type":..., "source":...}

    def close_long():
        nonlocal pending_long
        if pending_long and current_svc and pending_long.get("type", "volume") == "volume" and pending_long.get("source"):
            services[current_svc]["volumes"].add(pending_long["source"])
        pending_long = None

    for raw in text.splitlines():
        line = strip_comment(raw).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        body = line.strip()
        if indent == 0:
            close_long()
            top = body.split(":", 1)[0]
            vol_indent = svc_indent = None
            current_vol = current_svc = None
            in_svc_volumes = False
            continue
        if top == "volumes":
            if vol_indent is None:
                vol_indent = indent
            if indent == vol_indent:
                m = re.fullmatch(r"([A-Za-z0-9_.-]+)\s*:\s*(.*)", body)
                if m:
                    current_vol = unquote(m.group(1))
                    volumes[current_vol] = None
            elif current_vol and indent > vol_indent:
                m = re.fullmatch(r"name\s*:\s*(.+)", body)
                if m:
                    volumes[current_vol] = unquote(m.group(1))
        elif top == "services":
            if svc_indent is None:
                svc_indent = indent
            if indent == svc_indent:
                close_long()
                key, colon, _ = body.partition(":")
                name = unquote(key)
                current_svc = name if colon and re.fullmatch(r"[A-Za-z0-9_.-]+", name) else None
                if current_svc:
                    services.setdefault(current_svc, {"container": None, "volumes": set()})
                svc_key_indent = None
                in_svc_volumes = False
                continue
            if not current_svc:
                continue
            if svc_key_indent is None:
                svc_key_indent = indent
            if indent == svc_key_indent:
                close_long()
                in_svc_volumes = body.startswith("volumes:")
                list_indent = None
                m = re.fullmatch(r"container_name\s*:\s*(.+)", body)
                if m:
                    services[current_svc]["container"] = unquote(m.group(1))
                continue
            if in_svc_volumes and indent > svc_key_indent:
                if body.startswith("- "):
                    if list_indent is None:
                        list_indent = indent
                    if indent != list_indent:
                        continue
                    close_long()
                    item = unquote(body[2:])
                    m = re.fullmatch(r"(type|source)\s*:\s*(.+)", item)
                    if m:
                        pending_long = {m.group(1): unquote(m.group(2))}
                    elif ":" in item:
                        source = item.split(":", 1)[0]
                        if source and not source.startswith((".", "/", "~", "$")):
                            services[current_svc]["volumes"].add(source)
                elif pending_long is not None:
                    m = re.fullmatch(r"(type|source)\s*:\s*(.+)", body)
                    if m:
                        pending_long[m.group(1)] = unquote(m.group(2))
    close_long()
    return volumes, services


def compose_files(root):
    """The app compose files the stack includes, or every apps/<app>/*.yml when there is no include list."""
    files = []
    top = root / "docker-compose.yml"
    if top.is_file():
        for raw in top.read_text().splitlines():
            m = re.match(r"\s*-\s*(?:path:\s*)?['\"]?(apps/[^'\"\s]+\.ya?ml)", strip_comment(raw))
            if m and (root / m.group(1)).is_file():
                files.append(m.group(1))
    if not files:
        for p in sorted((root / "apps").glob("*/*.y*ml")):
            if "example" not in p.name and "override" not in p.name:
                files.append(str(p.relative_to(root)))
    return files


def read_env_text(text):
    values = {}
    for line in text.splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)=(.*)", line)
        if m and m.group(1) in WANTED_KEYS:
            values[m.group(1)] = unquote(m.group(2))
    return values


def read_service(path):
    """Return the wanted keys, or None when the file is encrypted and cannot be decrypted here."""
    if path.suffix != ".sops":
        return read_env_text(path.read_text())
    if os.environ.get("BACKUP_COVERAGE_NO_DECRYPT") == "1" or not shutil.which("sops"):
        return None
    try:
        out = subprocess.run(
            ["sops", "-d", "--input-type", "dotenv", "--output-type", "dotenv", str(path)],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return read_env_text(out.stdout)


def service_files(root):
    sops_dir = root / "secrets/backup/services"
    sops = sorted(sops_dir.glob("*.env.sops")) if sops_dir.is_dir() else []
    if sops:
        return {p.name[: -len(".env.sops")]: p for p in sops}
    plain_dir = root / "backup/services"
    plain = sorted(plain_dir.glob("*.env")) if plain_dir.is_dir() else []
    return {p.name[: -len(".env")]: p for p in plain}


def demonstration(root):
    """The volumes behind the server's demonstration gateway (demogateway.py),
    whose release the declaration check has judged."""
    path = Path(__file__).resolve().parent / "demogateway.py"
    if not path.is_file():
        return set()
    spec = importlib.util.spec_from_file_location("demogateway", path)
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    return rules.Split(root, parse=False).volumes()


def read_exemptions(root, warn):
    exempt = {}
    path = root / EXEMPT_FILE
    if not path.is_file():
        return exempt
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            warn(EXEMPT_FILE, f"{EXEMPT_FILE} line {n} exempts {parts[0]} without a reason. Write the reason after the volume name.")
            continue
        exempt[parts[0]] = parts[1].strip()
    return exempt


def container_matches(container, service, container_name):
    if not container:
        return False
    if container in (service, container_name):
        return True
    # A running container's name: <project>-<service>-<n>, or the stem without the number.
    return re.fullmatch(r"[^-]+-" + re.escape(service) + r"(-\d+)?", container) is not None


def main(argv):
    report = "--report" in argv
    args = [a for a in argv if a != "--report"]
    root = Path(args[0] if args else os.environ.get("SERVER_ROOT", ".")).resolve()
    annotate = os.environ.get("GITHUB_ACTIONS") == "true"
    warnings = []

    errors = []

    def error(file, message):
        # This server keeps backups, so a copy whose plan has nowhere to go
        # would lose its data without a word: an error, not a warning.
        errors.append(message)
        print(f"check-server-files: error: {message}")
        if annotate:
            print(f"::error file={file},title=Backup coverage::{message}")

    def warn(file, message):
        warnings.append(message)
        print(f"check-server-files: warning: {message}")
        if annotate:
            print(f"::warning file={file},title=Backup coverage::{message}")

    # volume -> (app, compose file, explicit name)
    declared = {}
    mounts = {}  # (app, service) -> (container_name, volumes)
    for rel in compose_files(root):
        app = rel.split("/")[1]
        vols, svcs = parse_compose((root / rel).read_text())
        for vol, name in vols.items():
            declared.setdefault(vol, (app, rel, name))
        for svc, info in svcs.items():
            mounts[(app, svc)] = (info["container"], info["volumes"])

    covered = {}  # volume -> how
    planned = {}  # volumes whose plan already reported a missing service
    unreadable = []
    services = service_files(root)
    caches = {}
    sources = [(name, read_service(path), covered) for name, path in services.items()]
    for plan in sorted((root / "apps").glob("*/backup.plan")):
        copy = plan.parent.name
        text = plan.read_text(errors="replace")
        values = read_env_text(text)
        if not (plan.parent / "backbar.yaml").is_file():
            continue  # vps-secrets-render reads a plan only beside a backbar.yaml
        for key, why, what in (("CACHE_VOLUMES", "a cache, declared in backbar.yaml", "the cache"),
                               ("UNBACKED_VOLUMES", "not backed up by the platform, as backbar.yaml declares", "the unbacked volume")):
            m = re.search(rf"(?m)^{key}=(.*)$", text)
            for vol in filter(None, m.group(1).split(":") if m else []):
                if vol.startswith(copy + "_"):  # a plan exempts its own copy's volumes, never another app's
                    caches[vol] = why
                else:
                    warn(str(plan.relative_to(root)), f"apps/{copy}/backup.plan lists {what} {vol}, which is not "
                                                      f"{copy}'s; it does not exempt that volume.")
        if "SERVICE_NAME" not in text:
            continue
        own_folder = re.compile(rf"/var/lib/docker/volumes/deploy_{re.escape(copy)}_[a-z0-9_-]+/_data")
        own_container = re.compile(rf"deploy-{re.escape(copy)}--[a-z][a-z0-9-]*-1")
        # A dump counts for its container's volumes. Only the copy's own count.
        values["BACKUP_PATHS"] = ":".join(
            e for e in values.get("BACKUP_PATHS", "").split(":") if own_folder.fullmatch(e))
        values["DUMP_CONTAINERS"] = [e.split(":")[1] for e in values.get("BACKUP_DUMPS", "").split(",")
                                     if e.count(":") == 3 and own_container.fullmatch(e.split(":")[1])]
        if copy not in services:
            rel = str(plan.relative_to(root))
            message = (f"apps/{copy}/backup.plan says what to back up, and no backup service file "
                       f"(secrets/backup/services/{copy}.env.sops) says where. Add one with RESTIC_REPOSITORY and "
                       "RESTIC_PASSWORD (docs/13).")
            if (root / "secrets/backup/config.env.sops").is_file() or (root / "backup/config.env").is_file():
                error(rel, message)
            else:
                warn(rel, message)
        sources.append((f"{copy} (backup.plan)", values, covered if copy in services else planned))
    for name, values, matches in sources:
        if values is None:
            unreadable.append(name)
            for vol, (app, _rel, _n) in declared.items():
                if app == name:
                    covered.setdefault(vol, f"service {name} (by app name; the file could not be decrypted here)")
            continue
        entries = [e.rstrip("/") for e in values.get("BACKUP_PATHS", "").split(":") if e]
        for entry in entries:
            m = re.match(r"(/var/lib/docker/volumes/[^/]+/_data)/(.+)$", entry)
            above = entry.rpartition("/")[0]
            if m and COPIES.search(m.group(2)) and not values.get("SQLITE_LIVE") \
                    and not any(e != entry and (e + "/").startswith(m.group(1) + "/") and not COPIES.search(e[len(m.group(1)):]) for e in entries):
                file = services.get(name)
                warn(str(file.relative_to(root)) if file else EXEMPT_FILE,
                     f"The backup service {name} backs up {entry} and nothing else of that volume. If the app puts copies of its "
                     f"SQLite database there, set BACKUP_PATHS to {above} instead: the backup makes its own consistent copy of each "
                     "SQLite database. A restore of the app's copy brings back only what the app had saved when it made that copy. "
                     "If the database is left out on purpose, set SQLITE_LIVE to the file that the app opens (docs/09-recovery.md).")
        for entry in entries:
            m = re.match(r"/var/lib/docker/volumes/([^/]+)/_data(/|$)", entry)
            if not m:
                continue
            dir_name = m.group(1)
            for vol, (_app, _rel, explicit) in declared.items():
                prefix = dir_name[: -len(vol) - 1] if dir_name.endswith("_" + vol) else None
                if dir_name in (explicit, vol) or (prefix and "_" not in prefix):
                    matches[vol] = f"service {name} (path)"
        containers = list(values.get("DUMP_CONTAINERS", []))
        if values.get("CONTAINER_NAME") and values.get("DB_NAME"):
            containers.append(values["CONTAINER_NAME"])
        for container in containers:
            for (_app, svc), (cname, vols) in mounts.items():
                if container_matches(container, svc, cname):
                    for vol in vols:
                        if vol in declared:
                            matches.setdefault(vol, f"service {name} (database dump of {svc})")

    exempt = read_exemptions(root, warn)
    for vol, why in caches.items():
        exempt.setdefault(vol, why)
    for vol in sorted(exempt):
        if vol not in declared:
            warn(EXEMPT_FILE, f"{EXEMPT_FILE} exempts {vol}, which no app declares. Remove the line if the volume has gone.")

    demo = demonstration(root)
    rows = []
    for vol in sorted(declared, key=lambda v: (declared[v][0], v)):
        app, rel, _n = declared[vol]
        # A gateway's restore guard (docs/gateway-restores.md)
        # must never be backed up, and backup.sh leaves every *_guard volume
        # out; a service file that names one by path is worth a warning.
        if vol.endswith("_guard"):
            how = covered.get(vol, planned.get(vol, ""))
            if how.endswith("(path)"):
                warn(rel, f"apps/{app} declares the restore guard {vol}, and the backup {how} names it. "
                          "A restore guard is never backed up (backup.sh leaves it out); remove it from BACKUP_PATHS.")
            rows.append((app, vol, "never backed up", "a restore guard; its ledger/ leaves with the logs"))
            continue
        if vol in demo:
            if vol in covered:
                say = error if covered[vol].endswith("(path)") else warn
                say(rel, f"apps/{app} is behind the demonstration gateway, and the backup {covered[vol]} covers its volume "
                         f"{vol}. A demonstration's data is never backed up (backup.sh leaves it out); remove the backup.")
            rows.append((app, vol, "never backed up", "a demonstration's, renewed by vps-demo-reset"))
            continue
        if vol in covered:
            rows.append((app, vol, "covered", covered[vol]))
        elif vol in planned:
            rows.append((app, vol, "NOT BACKED UP", ""))
        elif vol in exempt:
            rows.append((app, vol, "exempt", exempt[vol]))
        else:
            rows.append((app, vol, "NOT BACKED UP", ""))
            warn(rel, f"apps/{app} declares the volume {vol}, and no backup service covers it. "
                      f"Add a backup service for it (docs/03, step 9), or list it in {EXEMPT_FILE} with the reason it needs none.")

    if unreadable and (report or warnings):
        print(f"check-server-files: note: {len(unreadable)} backup service file(s) could not be decrypted here "
              f"({', '.join(sorted(unreadable))}), so their volumes were matched to services by app name only.")
    if report:
        width = max([len(f"{a}/{v}") for a, v, _s, _h in rows] + [10])
        for app, vol, status, how in rows:
            print(f"{app + '/' + vol:<{width}}  {status:<13}  {how}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
