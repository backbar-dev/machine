"""stacklib: what the deploy checks share (render-egress.py --verify, and
render-app-uids.py --verify where that exists).

Both checks read the stack as `docker compose config --format json` resolves
it, because the renderers read compose files line by line and compose
accepts forms they do not follow. This module attributes every service and
network of that stack to an app by resolving each app's file ON ITS OWN, the
way compose reads it (include:, extends: file: and flow style included), so
that a file cannot reach into another app's service or a scaffold service
by naming it. It is imported by path (the checks run with python3 -I).

Standard library only.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # a release stays as its manifest lists it


# Load the rules from this Machine checkout, even under python3 -I.
def _load(name, src):
    spec = importlib.util.spec_from_file_location(name, src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lib = _load("backbarlib", Path(__file__).resolve().parents[1] / "scripts/server/backbarlib.py")
COMPOSE_TOOL = _load("compose_tool", Path(__file__).resolve().with_name("compose_tool.py"))

# Services only the scaffold defines: Caddy's init, the egress proxies and the
# volume-owner inits. Caddy itself may be extended by an app with CADDY_KEYS.
SCAFFOLD_NAME = lib.SCAFFOLD_NAME
CADDY_KEYS = {"volumes", "environment"}
CROSS_KEYS = ("network_mode", "pid", "ipc")


# Monitor's evidence: the one host path outside apps/<app>/ that an app may
# bind. The folder is exactly EVIDENCE_PUBLIC (written exactly: no "..", no
# repeated or trailing slash, no parent or child), mounted read-only, into the
# service EVIDENCE_SERVICE of the app EVIDENCE_APP. The compose audit
# (ansible/files/compose-audit/check-compose-hardening.py) is installed on its
# own. It sees the path and service. Only the stack gate knows the owning
# app. test_stack_gate_evidence.py checks both decisions.
EVIDENCE_PUBLIC = "/var/lib/backbar-monitor/public"
EVIDENCE_SERVICE = "monitor"
EVIDENCE_APP = "monitor"


def evidence_mount_ok(src, read_only, service, app):
    """True only for Monitor's public evidence folder, read-only, into its
    own service. Anything else under the collector's tree stays refused."""
    return (src == EVIDENCE_PUBLIC and read_only is True
            and service == EVIDENCE_SERVICE and app == EVIDENCE_APP)


class Unresolvable(Exception):
    pass


def enabled_apps(root):
    """The apps the root docker-compose.yml includes, as the renderer reads them."""
    path = os.path.join(root, "docker-compose.yml")
    if not os.path.isfile(path):
        return []
    rx = re.compile(r"^\s*-\s+apps/([^/]+)/docker-compose\.yml\s*$")
    return [m.group(1) for m in map(rx.match, open(path, encoding="utf-8", errors="replace")) if m]


def server_setting(root, key):
    """The value of a top-level key in .scaffold-server.yml, or None."""
    path = os.path.join(root, ".scaffold-server.yml")
    if not os.path.isfile(path):
        return None
    for line in open(path, encoding="utf-8", errors="replace"):
        m = re.match(r"^" + re.escape(key) + r":\s*(.*?)\s*(#.*)?$", line.rstrip("\n"))
        if m:
            return m.group(1).strip("'\"")
    return None


def write_atomic(out_dir, name, text):
    """Write out_dir/name through a temporary file, so a reader never sees half of it."""
    p = os.path.join(out_dir, name)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(p + ".tmp", p)


def app_files(root):
    """{app: [file, ...]}: each app's docker-compose.yml, and any other file
    under apps/<app>/ that the root docker-compose.yml includes."""
    out = {}
    for app in enabled_apps(root):
        out[app] = [os.path.join("apps", app, "docker-compose.yml")]
    path = os.path.join(root, "docker-compose.yml")
    if os.path.isfile(path):
        rx = re.compile(r"^\s*-\s+(apps/([^/]+)/[^/\s]+\.ya?ml)\s*$")
        for m in map(rx.match, open(path, encoding="utf-8", errors="replace")):
            if m and m.group(2) in out and m.group(1) not in out[m.group(2)]:
                out[m.group(2)].append(m.group(1))
    return out


