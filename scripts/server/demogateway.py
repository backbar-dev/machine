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
import sys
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
    Caddy loads: the same sites, each with the same gateway. Also returns
    each site's app and gateway with the lines of its block."""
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
    served, address, blocks = [], None, {}
    for line in routes.read_text().splitlines():
        m = re.match(r"\s+vars scaffold_gateway (\S+):8080$", line)
        if m:
            served.append((address, m.group(1)))
        elif re.match(r"[^\s#}(].*\{\s*$", line):
            address = line.rstrip()[:-1].strip()
            blocks[address] = []
        elif address:
            blocks[address].append(line)
    if sorted(listed) != sorted(served):
        raise Undeclared(f".generated/caddy/site-gateways.tsv does not agree with the routes in apps.caddy. {again}")
    owner = {line.split("\t")[2]: tuple(line.split("\t")[:2])
             for line in table.read_text().splitlines() if line and not line.startswith("#")}
    return out, [(*owner[a], lines) for a, lines in blocks.items() if a in owner]


def upstreams(lines):
    """The host names a site block sends requests to: every word with a port or
    a scheme, and every word of a line that names upstreams."""
    out = set()
    for line in lines:
        words = line.split("#")[0].split()
        named = words[:1] and words[0] in ("reverse_proxy", "to", "forward_auth", "php_fastcgi", "import")
        for w in words:
            m = re.fullmatch(r"([a-z0-9]+://)?([A-Za-z0-9][\w.-]*)(:\d+)?(/\S*)?", w.strip("\"'`"))
            if m and (m.group(1) or m.group(3) or (named and not w.startswith('"'))):
                out.add(m.group(2).lower())
    return out


