#!/usr/bin/env python3
"""demogateway.py -- one demonstration gateway beside a standard one
(docs/07-auth.md, "A demonstration gateway beside the standard one").

    provision_demo_gateway: auth-demo

under the host in ansible/inventory.yml declares that apps/auth-demo, and no
other gateway of the server, runs the sign-in gateway's demonstration build.
check-app-declarations.py imports this file. A fault in what a container is
or shares holds back that app. A fault in where a site stands refuses the
whole deploy, because a held app keeps its container while Caddy would load
the new routes. The rules:

  - the declaration names one enabled second gateway (apps/auth-<name> with a
    scaffold-gateway-domains marker), once, on a server that does not also
    set provision_demo_server; anything else declares nothing;
  - every app whose sites the demonstration gateway guards carries the
    scaffold-data-fictional marker, no other app carries it, and no app has
    sites behind both;
  - the demonstration gateway shares no volume, network, mounted file,
    signing key or secret with the standard side, and its apps share no
    volume, network or namespace with it;
  - the two gateways' domains are apart: no other gateway's domain lies under
    the demonstration's, and each setting that names the demonstration
    gateway's address stays under its own domains.

Which gateway guards a site is read from .generated/caddy/site-gateways.tsv,
which render-caddy-routes.sh writes while the inventory names a demonstration
gateway, and which must agree with the routes Caddy loads (apps.caddy).

    demogateway.py --verify ROOT < config.json

checks the resolved stack (docker compose config --format json) in a server's
CI, where the secrets are stand-ins, so their values are not compared.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True  # a release stays as its manifest lists it

SERVER_KEY = "provision_demo_server"
GATEWAY_KEY = "provision_demo_gateway"
NAME = re.compile(r"auth-[a-z0-9][a-z0-9-]*")
GATEWAY = re.compile(r"auth(-[a-z0-9][a-z0-9-]*)?")
DOMAINS = re.compile(r"(?m)^[ \t]*#[ \t]*scaffold-gateway-domains:[ \t]*(\S.*)$")
FICTIONAL = re.compile(r"(?m)^[ \t]*#[ \t]*scaffold-data-fictional:")
ENABLED = re.compile(r"(?m)^\s*-\s+apps/([^/\s]+)/docker-compose\.yml\s*$")
# A setting whose value is a secret. A name that ends as a path or an address
# does is not one.
SECRET = re.compile(r"(?i)(secret|key|token|passw|credential|private|_code)")
NOT_SECRET = re.compile(r"(?i)(_file|_dir|_path|_url|_ttl|_host|_enabled)$")
# Services of the scaffold's own that stand between the apps, and are on no side.
NEUTRAL = ("caddy", "caddy-init")
# The label that render-demo-side.py gives what is on the demonstration side,
# and the one with which an image of the gateway says which build it is.
SIDE, DEMONSTRATION = "vps-scaffold.side", "demonstration"
BUILD = "org.backbar.gateway.build"
DOCKER_SECONDS = 40  # for everything that one check asks Docker of what is on the server


class Undeclared(Exception):
    """The inventory's declaration is present and declares nothing: why."""


def inventory(root):
    path = root / "ansible" / "inventory.yml"
    return path.read_text(errors="replace") if path.is_file() else ""


