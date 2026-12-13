#!/usr/bin/env python3
"""export-server-shape.py SRC DEST: copy the SHAPE of a server repo for the
renderer and the deploy checks to be tested against (docker/tests/
test-server-shapes.sh), with its names made generic.

It keeps what the renderer and the deploy checks read: the root
docker-compose.yml include list, each enabled app's docker-compose.yml, its
Caddy snippets and its .env.example, a gateway's signing-keys.pub (as a
dummy line), and .scaffold-server.yml. It drops everything else, every
comment that is not a scaffold marker, and every value that names the
deployment:

- apps other than auth and ntfy become app01, app02, …, and a second
  gateway auth-alt1, …; the names are replaced wherever they appear;
- every image becomes registry.example/<app>:1;
- every host name becomes hostN.example.org, and every email address
  person@example.org;
- every ${VARIABLE} and every environment and .env.example key becomes
  VAR_N, and every value x.

Set ESTATE_TERMS_FILE to the private shape scrub list. Run from the
repository root against a fresh export, then review the result before committing it.
"""
import os
import re
import shutil
import sys

KEEP_APPS = {"auth", "ntfy"}
HOST_RE = re.compile(r"(?<![A-Za-z0-9.@-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:org|au|com|net|io|dev|app|uk|nz)(?![A-Za-z0-9-])")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
IMAGE_RE = re.compile(r"^(\s*image:\s*).*$", re.M)
VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")
CADDY_VAR_RE = re.compile(r"\{\$([A-Za-z_][A-Za-z0-9_]*)")
# Words that name a deployment, its people or its apps, wherever they stand
# as a word of their own (between characters that are not letters or digits).
def word_pattern():
    path = os.environ.get("ESTATE_TERMS_FILE")
    if not path:
        sys.exit("export-server-shape: set ESTATE_TERMS_FILE to the private shape scrub list")
    try:
        with open(path, encoding="utf-8") as source:
            words = [line.strip() for line in source if line.strip() and not line.lstrip().startswith("#")]
    except (OSError, UnicodeError):
        sys.exit("export-server-shape: cannot read the private shape scrub list")
    if not words:
        sys.exit("export-server-shape: the private shape scrub list is empty")
    return re.compile(r"(?<![A-Za-z0-9])(" + "|".join(sorted(map(re.escape, words), key=len, reverse=True))
                      + r")(?![A-Za-z0-9])", re.IGNORECASE)


class Namer:
    def __init__(self, apps, words):
        self.apps = {}
        self.word_re = words
        n = alt = 0
        for a in sorted(apps):
            if a in KEEP_APPS:
                continue
            if a.startswith("auth-"):
                alt += 1
                self.apps[a] = f"auth-alt{alt}"
            else:
                n += 1
                self.apps[a] = f"app{n:02d}"
        self.hosts, self.vars = {}, {}
        alts = sorted(self.apps, key=len, reverse=True)
        self.app_re = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(a) for a in alts) + r")(?![A-Za-z0-9])") \
            if alts else None

    def host(self, m):
        h = m.group(0)
        if h == "example.org" or h.endswith(".example.org"):
            return h
        self.hosts.setdefault(h, f"host{len(self.hosts) + 1}.example.org")
        return self.hosts[h]

    def var(self, name):
        self.vars.setdefault(name, f"VAR_{len(self.vars) + 1}")
        return self.vars[name]

    COMMON = {"admin", "api", "static", "assets", "healthz", "health", "login", "logout", "auth", "verify", "srv",
              "www", "data", "favicon.ico", "robots.txt", "manifest.webmanifest", "sw.js", "check", "members", "cards"}

    def paths(self, s):
        """Path segments in a snippet say what an app does; keep the shape."""
        self.segs = getattr(self, "segs", {})

        def seg(m):
            w = m.group(1)
            if w in self.COMMON or w.startswith(("app", "w", "p")) and w[1:].isdigit():
                return "/" + w
            self.segs.setdefault(w, f"p{len(self.segs) + 1}")
            return "/" + self.segs[w]
        return re.sub(r"/([A-Za-z][A-Za-z0-9_.-]{2,})", seg, s)

    def text(self, s):
        s = EMAIL_RE.sub("person@example.org", s)
        s = HOST_RE.sub(self.host, s)
        s = CADDY_VAR_RE.sub(lambda m: "{$" + self.var(m.group(1)), s)
        if self.app_re:
            s = self.app_re.sub(lambda m: self.apps[m.group(1)], s)
        self.words = getattr(self, "words", {})

        def word(m):
            w = m.group(1).lower()
            self.words.setdefault(w, f"w{len(self.words) + 1}")
            return self.words[w]
        return self.word_re.sub(word, s)


