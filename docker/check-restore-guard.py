#!/usr/bin/env python3
"""check-restore-guard.py -- refuse a gateway whose restore guard is unsound.

The sign-in gateway detects a restore of its database by comparing a
generation kept in the database with one kept in RESTORE_GUARD_DIR, a second
volume that the backups leave out (docs/gateway-restores.md). The guard only
works on a volume of its own that outlives the container:

  - without a mount there, the gateway falls back to -after-restore alone;
  - on an anonymous volume or a tmpfs, every recreate empties the guard, so
    every deploy would look like a rebuild and sign everyone out;
  - on a bind mount, an external volume or one with driver_opts, the guard
    lives somewhere the backups and the log export cannot recognise;
  - a guard volume whose Docker name does not end in _guard would be backed
    up, and its generation exported, because both leave out only
    /var/lib/docker/volumes/*_guard;
  - another mount inside the guard would put part of it in another volume.

So each service that sets RESTORE_GUARD_DIR must mount, at exactly that
directory, a writable named volume declared in the same project, whose key
ends in _guard and whose Docker name is the project's default for it (no
name:, external, driver or driver_opts), never through volume.subpath; no
other mount or tmpfs may lie at or inside the guard; no other service may
mount the guard volume writable; and the service must run with
read_only: true. In every enabled app, no service may mount a *_guard volume
writable other than a gateway at its RESTORE_GUARD_DIR, nor bind writable a
guard's directory or a directory above /var/lib/docker/volumes (directly, or
through a local volume's driver_opts), nor take volumes_from a gateway's
service (directly or through another service) or any container, unless :ro.
Because the files are read without interpolation, a writable mount whose
bind source, volume name or driver_opts device holds a variable is refused:
the variable could name the guard on the server. The
variable belongs in the compose files, and never in the app's secrets.

The check reads what Docker Compose itself makes of each enabled app, from
`docker compose config --format json --no-interpolate`, so anchors,
extends, nested includes, flow style, env_file and the root include list's
override files are all resolved as on the box. With Docker present, every
enabled app's configuration is read, so a guard set from a file outside the
app (an extends file, an env_file) is still seen; one Compose cannot read
here is refused only when a file the app reads mentions RESTORE_GUARD_DIR.
Without Docker, an app with such a mention (in its directory or any file
named by extends, env_file or include, to any depth) is refused, and a
server without the guard needs no Docker. A mention that resolves to no
service is refused, so a shape Compose reads differently from the text fails
closed.

    python3 scaffold/docker/check-restore-guard.py [SERVER_ROOT]

render-caddy-routes.sh runs it before it writes anything, so the renderer,
the drift check in CI and check-server-files.sh all refuse such a server.
Exit status: 0 when every guard is sound, 1 when one is not.
"""
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

GUARD_VAR = "RESTORE_GUARD_DIR"
PROJECT = "deploy"
MENTION = re.compile(rf"^[^#]*\b{GUARD_VAR}\b", re.M)


def strip_comment(line):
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


def include_entries(root):
    """{app: [compose files, the app's own first]} from the root include list.

    An entry is "- apps/x/docker-compose.yml", or a "path:" entry whose value
    may be a list (the app file and its overrides) on the same line or the
    lines below. Every apps/... yml named within one entry belongs to the app
    of the first one.
    """
    top = root / "docker-compose.yml"
    apps = {}
    if not top.is_file():
        return apps
    path_re = re.compile(r"(apps/([^/'\"\s,\]]+)/[^'\"\s,\]]+\.ya?ml)")
    entries, entry, entry_indent, in_include = [], None, None, False
    for raw in top.read_text().splitlines():
        line = strip_comment(raw).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_include = line.startswith("include:")
            entry = None
            continue
        if not in_include:
            continue
        if line.strip().startswith("- ") and (entry_indent is None or indent <= entry_indent):
            entry_indent = indent
            entry = []
            entries.append(entry)
        if entry is not None:
            entry.extend(path_re.findall(line))
    for entry in entries:
        if not entry:
            continue
        app = entry[0][1]
        files = apps.setdefault(app, [])
        for path, _ in entry:
            if path not in files:
                files.append(path)
    for app, files in apps.items():
        own = f"apps/{app}/docker-compose.yml"
        if own in files:
            files.remove(own)
            files.insert(0, own)
    return apps


PATH_TOKEN = re.compile(r"""(?:^|[\s'"\[,:=])((?:\.{1,2}/|/|~/)?[A-Za-z0-9_.@+-][A-Za-z0-9_./@+-]*\.(?:ya?ml|env)|(?:\.{1,2}/|/)[A-Za-z0-9_./@+-]*\.env[A-Za-z0-9_.-]*)""")