def declared(root, parse=True):
    """The gateway the inventory names, or None when it names none. Raises
    Undeclared for a declaration that is not beyond doubt. parse=False leaves
    out the reading as YAML, for a check that runs without PyYAML."""
    text = inventory(root)
    lines = re.findall(r"(?mi)^[ \t]*[\"']?(provision[_-]demo[a-z0-9_-]*)[\"']?[ \t]*([:=].*?)[ \t]*(?:#.*)?$", text)
    if any(v[0] == "=" for _, v in lines):
        raise Undeclared("a provision_demo line in ansible/inventory.yml has = where YAML has a colon")
    lines = [(k, v[1:].strip()) for k, v in lines]
    # A longer form of the server's setting, such as one kept for later, never counted.
    odd = sorted({k for k, _ in lines if not k.startswith(SERVER_KEY)} - {GATEWAY_KEY})
    if odd:
        raise Undeclared(f"ansible/inventory.yml sets {', '.join(odd)}, which is not a setting. The settings are "
                         f"{GATEWAY_KEY} and {SERVER_KEY}")
    values = [v.strip("'\"") for k, v in lines if k == GATEWAY_KEY]
    if not values:
        return None
    if len(set(values)) != 1 or not NAME.fullmatch(values[0]):
        raise Undeclared(f"{GATEWAY_KEY} in ansible/inventory.yml must name one second gateway, such as auth-demo")
    if re.search(r"(?mi)^[ \t]*[\"']?deploy_release_tree[\"']?[ \t]*:[ \t]*(?!true[ \t]*(#.*)?$)", text):
        raise Undeclared(f"{GATEWAY_KEY} needs the release tree, and ansible/inventory.yml sets deploy_release_tree to "
                         "something other than true")
    if any(k == SERVER_KEY and v.strip("'\"") != "false" for k, v in lines):
        raise Undeclared(f"ansible/inventory.yml sets both {SERVER_KEY}, for a server that is wholly a demonstration, "
                         f"and {GATEWAY_KEY}, for one gateway of a server that is not. Keep one of them")
    if parse:
        found = []

        def walk(node):
            for k, v in (node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()):
                if k == GATEWAY_KEY:
                    found.append(v)
                walk(v)
        try:
            import yaml
            walk(yaml.safe_load(text))
        except Exception:
            raise Undeclared(f"ansible/inventory.yml could not be read as YAML, so its {GATEWAY_KEY} does not count")
        # A line inside a block scalar is text, not a setting.
        if found != values:
            raise Undeclared(f"a {GATEWAY_KEY} line in ansible/inventory.yml is not a setting of the host")
    return values[0]


def under(host, domains):
    host = (host or "").strip().lower().lstrip(".").rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def snippets(root, app):
    folder = root / "apps" / app
    return "".join(f.read_text(errors="replace") + "\n" for f in sorted(folder.glob("*.caddy"))
                   if f.is_file() and not f.is_symlink())


def claimed(root, app):
    return [d for m in DOMAINS.findall(snippets(root, app)) for d in m.replace(",", " ").split()]


def key_lines(root, app):
    path = root / "apps" / app / "signing-keys.pub"
    text = path.read_text(errors="replace") if path.is_file() else ""
    return {w for l in text.splitlines() if not l.lstrip().startswith("#") for w in l.split() if len(w) >= 32}


def site_gateways(root):
    """{app: set(gateways)} from the renderer's table, held to the routes that
    Caddy loads: the same sites, each with the same gateway."""
    folder = root / ".generated" / "caddy"
    table, routes = folder / "site-gateways.tsv", folder / "apps.caddy"
    again = "Run bash scaffold/docker/render-caddy-routes.sh and commit .generated"
    if not table.is_file() or not routes.is_file():
        raise Undeclared(f".generated/caddy/site-gateways.tsv is missing, so no site can be placed. {again}")
    out, listed = {}, []
    for line in table.read_text().splitlines():
        if line and not line.startswith("#"):
            app, gateway, address = line.split("\t")
            out.setdefault(app, set()).add(gateway)
            listed.append((address, gateway))
    served, address = [], None
    for line in routes.read_text().splitlines():
        m = re.match(r"\s+vars scaffold_gateway (\S+):8080$", line)
        if m:
            served.append((address, m.group(1)))
        elif re.match(r"[^\s#}(].*\{\s*$", line):
            address = line.rstrip()[:-1].strip()
    if sorted(listed) != sorted(served):
        raise Undeclared(f".generated/caddy/site-gateways.tsv does not agree with the routes in apps.caddy. {again}")
    return out