def gateways(root, apps):
    """apps/auth, and each apps/auth-<name> whose snippet names its domains
    (scaffold-gateway-domains), as render-caddy-routes.sh detects them."""
    out = {"auth"} & set(apps)
    for a in apps:
        if not re.match(r"^auth-[a-z0-9][a-z0-9-]*$", a):
            continue
        d = os.path.join(root, "apps", a)
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.endswith(".caddy") and re.search(r"(?m)^\s*#\s*scaffold-gateway-domains:\s*\S",
                                                  open(os.path.join(d, f), encoding="utf-8", errors="replace").read()):
                out.add(a)
    return out


def docker_resolver(root, project, files, normalize):
    """Run docker compose config on the given files, as the stack's project."""
    # On a server Docker's plugin is the only Compose, whatever its version.
    cmd = [*(COMPOSE_TOOL.find()[0] or ["docker", "compose"]), "-p", project]
    for f in files:
        cmd += ["-f", f]
    cmd += ["config", "--format", "json", "--no-consistency"]
    if not normalize:
        cmd += ["--no-interpolate", "--no-env-resolution", "--no-normalize"]
    try:
        p = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unresolvable(f"docker compose could not be run: {e}")
    if p.returncode != 0:
        raise Unresolvable(" ".join(p.stderr.split())[:300])
    try:
        return json.loads(p.stdout)
    except ValueError as e:
        raise Unresolvable(f"docker compose printed no configuration: {e}")


def as_dict(value):
    if isinstance(value, list):
        return {v: {} for v in value}
    return value or {}


def effective_network(cfg_networks, project, key):
    net = cfg_networks.get(key) or {}
    return net.get("name") or f"{project}_{key}"


def effective_volume(cfg_volumes, project, key):
    """The name Docker gives a volume key: its name:, or <project>_<key>."""
    vol = cfg_volumes.get(key) or {}
    return vol.get("name") or f"{project}_{key}"


def device_bind(spec):
    """The host path a top-level volume binds through driver_opts, or None.
    A volume with the local driver (the default) and a device is a bind
    mount in disguise: type: none with o: bind (or rbind) and device: <host
    path>, or any absolute device. ansible/files/compose-audit/
    check-compose-hardening.py holds the same definition (device_bind_source);
    docker/tests/test_stack_gate_evidence.py fails if the two differ."""
    spec = spec or {}
    if spec.get("driver") not in (None, "", "local"):
        return None
    opts = spec.get("driver_opts") or {}
    device = str(opts.get("device") or "")
    if not device:
        return None
    o = [x.strip() for x in str(opts.get("o") or "").split(",")]
    if str(opts.get("type") or "") == "none" or "bind" in o or "rbind" in o or device.startswith("/"):
        return device
    return None


def named_mounts(svc):
    """The named-volume keys a resolved service mounts."""
    return [m.get("source") for m in (svc.get("volumes") or [])
            if isinstance(m, dict) and m.get("type") == "volume" and m.get("source")]