def referenced(path):
    """The files a compose or env file names by path (extends: file:, env_file,
    include), resolved against its own directory, that exist."""
    out = []
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return out
    for raw in text.splitlines():
        line = strip_comment(raw)
        for tok in PATH_TOKEN.findall(line):
            cand = Path(tok).expanduser()
            cand = cand if cand.is_absolute() else (path.parent / cand)
            try:
                cand = cand.resolve()
            except OSError:
                continue
            if cand.is_file() and not cand.name.endswith(".sops"):
                out.append(cand)
    return out


def mentions(root, app, files):
    """Whether any file the app reads names the variable outside a comment:
    its own directory, its compose files, and every file they name by path
    (extends, env_file, include), followed to any depth, inside the repository
    or not."""
    seen = set()
    todo = [root / f for f in files]
    app_dir = root / "apps" / app
    if app_dir.is_dir():
        for p in app_dir.rglob("*"):
            if p.is_file() and not p.is_symlink() and p.suffix in (".yml", ".yaml", ".env", ""):
                todo.append(p)
    while todo:
        p = todo.pop()
        try:
            p = p.resolve()
        except OSError:
            continue
        if p in seen or not p.is_file() or p.name.endswith(".sops") or p.stat().st_size > 1 << 20:
            continue
        seen.add(p)
        try:
            if MENTION.search(p.read_text(errors="replace")):
                return True
        except OSError:
            continue
        if p.suffix in (".yml", ".yaml"):
            todo.extend(referenced(p))
    return False


COMPOSE_TOOL = runpy.run_path(str(Path(__file__).resolve().with_name("compose_tool.py")))
SERVER = Path("/etc/vps-scaffold")  # only a provisioned server has it


def compose_json(root, app, files, compose):
    cmd = [*compose, "-p", PROJECT, "--project-directory", str(root / "apps" / app)]
    for f in files:
        cmd += ["-f", str(root / f)]
    cmd += ["config", "--format", "json", "--no-interpolate"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    out = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120, check=False)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip().splitlines()[-1] if out.stderr.strip() else f"exit {out.returncode}")
    return json.loads(out.stdout)


def norm(path):
    return path.rstrip("/") or "/"


def env_of(svc):
    env = svc.get("environment") or {}
    if isinstance(env, list):
        out = {}
        for e in env:
            k, eq, v = str(e).partition("=")
            out[k] = v if eq else None
        return out
    return env


def check_project(cfg, where, problems):
    found = 0
    vols = cfg.get("volumes") or {}
    project = cfg.get("name") or PROJECT
    for name, svc in sorted((cfg.get("services") or {}).items()):
        env = env_of(svc)
        if GUARD_VAR not in env:
            continue
        found += 1
        at = f"{where}: service {name}"
        guard = env[GUARD_VAR] or ""
        if not guard.startswith("/") or "$" in guard:
            problems.append(f"{at} sets {GUARD_VAR} to '{guard}', which is not a fixed absolute path in the container. Set {GUARD_VAR}=/guard.")
            continue
        guard = norm(guard)
        if svc.get("read_only") is not True:
            problems.append(f"{at} sets {GUARD_VAR} but does not run with read_only: true. Add read_only: true, so that only the guard volume can hold the guard.")
        for t in svc.get("tmpfs") or []:
            tp = norm(str(t).split(":", 1)[0])
            if tp == guard or tp.startswith(guard + "/"):
                problems.append(f"{at} has a tmpfs at {tp}, at or inside the guard, which every recreate empties. Mount the guard volume there and nothing else.")
        mounts = svc.get("volumes") or []
        at_guard = [m for m in mounts if norm(m.get("target") or "") == guard]
        inside = [m for m in mounts if norm(m.get("target") or "").startswith(guard + "/")]
        for m in inside:
            problems.append(f"{at} mounts {m.get('type')} {m.get('source') or ''} at {m.get('target')}, inside the guard. Nothing but the guard volume may be mounted at or below {guard}.")
        if not at_guard:
            problems.append(f"{at} sets {GUARD_VAR}={guard} but mounts no volume there, so the gateway can detect a restore only by -after-restore. Mount '- {name.replace('-', '_')}_guard:{guard}' and declare it under the top-level volumes.")
            continue
        if len(at_guard) > 1:
            problems.append(f"{at} mounts {len(at_guard)} things at {guard}; mount the guard volume alone.")
        for m in at_guard:
            kind, src = m.get("type"), m.get("source") or ""
            if kind != "volume" or not src:
                what = "an anonymous volume" if kind == "volume" else f"a {kind}"
                problems.append(f"{at} mounts {what} at {guard}. The guard must be a named volume ending in _guard, which the backups leave out and the log export can find.")
                continue
            if m.get("read_only"):
                problems.append(f"{at} mounts {guard} read-only. The gateway writes its guard there.")
            if (m.get("volume") or {}).get("subpath"):
                problems.append(f"{at} mounts the guard volume {src} through a subpath, which puts the ledger where the log export never looks. Mount the whole volume at {guard}.")

            if not src.endswith("_guard"):
                problems.append(f"{at} mounts the volume {src} at {guard}. A guard volume's name must end in _guard, because the backups leave out only volumes named so.")
            spec = vols.get(src)
            if spec is None:
                problems.append(f"{at} mounts the volume {src} at {guard}, which the project does not declare under its top-level volumes.")
                continue
            spec = spec or {}
            if spec.get("external"):
                problems.append(f"{at}: the guard volume {src} is external. Declare it as a plain volume, so its Docker name is {project}_{src}.")
            if spec.get("driver_opts") or spec.get("driver") not in (None, "", "local"):
                problems.append(f"{at}: the guard volume {src} sets a driver or driver_opts, which could put the guard outside /var/lib/docker/volumes/*_guard. Declare it as a plain volume.")
            real = spec.get("name") or f"{project}_{src}"
            if real != f"{project}_{src}":
                problems.append(f"{at}: the guard volume {src} is named {real}. Remove its name:, so its Docker name is {project}_{src}, which the backups and the log export recognise.")
    return found