def strip_comments(s, yaml):
    out = []
    for line in s.splitlines():
        t = line.strip()
        if t.startswith("#"):
            if t.startswith("# scaffold-") or t.startswith("#scaffold-"):
                # Labels and reasons are prose: keep the marker's shape only.
                line = re.sub(r'"[^"]*"', '"Label"', line)
                if "open-path" in line:
                    line = re.sub(r"(\s--\s+[^:]*:\s*).*$", r"\1why", line)
                else:
                    line = re.sub(r"(\s--\s).*$", r"\1why", line)
                out.append(line)
            continue
        if not yaml and re.match(r"^\s*(respond|error)\b", line):
            line = re.sub(r'"[^"]*"', '"text"', line)
        if yaml:
            line = re.sub(r"\s+#\s.*$", "", line)
        out.append(line)
    return "\n".join(out) + "\n"


def compose(s, namer, app):
    s = strip_comments(s, True)
    s = IMAGE_RE.sub(lambda m: f"{m.group(1)}registry.example/{namer.apps.get(app, app)}:1", s)
    s = VAR_RE.sub(lambda m: "${" + namer.var(m.group(1)), s)
    # environment entries: "- KEY=value" and "KEY: value" under environment.
    lines, in_env, env_indent = [], False, 0
    for line in s.splitlines():
        indent = len(line) - len(line.lstrip(" "))
        t = line.strip()
        if in_env and t and indent <= env_indent:
            in_env = False
        if re.match(r"^environment:\s*$", t):
            in_env, env_indent = True, indent
            lines.append(line)
            continue
        if in_env and t:
            m = re.match(r"^(-\s*)([A-Za-z_][A-Za-z0-9_]*)(=.*)?$", t)
            if m:
                lines.append(" " * indent + f"{m.group(1)}{namer.var(m.group(2))}=x")
                continue
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):", t)
            if m:
                lines.append(" " * indent + f"{namer.var(m.group(1))}: x")
                continue
        lines.append(line)
    return namer.text("\n".join(lines) + "\n")


def env_example(s, namer):
    out = []
    for line in s.splitlines():
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=", line)
        if m:
            out.append(f"{namer.var(m.group(1))}=x")
    return "\n".join(out) + "\n"


def link_identical_files(shapes):
    """In a server-shapes folder, turn each file that repeats an earlier one
    (in sorted order) into a relative symlink to it. test-server-shapes.sh
    copies with cp -RL, so a shape is still a plain tree when it is rendered."""
    if os.path.basename(shapes) != "server-shapes":
        return
    import hashlib
    first = {}
    for d, dirs, files in os.walk(shapes):
        dirs.sort()
        for f in sorted(files):
            path = os.path.join(d, f)
            if os.path.islink(path):
                continue
            with open(path, "rb") as fh:
                key = hashlib.sha256(fh.read()).hexdigest()
            if key not in first:
                first[key] = path
                continue
            os.remove(path)
            os.symlink(os.path.relpath(first[key], d), path)


def main(src, dest, words):
    root_compose = open(os.path.join(src, "docker-compose.yml"), encoding="utf-8").read()
    apps = re.findall(r"(?m)^\s*-\s+apps/([^/]+)/docker-compose\.yml\s*$", root_compose)
    namer = Namer(apps, words)
    if os.path.exists(dest):
        shutil.rmtree(dest)
    os.makedirs(os.path.join(dest, "apps"))
    with open(os.path.join(dest, "docker-compose.yml"), "w") as f:
        f.write(namer.text(strip_comments(root_compose, True)))
    cfg = os.path.join(src, ".scaffold-server.yml")
    if os.path.isfile(cfg):
        keep = [l for l in strip_comments(open(cfg).read(), True).splitlines()
                if re.match(r"^(egress_enforced|app_uids|egress_subnet_pool|app_uid_base):", l)]
        with open(os.path.join(dest, ".scaffold-server.yml"), "w") as f:
            f.write("\n".join(keep) + ("\n" if keep else ""))
    for app in apps:
        new = namer.apps.get(app, app)
        sd, dd = os.path.join(src, "apps", app), os.path.join(dest, "apps", new)
        os.makedirs(dd)
        for name in sorted(os.listdir(sd)):
            p = os.path.join(sd, name)
            if not os.path.isfile(p):
                continue
            out = f"{new}.caddy" if name.endswith(".caddy") else name
            if name.endswith(".caddy") and os.path.exists(os.path.join(dd, out)):
                out = f"{new}-{len(os.listdir(dd))}.caddy"
            if name == "docker-compose.yml" or name.endswith((".yml", ".yaml")) and name != "sites.yaml":
                body = compose(open(p, encoding="utf-8").read(), namer, app)
            elif name.endswith(".caddy"):
                body = namer.paths(namer.text(strip_comments(open(p, encoding="utf-8").read(), False)))
            elif name == ".env.example":
                body = env_example(open(p, encoding="utf-8").read(), namer)
            elif name == "signing-keys.pub":
                body = "k1 ed25519 AAAAexampleexampleexampleexampleexampleexampleexam\n"
            else:
                continue
            with open(os.path.join(dd, out), "w") as f:
                f.write(body)
    print(f"exported {len(apps)} apps to {dest}")
    link_identical_files(os.path.dirname(os.path.abspath(dest)))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: export-server-shape.py SRC DEST")
    main(sys.argv[1], sys.argv[2], word_pattern())