def objects(node):
    """Every object in a piece of JSON."""
    if isinstance(node, dict):
        yield node
    for v in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from objects(v)


RESET_LABEL = "vps-scaffold.demo.prepare"  # docs/07, "The reset"


class Split:
    """The declared gateway and the apps behind it. name is None when the
    server declares none, or when the declaration does not count (problem)."""

    def __init__(self, root, parse=True):
        self.root, self.name, self.problem, self.apps = Path(root), None, None, set()
        # Each a list of (app, why): what refuses the deploy, and what holds the app.
        self.refusals, self.faults = [], []
        self.warnings = []  # what a deploy goes on in spite of
        # {app: (service, argument, volume, folder)}: how vps-demo-reset renews each app.
        self.resets = {}
        path = self.root / "docker-compose.yml"
        self.enabled = set(ENABLED.findall(path.read_text(errors="replace"))) if path.is_file() else set()
        try:
            self.name = declared(self.root, parse)
            if self.name:
                self.place()
        except (Undeclared, OSError, ValueError) as e:
            self.name, self.problem, self.apps, self.refusals = None, str(e), set(), []

    def fault(self, app, why):
        if (app, why) not in self.faults:
            self.faults.append((app, why))

    def refuse(self, app, why):
        if (app, why) not in self.refusals:
            self.refusals.append((app, why))

    def place(self):
        name = self.name
        folder = self.root / "apps" / name
        self.domains = claimed(self.root, name)
        if folder.is_symlink() or not self.domains or name not in self.enabled:
            raise Undeclared(f"{GATEWAY_KEY} names {name}, and apps/{name} is not an enabled second gateway with a "
                             "scaffold-gateway-domains marker")
        by_app = site_gateways(self.root)
        if by_app.get(name) != {name}:
            self.refuse(name, f"The sign-in site in apps/{name} is not under the gateway's own domains.")
        for app, on in sorted(by_app.items()):
            if app == name or name not in on:
                continue
            self.apps.add(app)
            if len(on) > 1:
                self.refuse(app, f"The sites of apps/{app} stand behind the demonstration gateway apps/{name} and "
                                "another gateway. Give each side an app of its own.")
            elif GATEWAY.fullmatch(app) or not FICTIONAL.search(snippets(self.root, app)):
                self.refuse(app, f"apps/{app} stands behind the demonstration gateway apps/{name}, and it is another "
                                 "gateway or its .caddy snippet has no scaffold-data-fictional marker.")
        for other in sorted(p.name for p in (self.root / "apps").iterdir() if GATEWAY.fullmatch(p.name)):
            if other == name:
                continue
            for d in claimed(self.root, other):
                if under(d, self.domains):
                    self.refuse(name, f"The domain {d} of apps/{other} is under a domain of the demonstration gateway.")
            if key_lines(self.root, other) & key_lines(self.root, name):
                self.refuse(name, f"apps/{name}/signing-keys.pub and apps/{other}/signing-keys.pub list the same key.")

    def marked(self, app):
        """The refusal for an app that carries the marker where it may not."""
        if app in self.apps:
            return None
        if self.name:
            return (f"apps/{app} carries a scaffold-data-fictional marker and does not stand behind the "
                    f"demonstration gateway apps/{self.name}.")
        return (f"The scaffold-data-fictional marker in apps/{app} does not count here: it counts only on a server "
                f"whose provision_data_class is public and which sets {SERVER_KEY}: true, or behind the gateway that "
                f"{GATEWAY_KEY} names, and never for health information.")

    def build(self, build, app, svcs):
        """The refusal for an image's build label on a server that declares a
        demonstration gateway, or None. Every gateway must carry the label."""
        if app == self.name and build is not None and svcs != [app]:
            return f"apps/{app} runs the sign-in gateway in a service other than {app}."
        if app == self.name and svcs == [app]:
            if build != "demo":
                return (f"The image is not the sign-in gateway's demonstration build, and {GATEWAY_KEY} in "
                        f"ansible/inventory.yml declares {app} as the demonstration gateway.")
        elif build == "demo":
            return (f"The image is the sign-in gateway's demonstration build, and {GATEWAY_KEY} in "
                    f"ansible/inventory.yml declares {self.name} alone. Use the standard build.")
        elif build is None and GATEWAY.fullmatch(app) and app in svcs and (self.root / "apps" / app).is_dir():
            return ("The image does not say which build of the sign-in gateway it is, and this server also runs a "
                    "demonstration gateway. Use an image with the org.backbar.gateway.build label.")
        return None

    # --- what is on the server ---------------------------------------------------

    def sides(self, config, owner):
        """{service: app} and {service: side}. True is the demonstration side,
        and None is a service of the scaffold's own between the apps."""
        services = config.get("services") or {}
        apps = self.root.resolve() / "apps"
        folders = {f.name for f in apps.iterdir() if f.is_dir()} if apps.is_dir() else set()
        demo = self.apps | {self.name} if self.name else set()
        # render-app-uids.py gives a service a <service>-uid-init, on its side.
        app_of = {s: owner.get(s) or owner.get(s.removesuffix("-uid-init")) or s for s in services}
        return app_of, {s: None if s in NEUTRAL or (s not in owner and s.startswith("egress-") and s[len("egress-"):] in folders)
                        else app_of[s] in demo for s in services}

    def wholly(self):
        """Whether the server is a demonstration as a whole, and so has one side."""
        return bool(re.search(rf"(?m)^\s*{SERVER_KEY}:\s*[\"']?true\b", inventory(self.root)))

    def moved(self, live, config, owner):
        """Refuses a release that gives a name to one side while a container or
        a volume of the other side has it on the server. A held service, or
        one that a stopped deploy did not reach, keeps its container and data
        under its name, while Caddy loads the new routes. What is there says
        its own side, so no earlier release has to be read."""
        if self.name and not live.is_symlink() and live.exists() and live.resolve() == self.root.resolve():
            self.refuse(self.name, "This server deploys from a checkout, which has already moved when this check "
                                   f"runs, so {GATEWAY_KEY} does not count here. It needs the release tree "
                                   "(deploy_release_tree: true).")
            return
        if not self.name and self.wholly():
            return
        project, (_, side) = config.get("name") or "deploy", self.sides(config, owner)
        where = {"volume": {}, "network": {}}  # {name on the server: side of the services that use it}
        for s, v in (config.get("services") or {}).items():
            if side[s] is None:
                continue
            for kind, used in (("volume", [m.get("source") for m in v.get("volumes") or [] if m.get("type") == "volume"]),
                               ("network", v.get("networks") or ())):
                for n in filter(None, used):
                    actual = ((config.get(kind + "s") or {}).get(n) or {}).get("name") or f"{project}_{n}"
                    where[kind][actual] = side[s]

        until = time.monotonic() + DOCKER_SECONDS

        def docker(*words):
            try:
                r = subprocess.run(["docker", *words], capture_output=True, text=True,
                                   timeout=max(until - time.monotonic(), 0.1))
            except (OSError, subprocess.TimeoutExpired):
                return None
            return None if r.returncode else r.stdout

        def listed(fields, *words):
            """A line for each thing and a JSON string for each field, so that a
            tab or a line break in somebody's label stays within it."""
            out = docker(*words, "--format", "\t".join("{{json (%s)}}" % f for f in fields))
            try:
                lines = [[]] if out is None else [[json.loads(x) for x in line.split("\t")] for line in out.splitlines() if line]
            except ValueError:
                lines = [[]]
            if any(len(line) != len(fields) for line in lines):
                why = ("Docker did not list what is on the server, so it is not known which side its containers and "
                       "volumes are on.")
                # The live release says only whether there may be something of
                # a demonstration. Without one, an ordinary server goes on.
                if self.name or os.path.lexists(live / ".generated/caddy/demo-side.yml"):
                    self.refuse(self.name or "the live release", why)
                elif why not in self.warnings:
                    self.warnings.append(why)
            return [line for line in lines if len(line) == len(fields)]

        def by_its_networks(image, networks):
            """Whether a container is the demonstration's when its image has the
            label too, which Docker copies to the container. A network has its
            label from the renderer alone."""
            says = docker("image", "inspect", "--format", '{{index .Config.Labels "%s"}}' % SIDE, "--", image) if image else None
            if not (says or "").strip():
                return True
            return any((docker("network", "inspect", "--format", '{{index .Labels "%s"}}' % SIDE, "--", n) or DEMONSTRATION).strip()
                       == DEMONSTRATION for n in networks if n not in ("", "none", "host", "bridge"))

        def refuse(kind, name, demo, what):
            self.refuse(name, f"A {kind} of the {'demonstration' if demo else 'standard'} side is still on the server, and "
                              f"this release uses its name on the other side. Give the app here a folder, services and "
                              f"volumes with other names, or have an administrator remove the {kind} {what}")

        for service, label, build, networks, of, name, image in listed(
                ('.Label "com.docker.compose.service"', f'.Label "{SIDE}"', f'.Label "{BUILD}"', ".Networks",
                 '.Label "com.docker.compose.project"', ".Names", ".Image"), "ps", "-a", "--no-trunc"):
            networks = networks.split(",")
            demo = build == "demo" or label == DEMONSTRATION and by_its_networks(image, networks)
            if of != project:  # only its networks can meet this release
                service = None
            # An app's one-shot init carries no side, and its app's container does.
            if service and (service in NEUTRAL or service.endswith("-uid-init")
                            or service.startswith("egress-") and side.get(service) is None):
                continue
            if side.get(service, demo) is not demo or any(where["network"].get(n, demo) is not demo for n in networks):
                refuse("container", service or name, demo, "first. Its data stays in its volumes." + (
                    "" if demo else " People cannot use the app from then until it runs again under another name."))
        for name, label in listed((".Name", f'.Label "{SIDE}"'), "volume", "ls"):
            demo = label == DEMONSTRATION
            if where["volume"].get(name, demo) is not demo:
                refuse("volume", name, demo, "first. That deletes the data in it, and is harmless only when " + (
                    "nobody needs what visitors entered in the demonstration." if demo else
                    "the app that used it never ran or its data is not needed any more."))

    # --- the resolved stack ----------------------------------------------------

    def reset(self, app, config, app_of):
        """Refuses an app that vps-demo-reset could not renew, since it would
        keep every visitor's entries: it has one service, with one volume and
        the argument that makes its image write the fictional data."""
        own = {s: config["services"][s] or {} for s, a in app_of.items()
               if a == app and s in config["services"] and not s.startswith("egress-")}
        main = [s for s in own if s.removesuffix("-uid-init") not in own or s.removesuffix("-uid-init") == s]
        mounts = [m for m in (own[main[0]].get("volumes") or [])
                  if m.get("type") == "volume"] if len(main) == 1 else []
        argument = str((own[main[0]].get("labels") or {}).get(RESET_LABEL, "")) if len(main) == 1 else ""
        if len(mounts) != 1 or not mounts[0].get("source") or mounts[0].get("read_only") \
                or not re.fullmatch(r"--?[a-z][a-z0-9-]*", argument):
            self.refuse(app, f"apps/{app} is on the demonstration side, where the server renews each app's data on a "
                             f"schedule. It needs one service, with one volume for its data and the label {RESET_LABEL}, "
                             "the argument with which its image writes the fictional data.")
            return
        volume = ((config.get("volumes") or {}).get(mounts[0]["source"]) or {}).get("name") or mounts[0]["source"]
        self.resets[app] = (main[0], argument, volume, mounts[0]["target"])

    def stack(self, config, owner, values, adapted=None, routes=True):
        """Adds the faults of the resolved stack. owner is {service: app};
        values says whether the settings are the server's own."""
        if not self.name:
            if self.wholly():
                return
            app_of, _ = self.sides(config, owner)
            for s, v in (config.get("services") or {}).items():
                mounts = {m.get("source") for m in (v or {}).get("volumes") or [] if m.get("type") == "volume"}
                nodes = [v] + [(config.get("volumes") or {}).get(n) for n in mounts]
                if any(SIDE in ((node or {}).get("labels") or {}) for node in nodes):
                    self.fault(app_of[s], f"apps/{app_of[s]} sets the label {SIDE}, which only the renderer writes, on a server "
                                          "that declares a demonstration gateway. Remove it.")
            return
        name, services = self.name, {s: v or {} for s, v in (config.get("services") or {}).items()}
        volumes, networks = config.get("volumes") or {}, config.get("networks") or {}
        apps, generated = self.root.resolve() / "apps", self.root.resolve() / ".generated" / "caddy"
        folders = {f.name for f in apps.iterdir() if f.is_dir()}
        app_of, side = self.sides(config, owner)
        for s, v in services.items():
            mounts = {m.get("source") for m in v.get("volumes") or [] if m.get("type") == "volume"} & set(volumes)
            for what, node in [(s, v)] * (not s.endswith("-uid-init")) + [(f"the volume {n} of {s}", volumes[n]) for n in sorted(mounts)]:
                if ((node or {}).get("labels") or {}).get(SIDE) != (DEMONSTRATION if side[s] else None):
                    self.fault(app_of[s], f"The label {SIDE} of {what} does not say which side it is on. The renderer writes "
                                          "it for what an app's own docker-compose.yml declares: run "
                                          "bash scaffold/docker/render-caddy-routes.sh and commit .generated.")
        used = {}
        for s, v in services.items():
            app, ours = app_of[s], side[s]
            # Caddy is on every app's network, where a second name could answer for another service.
            for alias in [v.get("container_name")] + [a for n in (v.get("networks") or {}).values()
                                                      for a in (n or {}).get("aliases") or []]:
                if alias in services and alias != s:
                    self.refuse(app, f"The service {s} also answers to the name {alias}, which is another service's.")
            if ours is None:
                continue
            for m in v.get("volumes") or []:
                kind, source = m.get("type"), m.get("source") or ""
                if kind == "volume" and source:
                    actual = (volumes.get(source) or {}).get("name") or source
                    used.setdefault(("volume", actual), set()).add(s)
                    if ours and (set(volumes.get(source) or {}) - {"name", "labels"}
                                 or actual != f"{config.get('name')}_{source}"):
                        self.fault(app, f"The volume {source} of {s} is not a plain volume of this stack, as each one on "
                                        "the demonstration side must be.")
                elif kind == "bind":
                    self.bind(s, app, ours, Path(os.path.realpath(source)), apps, generated, folders)
                elif ours and kind not in ("tmpfs", "volume"):
                    self.fault(app, f"{s}, on the demonstration side, has a mount of the kind {kind}.")
            for n in v.get("networks") or ():
                used.setdefault(("network", (networks.get(n) or {}).get("name") or n), set()).add(s)
            others = [k for k in ("network_mode", "pid", "ipc", "uts", "volumes_from", "secrets", "configs")
                      if v.get(k) and v[k] not in ("none", "private")]
            if ours and others:
                self.fault(app, f"{s}, on the demonstration side, sets {', '.join(others)}, which can reach outside its "
                                "own container.")
            for k in set(others) - {"secrets", "configs"}:
                for t in re.findall(r"[\w.-]+", str(v[k])):
                    if side.get(t):
                        self.fault(app, f"{s} takes {k} from {t}, on the demonstration side.")
        for (what, which), by in sorted(used.items()):
            if len({side[s] for s in by}) > 1:
                for s in sorted(by):
                    self.fault(app_of[s], f"The services {', '.join(sorted(by))} share the {what} {which} across the two "
                                          f"sides of the demonstration gateway apps/{name}.")
        for app in sorted(self.apps):
            self.reset(app, config, app_of)
        caddy = routes and (json.loads(Path(adapted).read_text()) if adapted else self.caddy(services, values))
        if caddy:
            self.routes(caddy, side)
        if values:
            self.settings(services, app_of, side)

    def bind(self, service, app, ours, source, apps, generated, folders):
        """A mounted path, which must not reach the other side's files."""
        name, demo = self.name, self.apps | {self.name}
        if ours:
            allowed = [apps / app] + ([generated / name] if service == name else [])
            if source != apps / name / "signing-keys.pub" and not any(f == source or f in source.parents for f in allowed):
                self.fault(app, f"{service}, on the demonstration side, mounts {source.name} from outside apps/{app}/.")
        elif any(source == f or f in source.parents or source in f.parents
                 for f in [generated / name] + [apps / a for a in folders if a in demo]):
            self.fault(app, f"{service} mounts {source.name}, which holds files of the demonstration side.")

    def caddy(self, services, values):
        """What Caddy makes of the whole configuration, or None, refused."""
        here = Path(__file__).resolve().parent / "check-caddy-adapt.sh"
        with tempfile.TemporaryDirectory() as tmp:
            stack, out = Path(tmp) / "stack.json", Path(tmp) / "caddy.json"
            # Private to this user: the caddy service's settings can be secrets.
            stack.write_text(json.dumps({"services": {"caddy": services.get("caddy")}}))
            r = subprocess.run(["bash", str(here), *(["--compose-config", str(stack)] if values else []), "--adapted", str(out)],
                               cwd=self.root, env={**os.environ, "SERVER_ROOT": str(self.root)}, capture_output=True, text=True)
            try:
                return json.loads(out.read_text())
            except (OSError, ValueError):
                self.refuse(self.name, "The routes could not be read from Caddy, so it is not known where they lead "
                                       f"({(r.stderr.strip().splitlines() or ['no answer'])[0]}).")
                return None

    def routes(self, caddy, side):
        """Every request that Caddy passes on goes to a service on the side of
        the site's own gateway. Caddy's own reading of the configuration
        leaves out no way of writing a route."""
        for server in caddy["apps"]["http"]["servers"].values():
            for route in [*(server.get("routes") or []), *((server.get("errors") or {}).get("routes") or []),
                          {"named": server.get("named_routes")}]:
                nodes = list(objects(route))
                proxies = [n for n in nodes if n.get("handler") == "reverse_proxy"]
                gateways = {n["scaffold_gateway"] for n in nodes if n.get("handler") == "vars" and "scaffold_gateway" in n}
                names = [h for m in route.get("match") or [] for h in m.get("host") or []]
                hosts, ours = ", ".join(names) or "every host", gateways == {self.name + ":8080"}
                if proxies and (len(gateways) != 1 or not names or any(under(h, self.domains) != ours for h in names)):
                    self.refuse(self.name, f"A route for {hosts} passes requests on and is not an app's site behind one "
                                           "gateway. Put it in the site block of an app's .caddy snippet.")
                    continue
                for p in proxies:
                    dials = [str(u.get("dial")) for u in p.get("upstreams") or []]
                    for d in dials or ["nothing it names"]:
                        host, _, port = d.partition(":")
                        if d != "{http.vars.scaffold_gateway}" and not (port.isdigit() and side.get(host) is ours):
                            self.refuse(self.name, f"The site {hosts} passes requests on to {d}, which is not the name and "
                                                   "port of a service on the site's own side of the demonstration gateway.")
                    if "dynamic_upstreams" in p or {"forward_proxy_url", "network_proxy"} & set(p.get("transport") or {}):
                        self.refuse(self.name, f"The site {hosts} finds where to pass requests on only as it runs. Name the "
                                               "service and its port.")

    def settings(self, services, app_of, side):
        def env(s):
            e = services[s].get("environment") or {}
            if isinstance(e, list):
                e = dict(x.partition("=")[::2] for x in e)
            return {k: str(v) for k, v in e.items() if v is not None}

        def secrets(s):
            out = {}
            for k, v in env(s).items():
                if SECRET.search(k) and not NOT_SECRET.search(k):
                    for word in re.split(r"[\s,]+", v):
                        if len(word) >= 8:
                            out.setdefault(word, k)
            return out

        def host(url):
            return re.sub(r"^[a-z]+://", "", url.strip().lower()).split("/")[0].split(":")[0]

        name = self.name
        gateways = [s for s in services if GATEWAY.fullmatch(s) and app_of[s] == s]
        for s in services:
            for g in gateways:
                # Each pair that holds a gateway and crosses the line; the
                # demonstration's side is the one held back.
                if side[s] is None or side[s] == side[g] or (s in gateways and not side[s]):
                    continue
                mine, theirs = secrets(s), secrets(g)
                for word in sorted(set(mine) & set(theirs), key=lambda w: mine[w]):
                    self.fault(app_of[s] if side[s] else g, f"{mine[word]} of {s} and {theirs[word]} of {g} hold the "
                                                            "same secret.")
        for g in gateways:
            e = env(g)
            if e.get("COOKIE_INSECURE", "").strip().lower() not in ("", "false", "0", "no", "off"):
                self.fault(name, f"{g} sets COOKIE_INSECURE, so a site of the other gateway could replace its cookies.")
            for k in ("DOMAIN", "AUTH_PUBLIC_URL", "COOKIE_DOMAIN"):
                v = e.get(k, "")
                if g == name and not under(host(v), self.domains) and (v or k != "COOKIE_DOMAIN"):
                    self.fault(name, f"{k} of {name} is not under the gateway's own domains "
                                     f"({', '.join(self.domains)}).")
                elif g != name and v and under(host(v), self.domains):
                    self.fault(name, f"{k} of {g} is under a domain of the demonstration gateway.")
        for s in services:
            for k in ("AUTH_URL", "GATEWAY_ASSERTION_ISSUER", "DEMO_SWITCH_URL") if side[s] and s != name and name in services else ():
                v = env(s).get(k, "")
                if v and host(v) != host(env(name).get("AUTH_PUBLIC_URL", "")):  # this gives no access, so it holds nothing back
                    self.warnings.append(f"{k} of {s} does not name the demonstration gateway, which is at the AUTH_PUBLIC_URL of {name}.")


def owners(root, config):
    """{service: app folder} for the services of a resolved stack."""
    owner = {}
    for f in sorted((root / "apps").glob("*/*.y*ml"), key=lambda f: f.name != "docker-compose.yml"):
        for s in config.get("services") or {}:
            if s not in NEUTRAL and re.search(rf"(?m)^  [\"']?{re.escape(s)}[\"']?:", f.read_text(errors="replace")):
                owner.setdefault(s, f.parent.name)
    return owner


def main(argv):
    if len(argv) != 3 or argv[1] != "--verify":
        raise SystemExit("usage: demogateway.py --verify ROOT < config.json")
    root = Path(argv[2]).resolve()
    split = Split(root)
    text = sys.stdin.read()  # always, or Docker Compose fails on the closed pipe
    if split.name:
        config = json.loads(text)
        split.stack(config, owners(root, config), values=False)
    faults = [f"{app}: {why}" for app, why in split.refusals + split.faults] + ([split.problem] if split.problem else [])
    for f in faults:
        print(f"demogateway: {f}", file=sys.stderr)
    if not faults and split.name:
        print(f"demogateway: OK, apps/{split.name} and {len(split.apps)} app(s) stand apart from the standard gateway")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