class Split:
    """The declared gateway and the apps behind it. name is None when the
    server declares none, or when the declaration does not count (problem)."""

    def __init__(self, root, parse=True):
        self.root, self.name, self.problem, self.apps = Path(root), None, None, set()
        # Each a list of (app, why): what refuses the deploy, and what holds the app.
        self.refusals, self.faults = [], []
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
        by_app, self.sites = site_gateways(self.root)
        if by_app.get(name) != {name}:
            self.refuse(name, f"The sign-in site in apps/{name} is not under the gateway's own domains.")
        for app, on in sorted(by_app.items()):
            if app == name or name not in on:
                continue
            self.apps.add(app)
            if GATEWAY.fullmatch(app):
                self.refuse(app, f"A site of the gateway apps/{app} is under a domain of the demonstration gateway "
                                f"apps/{name}.")
            elif len(on) > 1:
                self.refuse(app, f"The sites of apps/{app} stand behind the demonstration gateway apps/{name} and "
                                "another gateway. Give each side an app of its own.")
            elif not FICTIONAL.search(snippets(self.root, app)):
                self.refuse(app, f"apps/{app} stands behind the demonstration gateway apps/{name} without a "
                                "scaffold-data-fictional marker in its .caddy snippet.")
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

    # --- the resolved stack ----------------------------------------------------

    def stack(self, config, owner, values):
        """Adds the faults of the resolved stack. owner is {service: app};
        values says whether the settings are the server's own."""
        if not self.name:
            return
        name, services = self.name, {s: v or {} for s, v in (config.get("services") or {}).items()}
        volumes, networks = config.get("volumes") or {}, config.get("networks") or {}
        gateway = services.get(name)
        if gateway is None:
            self.refuse(name, f"The resolved stack has no service named {name}.")
            return
        apps, generated = self.root.resolve() / "apps", self.root.resolve() / ".generated" / "caddy"
        demo = self.apps | {name}
        folders = {f.name for f in apps.iterdir() if f.is_dir()}
        # render-app-uids.py gives a service a <service>-uid-init, on its side.
        app_of = {s: owner.get(s) or owner.get(s.removesuffix("-uid-init")) or s for s in services}
        neutral = {s for s in services if s in NEUTRAL or
                   (s not in owner and s.startswith("egress-") and s[len("egress-"):] in folders)}
        side = {s: None if s in neutral else app_of[s] in demo for s in services}

        def both(a, b, what):
            """The fault of two services on different sides, for each app."""
            for s, t in ((a, b), (b, a)):
                self.fault(app_of[s], f"The services {s} and {t} share {what}, and one of them is on the "
                                      f"demonstration side (apps/{name}).")

        used = {}
        for s, v in services.items():
            if side[s] is None:
                continue
            for m in v.get("volumes") or []:
                kind, source = m.get("type"), m.get("source") or ""
                if kind == "volume" and source:
                    spec = volumes.get(source) or {}
                    used.setdefault(("the volume", spec.get("name") or source), set()).add(s)
                    device = (spec.get("driver_opts") or {}).get("device")
                    if device:
                        used.setdefault(("the volume at", os.path.realpath(device)), set()).add(s)
                    if s == name and (spec.get("external") or spec.get("driver_opts") or spec.get("driver", "local") != "local"):
                        self.fault(name, f"The volume {source} of the demonstration gateway is not a plain volume of "
                                         "this stack.")
                elif kind == "bind":
                    self.bind(s, app_of[s], side[s], Path(os.path.realpath(source)), apps, generated, folders)
                elif kind not in ("tmpfs", "volume") and s == name:
                    self.fault(name, f"The demonstration gateway has a mount of the kind {kind}.")
            for n in v.get("networks") or ([] if v.get("network_mode") else ["default"]):
                used.setdefault(("the network", (networks.get(n) or {}).get("name") or n), set()).add(s)
                if s == name and (networks.get(n) or {}).get("external"):
                    self.fault(name, f"The network {n} of the demonstration gateway is not one of this stack.")
            for kind in ("secrets", "configs"):
                for item in v.get(kind) or []:
                    source = item.get("source") if isinstance(item, dict) else item
                    spec = (config.get(kind) or {}).get(source) or {}
                    if s == name:
                        self.fault(name, f"The demonstration gateway takes the Compose {kind} entry {source}. Its "
                                         "settings belong in its own .env.")
                    used.setdefault((f"the {kind} entry", spec.get("file") or spec.get("name") or source), set()).add(s)
            for key in ("network_mode", "pid", "ipc", "uts", "volumes_from"):
                for value in ([v[key]] if isinstance(v.get(key), str) else v.get(key) or []):
                    other = value.split(":")[1] if value.startswith("service:") else value.split(":")[0]
                    if other in services and side[other] is not None and side[other] != side[s]:
                        both(s, other, f"a namespace or mounts ({key})")
                    elif s == name and value != "none":
                        self.fault(name, f"The demonstration gateway sets {key}, which takes it out of its own "
                                         "namespaces.")
        for (what, which), by in sorted(used.items()):
            ours = sorted(s for s in by if side[s])
            theirs = sorted(s for s in by if not side[s])
            for a in ours:
                for b in theirs:
                    both(a, b, f"{what} {os.path.basename(which)}")
        # A site whose gateway is on one side and whose upstream is on the
        # other, by any name Docker answers for a container.
        project = config.get("name") or "deploy"
        named = {}
        for s, v in services.items():
            alias = [a for n in (v.get("networks") or {}).values() if isinstance(n, dict) for a in n.get("aliases") or []]
            for n in (s, v.get("container_name") or s, f"{project}-{s}-1", v.get("hostname") or s, *alias):
                named.setdefault(n.lower(), set()).add(s)
        sites = [(app, gateway == name, lines) for app, gateway, lines in self.sites]
        caddyfile = self.root / "Caddyfile"
        if caddyfile.is_file():
            sites.append((name, False, caddyfile.read_text(errors="replace").splitlines()))
        for app, ours, lines in sites:
            for n in sorted(upstreams(lines) & set(named)):
                if any(side[s] is not None and side[s] != ours for s in named[n]):
                    self.refuse(app, f"A route of apps/{app} sends requests to {n}, which is on the other side of the "
                                     f"demonstration gateway apps/{name}.")
        if values:
            self.settings(services, app_of, side)

    def bind(self, service, app, ours, source, apps, generated, folders):
        """A mounted path, which must not reach the other side's files."""
        def meets(folder):
            return source == folder or folder in source.parents or source in folder.parents
        name, demo = self.name, self.apps | {self.name}
        if service == name:
            if not any(f == source or f in source.parents for f in (apps / name, generated / name)):
                self.fault(name, f"The demonstration gateway mounts {source.name} from outside apps/{name}/ and "
                                 f".generated/caddy/{name}/.")
            return
        other = [a for a in folders if (a in demo) != ours and meets(apps / a)]
        if other or (not ours and meets(generated / name)) or (ours and meets(generated) and not meets(generated / name)):
            self.fault(app, f"The service {service} mounts {source.name}, which belongs to the other side of the "
                            f"demonstration gateway apps/{name}.")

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


def main(argv):
    if len(argv) != 3 or argv[1] != "--verify":
        raise SystemExit("usage: demogateway.py --verify ROOT < config.json")
    root = Path(argv[2]).resolve()
    split = Split(root)
    if split.name:
        config = json.load(sys.stdin)
        owner = {}
        for f in sorted((root / "apps").glob("*/*.y*ml"), key=lambda f: f.name != "docker-compose.yml"):
            for s in config.get("services") or {}:
                if s not in NEUTRAL and re.search(rf"(?m)^  [\"']?{re.escape(s)}[\"']?:", f.read_text(errors="replace")):
                    owner.setdefault(s, f.parent.name)
        split.stack(config, owner, values=False)
    faults = [f"{app}: {why}" for app, why in split.refusals + split.faults] + ([split.problem] if split.problem else [])
    for f in faults:
        print(f"demogateway: {f}", file=sys.stderr)
    if not faults and split.name:
        print(f"demogateway: OK, apps/{split.name} and {len(split.apps)} app(s) stand apart from the standard gateway")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