VOLUMES_DIR = "/var/lib/docker/volumes"
GUARD_DIR_RE = re.compile(r"^/var/lib/docker/volumes/[^/]+_guard(/|$)")


def canonical_forms(path):
    """A host path normalised as restic and the kernel read it (./, //, ..),
    and with any links that exist resolved."""
    if not path or not path.startswith("/"):
        return []
    forms = {os.path.normpath("/" + path.lstrip("/")), os.path.realpath(path)}
    return sorted(forms)


def bind_reaches_a_guard(source):
    """A host path that is a guard volume's directory (or inside one), or
    that holds the volumes directory: the volumes directory, /var/lib/docker,
    ..., /. Judged in each canonical form."""
    for src in canonical_forms(source):
        if GUARD_DIR_RE.match(src + "/"):
            return True
        if src == "/" or VOLUMES_DIR == src or VOLUMES_DIR.startswith(src + "/"):
            return True
    return False


def volumes_from_entry(entry):
    """("service"|"container", name, read_only) for a volumes_from entry as
    Compose resolves it: "name", "service:name[:ro|:rw]" or
    "container:name[:ro|:rw]"."""
    parts = str(entry).split(":")
    kind = "service"
    if parts[0] in ("service", "container"):
        kind, parts = parts[0], parts[1:]
    mode = parts[1] if len(parts) > 1 else "rw"
    return kind, parts[0], mode == "ro"


def gateways_of(cfg):
    """{service: container name or None} for the services that set the variable."""
    return {name: svc.get("container_name") for name, svc in (cfg.get("services") or {}).items()
            if env_of(svc).get(GUARD_VAR)}