class Stack:
    """The resolved stack, with each service and network attributed."""

    def __init__(self, root, cfg, resolver=docker_resolver):
        self.root = root
        self.cfg = cfg
        self.project = cfg.get("name", "")
        self.services = cfg.get("services") or {}
        self.networks = cfg.get("networks") or {}
        self.apps = [a for a in enabled_apps(root) if os.path.isdir(os.path.join(root, "apps", a))]
        self.gateways = gateways(root, self.apps)
        self.refusals = []
        self.owner = {}           # service -> app
        self.net_owner = {}       # effective network name -> app
        self.volumes = cfg.get("volumes") or {}
        self.vol_owner = {}       # effective volume name -> app, or "scaffold"
        self.caddy_from = {}      # app -> keys it adds to caddy
        self.alone = {}           # app -> its files resolved on their own
        self.resolver = resolver
        self._attribute()

    def _attribute(self):
        produced, key_owner, declared = {}, {}, []
        # The networks the renderer makes for each app are that app's, whoever
        # names them.
        for app in self.apps:
            for suffix in lib.NETWORK_SUFFIXES:
                self.net_owner[f"{self.project}_{app}{suffix}"] = app
        files = app_files(self.root)
        for app in self.apps:
            alone = {"services": {}, "networks": {}, "volumes": {}, "configs": {}, "secrets": {}}
            for rel in files.get(app, []):
                try:
                    one = self.resolver(self.root, self.project, [rel], False)
                except Unresolvable as e:
                    self.refusals.append(f"{rel} could not be resolved on its own: {e}")
                    continue
                for svc, body in (one.get("services") or {}).items():
                    if svc in alone["services"] and svc != "caddy":
                        self.refusals.append(f"the service \"{svc}\" is defined twice among apps/{app}'s files")
                    if svc == "caddy" and "caddy" in alone["services"]:
                        alone["services"]["caddy"] = {**alone["services"]["caddy"], **body}
                    else:
                        alone["services"][svc] = body
                for top in ("networks", "volumes", "configs", "secrets"):
                    alone[top].update(one.get(top) or {})
            self.alone[app] = alone
            for svc, body in (alone.get("services") or {}).items():
                if svc == "caddy":
                    extra = sorted(set(body) - CADDY_KEYS)
                    if extra:
                        self.refusals.append(f"apps/{app}/docker-compose.yml adds {', '.join(extra)} to caddy; an app may "
                                             "add only volumes and environment to Caddy")
                    self.caddy_from[app] = sorted(body)
                    continue
                if SCAFFOLD_NAME.match(svc):
                    self.refusals.append(f"apps/{app}/docker-compose.yml defines \"{svc}\", a name the scaffold keeps "
                                         "for its own services (Caddy's init, the egress proxies and the volume-owner inits)")
                    continue
                produced.setdefault(svc, []).append(app)
            alone_nets = alone.get("networks") or {}
            for key in alone_nets:
                if key == "default":
                    continue
                name = effective_network(alone_nets, self.project, key)
                if name in self.net_owner and self.net_owner[name] != app:
                    self.refusals.append(f"apps/{app}/docker-compose.yml defines the network \"{key}\" as {name}, which "
                                         f"belongs to apps/{self.net_owner[name]}")
                    continue
                self.net_owner[name] = app
            alone_vols = alone.get("volumes") or {}
            for key in alone_vols:
                key_owner.setdefault(key, set()).add(app)
                declared.append((app, key, effective_volume(alone_vols, self.project, key),
                                 bool((alone_vols.get(key) or {}).get("name"))))
        # A volume belongs to the app that declares it under its own key; a
        # key that borrows a name with name: comes second, so it is the one
        # refused when the name is already another app's.
        for app, key, name, aliased in sorted(declared, key=lambda d: d[3]):
            if name in self.vol_owner and self.vol_owner[name] != app:
                self.refusals.append(f"apps/{app}/docker-compose.yml defines the volume \"{key}\" as {name}, which "
                                     f"belongs to apps/{self.vol_owner[name]}")
                continue
            self.vol_owner[name] = app
        # A volume no app's file declares is the scaffold's (Caddy's, say). A
        # name used by two owners is one Docker volume shared between them.
        for key in self.volumes:
            name = effective_volume(self.volumes, self.project, key)
            owners = key_owner.get(key) or {"scaffold"}
            for o in owners:
                if name in self.vol_owner and self.vol_owner[name] != o:
                    msg = (f"the volume \"{key}\" is {name}, which belongs to "
                           + ("the scaffold" if self.vol_owner[name] == "scaffold" else f"apps/{self.vol_owner[name]}"))
                    if msg not in self.refusals:
                        self.refusals.append(msg)
                else:
                    self.vol_owner.setdefault(name, o)
        for svc, apps in sorted(produced.items()):
            if len(apps) > 1:
                self.refusals.append(f"the service \"{svc}\" is defined by apps/{' and apps/'.join(apps)}; each service "
                                     "belongs to one app")
            self.owner[svc] = apps[0]

    def path_checks(self):
        """Review 2026-12-07, N2: an app's files reach no file outside
        apps/<app>/. Every env_file, bind-mount source and configs or secrets
        file of the app's services, as its own files resolve them, lies under
        apps/<app>/ (a bind mount may also read the rendered .generated/caddy);
        an extends: file: elsewhere shows up as such a path. What an app adds
        to Caddy is read-only mounts of its own named volumes or of paths
        under apps/<app>/, and environment."""
        out = []
        root = os.path.realpath(self.root)
        generated = os.path.join(root, ".generated", "caddy")

        def inside(path, base):
            p = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
            return p == base or p.startswith(base + os.sep)

        def filled(path, what, app):
            # The app's files are read unfilled, so a ${VARIABLE} in a path
            # would be checked as a folder name and filled in when compose
            # runs (review P1). No path may carry one.
            if "$" in str(path):
                out.append(f"apps/{app}: the {what} {path} carries a variable; write the path out")
                return True
            return False

        files = app_files(self.root)
        for app in sorted(self.alone):
            for rel in files.get(app, []):
                try:
                    text = open(os.path.join(root, rel), encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                block = False
                for line in text.splitlines():
                    if re.match(r"^include:\s*$", line):
                        block = True
                        continue
                    if block and line and not line[0].isspace() and not line.startswith("#"):
                        block = False
                    if block and "$" in line.split("#", 1)[0]:
                        out.append(f"{rel}: an include path carries a variable; write the path out")

        for app, alone in sorted(self.alone.items()):
            own = os.path.join(root, "apps", app)
            declared = set(alone.get("volumes") or {})
            for top in ("configs", "secrets"):
                for key, body in (alone.get(top) or {}).items():
                    f = (body or {}).get("file")
                    if f and filled(f, f"{top[:-1]} file", app):
                        continue
                    if f and not inside(f, own):
                        out.append(f"apps/{app}: the {top[:-1]} \"{key}\" reads {f}, outside apps/{app}/")
            # A named volume whose driver_opts bind a host directory is a bind
            # mount in disguise, judged as one. Monitor's evidence exception
            # covers direct binds only, so it never applies here.
            for key, spec in sorted((alone.get("volumes") or {}).items()):
                dev = device_bind(spec)
                if dev is None:
                    continue
                if filled(dev, f"driver_opts device of the volume {key}", app):
                    continue
                if not (dev.startswith("/") and inside(dev, own)):
                    out.append(f"volume {key}: driver_opts bind {dev}, outside apps/{app}/")
            for svc, body in sorted((alone.get("services") or {}).items()):
                for e in body.get("env_file") or []:
                    path = e.get("path") if isinstance(e, dict) else e
                    if path and filled(path, "env_file", app):
                        continue
                    if path and not inside(path, own):
                        out.append(f"{svc}: env_file {path} lies outside apps/{app}/")
                ext = body.get("extends")
                if isinstance(ext, dict) and ext.get("file") and filled(ext["file"], "extends file", app):
                    pass
                elif isinstance(ext, dict) and ext.get("file") and not inside(ext["file"], own):
                    out.append(f"{svc}: extends {ext['file']}, outside apps/{app}/")
                for m in body.get("volumes") or []:
                    if not isinstance(m, dict):
                        continue
                    src = m.get("source") or ""
                    if m.get("type") == "bind" and filled(src, "bind source", app):
                        continue
                    if m.get("type") == "bind":
                        ok = (inside(src, own) or (svc != "caddy" and m.get("read_only") and inside(src, generated))
                              or evidence_mount_ok(src, m.get("read_only"), svc, app))
                        if not ok:
                            out.append(f"{svc}: mounts {src}, outside apps/{app}/")
                        elif svc == "caddy" and not m.get("read_only"):
                            out.append(f"caddy: apps/{app} mounts {src} into Caddy writable; mount it read-only")
                    elif svc == "caddy":
                        if m.get("type") != "volume" or src not in declared:
                            out.append(f"caddy: apps/{app} mounts {src or m.get('type')} into Caddy, which is not a "
                                       f"volume apps/{app} declares")
                        elif not m.get("read_only"):
                            out.append(f"caddy: apps/{app} mounts its volume {src} into Caddy writable; mount it "
                                       "read-only")
        # A second line: the bind sources and env files of each app's services
        # in the stack as compose fills it in, against the same folder.
        for name, svc in sorted(self.services.items()):
            app = self.owner.get(name)
            if app is None or name == "caddy":
                continue
            own = os.path.join(root, "apps", app)
            for m in svc.get("volumes") or []:
                if not isinstance(m, dict) or m.get("type") != "bind":
                    continue
                src = m.get("source") or ""
                gateway_keys = any(inside(src, os.path.join(root, "apps", g, "signing-keys.pub"))
                                   for g in self.gateways)
                if not (inside(src, own) or (m.get("read_only") and (inside(src, generated) or gateway_keys))
                        or evidence_mount_ok(src, m.get("read_only"), name, app)):
                    msg = f"{name}: mounts {src}, outside apps/{app}/"
                    if msg not in out:
                        out.append(msg)
            for e in svc.get("env_file") or []:
                path = e.get("path") if isinstance(e, dict) else e
                if path and not inside(path, own):
                    msg = f"{name}: env_file {path} lies outside apps/{app}/"
                    if msg not in out:
                        out.append(msg)
        return out

    def nets_of(self, name):
        return as_dict(self.services.get(name, {}).get("networks"))

    def common_checks(self, generated):
        """The checks that hold in every state. generated is the set of
        service names the scaffold's own files define (Caddy, its init, and
        the rendered overlays); every other service must come from exactly
        one app's file."""
        out = list(self.refusals) + self.path_checks()
        for name, svc in sorted(self.services.items()):
            app = self.owner.get(name)
            if app is None and name not in generated:
                out.append(f"{name}: no app's file defines this service, and the scaffold does not either")
            for key in CROSS_KEYS:
                val = str(svc.get(key) or "")
                if val == "host":
                    out.append(f"{name}: {key} \"host\" shares the host's namespace")
                elif val.startswith("container:"):
                    out.append(f"{name}: {key} \"{val}\" borrows another container's namespace, which cannot be "
                               "tied to an app; use service: within the app")
                elif val.startswith("service:"):
                    target = val.split(":", 1)[1]
                    if self.owner.get(target) != app or app is None:
                        out.append(f"{name}: {key} \"{val}\" borrows the namespace of a service that is not of the "
                                   f"same app")
            for ref in svc.get("volumes_from") or []:
                ref = str(ref)
                if ref.startswith("container:"):
                    out.append(f"{name}: takes the volumes of {ref} (volumes_from), which cannot be tied to an app")
                    continue
                target = (ref.split(":", 1)[1] if ref.startswith("service:") else ref).split(":", 1)[0]
                if app is None or self.owner.get(target) != app:
                    out.append(f"{name}: takes the volumes of {target} (volumes_from), which is not of the same app")
                elif any(isinstance(m, dict) and m.get("type") == "bind" and m.get("source") == EVIDENCE_PUBLIC
                         for m in (self.services.get(target) or {}).get("volumes") or []):
                    # Monitor's evidence goes into the service monitor alone.
                    out.append(f"{name}: takes the volumes of {target} (volumes_from), which include Monitor's "
                               f"evidence {EVIDENCE_PUBLIC}; only the service {EVIDENCE_SERVICE} may mount it")
            if name == "caddy" or name in generated:
                continue
            for key in sorted(set(named_mounts(svc))):
                eff = effective_volume(self.volumes, self.project, key)
                other = self.vol_owner.get(eff)
                if other is not None and other != app:
                    out.append(f"{name}: mounts {key} ({eff}), which belongs to "
                               + ("the scaffold" if other == "scaffold" else f"apps/{other}")
                               + (f", not apps/{app}" if app else ""))
            for key in sorted(self.nets_of(name)):
                eff = effective_network(self.networks, self.project, key)
                other = self.net_owner.get(eff)
                if eff in (f"{self.project}_egress_out", f"{self.project}_edge"):
                    out.append(f"{name}: joins {key}, which only the egress proxies and Caddy may join")
                elif other is not None and other != app and not (
                        eff.endswith(lib.MEMBERS_NET_SUFFIX) and app in self.gateways):
                    out.append(f"{name}: joins {key} ({eff}), which belongs to apps/{other}"
                               + (f", not apps/{app}" if app else ""))
        return out


def resolve_alone(root, project, rel, resolver=docker_resolver):
    """A generated overlay resolved on its own, normalised as the full stack
    is, so that a service it defines can be compared with the stack's."""
    return resolver(root, project, [rel], True)


def canonical(value):
    return json.dumps(value, sort_keys=True)