def check_writers(cfg, where, problems):
    """Only a gateway writes its guard (review of #389, finding 2): in every
    app's resolved configuration, refuse a writable mount of a Docker volume
    named *_guard other than a gateway's own mount at its RESTORE_GUARD_DIR,
    and a writable bind of a guard's directory or of a directory above the
    volumes directory. Read-only mounts are allowed."""
    vols = cfg.get("volumes") or {}
    project = cfg.get("name") or PROJECT
    for name, svc in sorted((cfg.get("services") or {}).items()):
        guard = norm(env_of(svc).get(GUARD_VAR) or "") if env_of(svc).get(GUARD_VAR) else None
        for m in svc.get("volumes") or []:
            if m.get("read_only"):
                continue
            target = norm(m.get("target") or "")
            if m.get("type") == "volume" and m.get("source"):
                spec = vols.get(m["source"]) or {}
                real = spec.get("name") or f"{project}_{m['source']}"
                # The check reads the files without interpolation, so a
                # variable could name the guard on the box (the app's .env
                # sets it). A writable mount must name its volume and its
                # driver_opts device outright.
                device = str((spec.get("driver_opts") or {}).get("device") or "")
                # Unresolved, "${DIR}:/x" reads as a volume named "${DIR}",
                # though on the box it is a bind of whatever DIR names.
                for what, value in (("source", str(m["source"])), ("name", str(spec.get("name") or "")), ("driver_opts device", device)):
                    if "$" in value:
                        problems.append(f"{where}: service {name} mounts the volume {m['source']} writable, at {m.get('target')}, whose {what} ({value}) holds a variable, which could name a gateway's restore guard on the server. Write it out, or mount it read-only.")
                if real.endswith("_guard") and not (guard and target == guard):
                    problems.append(f"{where}: service {name} mounts the guard volume {real} writable, at {m.get('target')}. Only the gateway writes its guard; mount it read-only, or not at all.")
                # A local volume whose driver_opts bind a host directory
                # (type: none, o: bind, device: ...) is a bind by another name.
                if device and bind_reaches_a_guard(device):
                    problems.append(f"{where}: service {name} mounts the volume {m['source']} writable, at {m.get('target')}, whose driver_opts bind {device}, which reaches a gateway's restore guard. Only the gateway writes its guard; mount it read-only, or bind a narrower path.")
            elif m.get("type") == "bind" and "$" in str(m.get("source") or ""):
                problems.append(f"{where}: service {name} binds {m.get('source')} writable, at {m.get('target')}. The source holds a variable, which could name a gateway's restore guard on the server. Write the path out, or bind it read-only.")
            elif m.get("type") == "bind" and bind_reaches_a_guard(m.get("source") or ""):
                problems.append(f"{where}: service {name} binds {m.get('source')} writable, at {m.get('target')}, which reaches a gateway's restore guard. Only the gateway writes its guard; bind it read-only, or a narrower path.")
    # volumes_from inherits every mount of the service or container it names,
    # the gateway's writable guard included, unless it is taken read-only. A
    # chain of services within the project is followed.
    services = cfg.get("services") or {}
    own = gateways_of(cfg)
    reaching = set(own)
    changed = True
    while changed:
        changed = False
        for name, svc in services.items():
            if name in reaching:
                continue
            for entry in svc.get("volumes_from") or []:
                kind, ref, ro = volumes_from_entry(entry)
                if ro:
                    continue
                if kind == "container":
                    # Any container may be a gateway, under any name, so a
                    # writable container reference is refused outright.
                    reaching.add(name)
                    changed = True
                    problems.append(f"{where}: service {name} takes volumes_from {entry} writable. A container named there could be a gateway, whose restore guard it would then write. Take it read-only (:ro), or name a service of this app.")
                    break
                if ref in reaching:
                    reaching.add(name)
                    changed = True
                    problems.append(f"{where}: service {name} takes volumes_from {entry}, which reaches a gateway's restore guard writable. Take it read-only (:ro), or not at all.")
                    break


def main(argv):
    root = Path(argv[0] if argv else ".").resolve()
    problems = []
    compose, found = COMPOSE_TOOL["find"]()
    # A server uses the Compose of its own Docker packages, whatever its version.
    if not compose and SERVER.is_dir() and shutil.which("docker"):
        compose = ["docker", "compose"]
    resolved = []  # (app, resolved configuration), for the writer check
    for app, files in sorted(include_entries(root).items()):
        files = [f for f in files if (root / f).is_file()]
        if not files:
            continue
        secret = root / "secrets" / "apps" / app / ".env.sops"
        if secret.is_file() and re.search(rf"^\s*(export\s+)?{GUARD_VAR}\s*[=:]", secret.read_text(errors="replace"), re.M):
            problems.append(f"secrets/apps/{app}/.env.sops sets {GUARD_VAR}, where no check can see the volume it needs. Set it in the app's compose file only, beside the volume it names.")
        # With Docker present, every enabled app's resolved configuration is
        # read, so a guard set from a file no scan names is still seen. A
        # configuration Compose cannot read here (an env file only the box
        # has, say) is refused only when a file the app reads mentions the
        # variable.
        mentioned = mentions(root, app, files)
        if not compose:
            if mentioned:
                problems.append(f"apps/{app} mentions {GUARD_VAR}, and checking it needs Docker Compose (docker compose config), and there is none that can be used here. {COMPOSE_TOOL['problem'](found)}.")
            continue
        try:
            cfg = compose_json(root, app, files, compose)
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            if mentioned:
                problems.append(f"apps/{app} mentions {GUARD_VAR}, and Docker Compose could not read its configuration: {e}")
            else:
                print(f"check-restore-guard: warning: apps/{app}: Docker Compose could not read its configuration ({e}), so its mounts were not checked.", file=sys.stderr)
            continue
        resolved.append((app, cfg))
        if check_project(cfg, f"apps/{app}", problems) == 0 and mentioned:
            problems.append(f"apps/{app} mentions {GUARD_VAR}, but in the configuration Docker Compose reads no service sets it. Write it as a plain environment entry of the gateway's service.")
    # Only a gateway writes its guard, judged in every app's resolved
    # configuration.
    for app, cfg in resolved:
        check_writers(cfg, f"apps/{app}", problems)
    for p in problems:
        print(f"check-restore-guard: {p}", file=sys.stderr)
    if problems:
        print(f"check-restore-guard: {len(problems)} problem(s). See scaffold/docs/gateway-restores.md.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
