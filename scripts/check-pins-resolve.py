#!/usr/bin/env python3
"""Fail when a pinned commit, tag, image digest or URL no longer resolves.

    python3 scripts/check-pins-resolve.py [--root DIR] [--allow FILE] [--strict]

Scans a repository tree for pins and resolves each one:

  * GitHub Actions `uses: owner/repo@<sha or tag>`
  * pinned images in Compose, Dockerfile FROM and syntax lines, shell assignments,
    workflow steps and named image constants in Go, Python and Ansible
  * `git checkout <40-hex sha>` (the repository is the nearest github.com/o/r
    named at or above that line in the same file)
  * the gateway suite commit in .scaffold-server.yml
  * submodule gitlinks (`git ls-tree`, with the URL from .gitmodules)
  * go.mod requires on github.com/backbar-dev/* and github.com/uppertoe/*
  * raw.githubusercontent.com URLs and github.com blob/tree/releases/tag URLs

Each dangling pin is printed as `file:line: <pin> does not resolve (<reason>)`
and the exit status is 1. A network error (timeout, rate limit, registry
outage) is a warning and exits 0 unless --strict is given. Python standard
library only; GitHub lookups use `gh api` when gh is installed, otherwise
api.github.com directly (GITHUB_TOKEN is used if set).

--allow FILE lists known exceptions, one per line: a glob pattern, whitespace,
then the reason. The pattern is matched against the pin text and against
`file:pin`. Blank lines and lines starting with # are ignored. A line with no
reason is an error.
"""
import argparse
import concurrent.futures
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

TIMEOUT = 30          # seconds, for each network call
MAX_BYTES = 2_000_000  # larger files are not scanned
SKIP_DIRS = {".git", "node_modules", "vendor", "__pycache__"}
OK, DANGLING, ERROR = "ok", "dangling", "error"

HEX40 = r"[0-9a-f]{40}"
RE_USES = re.compile(r"""\buses:\s*['"]?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/[^@\s'"]*)?@([A-Za-z0-9_./-]+)""")
RE_IMAGE = re.compile(r"""(?:(?:^|[\s{,])image:\s*|^\s*FROM\s+(?:--\S+\s+)*)['"]?([A-Za-z0-9_.:/-]+@sha256:[0-9a-f]{64})""")
RE_CHECKOUT = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?checkout\s+(?:-\S+\s+)*(" + HEX40 + r")\b")
RE_GH_REPO = re.compile(r"github\.com[/:]([A-Za-z0-9_.-]+)/([A-Za-z0-9_-][A-Za-z0-9_.-]*?)(?:\.git)?(?=[/\s'\"#)]|$)")
RE_GOREQ = re.compile(r"^\s*(?:require\s+)?(github\.com/(?:backbar-dev|uppertoe)/[A-Za-z0-9_.-]+)(/v\d+)?\s+(v[0-9][^\s]*)")
RE_URL = re.compile(r"""https://(?:raw\.githubusercontent\.com/[^\s'"<>)\]`]+|github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:blob|tree|releases/tag)/[^\s'"<>)\]`]+)""")
RE_PSEUDO = re.compile(r"-([0-9a-f]{12})$")


# In scripts and workflows accept only a complete literal. For example,
# do not turn $REGISTRY/app@sha256:... into a lookup of Docker Hub's app.
IMAGE_LITERAL = (r"(?:[a-z0-9][a-z0-9.-]*:[0-9]+/)?"
                 r"[a-z0-9][a-z0-9_.-]*(?:/[a-z0-9][a-z0-9_.-]*)*"
                 r"(?::[A-Za-z0-9_.-]+)?@sha256:[0-9a-f]{64}")
RE_ASSIGN = re.compile(r"""^\s*(?:(?:export|readonly)\s+)?[A-Za-z_]\w*=(['"]?)(\S+?)\1(?:\s+#.*|\s*)$""")
RE_DEFAULT = re.compile(r"\$\{[A-Za-z_]\w*:-([^}]+)\}")
RE_IMAGE_CONSTANT = re.compile(
    r"""^\s*(?:const\s+)?[A-Za-z_]\w*(?:_IMAGE|Image)\s*=\s*(['"])(""" + IMAGE_LITERAL + r""")\1\s*$""")
RE_ANSIBLE_IMAGE = re.compile(
    r"""^\s*[A-Za-z_]\w*_image:\s*(['"]?)(""" + IMAGE_LITERAL + r""")\1(?:\s+#.*|\s*)$""")
RE_DIRECTIVE = re.compile(r"^\s*#\s*(?:syntax|escape|check)\s*=", re.I)
RE_SYNTAX = re.compile(r"^\s*#\s*(?i:syntax)\s*=\s*(" + IMAGE_LITERAL + r")\s*$")
RE_WORKFLOW_IMAGE = re.compile(
    r"(?:^|\s)(?:(?:[A-Za-z_]\w*|--[a-zA-Z0-9_-]+)=)?"
    r"""(['"]?)(""" + IMAGE_LITERAL + r""")\1(?=\s|$)""")


def image_literals(rel, line):
    """Pinned script assignments, named image constants and workflow words."""
    if "@sha256:" not in line:
        return
    if rel.endswith((".sh", ".bash")):
        assignment = RE_ASSIGN.match(line)
        if assignment:
            value = assignment[2]
            default = RE_DEFAULT.fullmatch(value)
            if default and assignment[1] != "'":
                value = default[1]
            if re.fullmatch(IMAGE_LITERAL, value):
                yield value
    elif rel.endswith((".py", ".go")):
        constant = RE_IMAGE_CONSTANT.match(line)
        if constant:
            yield constant[2]
    elif rel.startswith("ansible/") and rel.endswith((".yml", ".yaml")):
        setting = RE_ANSIBLE_IMAGE.match(line)
        if setting:
            yield setting[2]
    elif rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml")):
        if not line.lstrip().startswith("#"):
            for m in RE_WORKFLOW_IMAGE.finditer(re.split(r"\s#", line, maxsplit=1)[0]):
                yield m[2]


def placeholder(value):
    """Obvious stand-ins (SCAFFOLD_COMMIT, a digest of one repeated character) are not pins."""
    v = value.split("sha256:")[-1]
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", v) and len(set(v)) <= 2:
        return True
    return bool(re.fullmatch(r"[A-Z][A-Z0-9_]+", value))


class Pin:
    def __init__(self, kind, file, line, text, key):
        self.kind, self.file, self.line, self.text, self.key = kind, file, line, text, key

    def __repr__(self):
        return f"Pin({self.kind},{self.file}:{self.line},{self.text})"


# ---------------------------------------------------------------- extraction

def tracked_files(root):
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, timeout=60, check=True).stdout
        names = [n for n in out.decode("utf-8", "replace").split("\0") if n]
        if names:
            return [n for n in names if os.path.isfile(os.path.join(root, n))]
    except (OSError, subprocess.SubprocessError):
        pass
    found = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            found.append(os.path.relpath(os.path.join(d, f), root))
    return found


def read_text(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", "replace")


def clean_url(u):
    return u.rstrip(".,;:\"'")


def gateway_pins(rel, text):
    """Match server-ci.yml, including the default for servers created before the move."""
    legacy = "uppertoe/vps-scaffold-auth"  # retired-term-ok: server-ci.yml default
    selected = re.search(r"^gateway_repo:[ \t]*([^\s#]+)", text, re.M)
    repo = selected.group(1).strip("'\"") if selected else legacy
    if repo not in (legacy, "backbar-dev/interlock"):
        return  # check-server-files.sh rejects an unsupported repository.
    for n, line in enumerate(text.splitlines(), 1):
        match = re.match(r"gateway_ref:\s*['\"]?(" + HEX40 + r")['\"]?\s*(?:#.*)?$", line)
        if match:
            sha = match.group(1)
            yield Pin("ref", rel, n, f"{repo}@{sha}", ("ref", *repo.split("/"), sha))


def extract_text(rel, text):
    pins = []
    if os.path.basename(rel) == ".scaffold-server.yml":
        pins.extend(gateway_pins(rel, text))
    last_repo = None  # (owner, repo) most recently named in this file
    directives = os.path.basename(rel).startswith("Dockerfile")
    is_gomod = os.path.basename(rel) == "go.mod"
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        for m in RE_GH_REPO.finditer(line):
            last_repo = (m.group(1), m.group(2))
        if is_gomod:
            m = RE_GOREQ.match(line)
            if m and not stripped.startswith("module"):
                parts = m.group(1).split("/")
                ver = m.group(3)
                p = RE_PSEUDO.search(ver)
                ref = p.group(1) if p else ver.split("+")[0]
                pins.append(Pin("ref", rel, n, f"{m.group(1)}@{ver}", ("ref", parts[1], parts[2], ref)))
            continue
        for m in RE_USES.finditer(line):
            repo, ref = m.group(1), m.group(2)
            if repo.startswith(("./", ".")) or ref.startswith("$") or placeholder(ref) or placeholder(repo.split("/")[0]):
                continue
            o, r = repo.split("/", 1)
            pins.append(Pin("ref", rel, n, f"{repo}@{ref}", ("ref", o, r, ref)))
        images = dict.fromkeys(m[1] for m in RE_IMAGE.finditer(line))
        if directives:
            # A comment, blank line or instruction ends Docker's directive block.
            directives = bool(RE_DIRECTIVE.match(line))
            syntax = RE_SYNTAX.match(line)
            if syntax:
                images[syntax[1]] = None
        images.update(dict.fromkeys(image_literals(rel, line)))
        for image in images:
            if not placeholder(image):
                pins.append(Pin("image", rel, n, image, ("image", image)))
        for m in RE_CHECKOUT.finditer(line):
            sha = m.group(1)
            if last_repo and not placeholder(sha):
                pins.append(Pin("ref", rel, n, f"{last_repo[0]}/{last_repo[1]}@{sha}", ("ref", last_repo[0], last_repo[1], sha)))
        for m in RE_URL.finditer(line):
            # Go callers can construct a raw file URL from a repository
            # prefix and a revision. The prefix alone is never fetched.
            if (rel.endswith(".go") and line[:m.start()].endswith('"')
                    and re.match(r'"\s*\+', line[m.end():])
                    and re.fullmatch(r"https://raw\.githubusercontent\.com/[\w.-]+/[\w.-]+/", m[0])):
                continue
            url = clean_url(m.group(0))
            if re.search(r"[${}<>*]|%7B", url):
                continue
            pins.append(Pin("url", rel, n, url, ("url", url)))
    return pins


def extract_gitlinks(root):
    pins = []
    try:
        tree = subprocess.run(["git", "-C", root, "ls-tree", "-r", "HEAD"], capture_output=True, timeout=60, check=True).stdout.decode()
    except (OSError, subprocess.SubprocessError):
        return pins
    links = {}
    for row in tree.splitlines():
        meta, _, path = row.partition("\t")
        f = meta.split()
        if len(f) == 3 and f[0] == "160000":
            links[path] = f[2]
    if not links:
        return pins
    urls, lines = {}, {}
    gm = os.path.join(root, ".gitmodules")
    try:
        cfg = subprocess.run(["git", "config", "-f", gm, "--get-regexp", r"^submodule\..*\.(path|url)$"],
                             capture_output=True, timeout=60).stdout.decode()
    except (OSError, subprocess.SubprocessError):
        cfg = ""
    names = {}
    for row in cfg.splitlines():
        k, _, v = row.partition(" ")
        name, _, attr = k[len("submodule."):].rpartition(".")
        names.setdefault(name, {})[attr] = v
    for d in names.values():
        if "path" in d and "url" in d:
            urls[d["path"]] = d["url"]
    gm_text = read_text(gm) or ""
    for i, l in enumerate(gm_text.splitlines(), 1):
        m = re.match(r"\s*path\s*=\s*(\S+)", l)
        if m:
            lines[m.group(1)] = i
    for path, sha in links.items():
        m = RE_GH_REPO.search(urls.get(path, ""))
        if m:
            pins.append(Pin("ref", ".gitmodules", lines.get(path, 1), f"{path}@{sha}", ("ref", m.group(1), m.group(2), sha)))
    return pins


def extract(root):
    pins = []
    for rel in tracked_files(root):
        text = read_text(os.path.join(root, rel))
        if text is not None:
            pins.extend(extract_text(rel, text))
    pins.extend(extract_gitlinks(root))
    return pins


# ---------------------------------------------------------------- resolution

def http(method, url, headers=None):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "check-pins-resolve", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ConnectionError(str(getattr(e, "reason", e)))


def resolve_ref(owner, repo, ref):
    """A commit, tag or branch on GitHub: the commits API accepts all three."""
    path = f"repos/{owner}/{repo}/commits/{ref}"
    if shutil.which("gh"):
        try:
            p = subprocess.run(["gh", "api", path, "--jq", ".sha"], capture_output=True, timeout=60, text=True)
        except subprocess.TimeoutExpired:
            return ERROR, "timed out"
        if p.returncode == 0:
            return OK, ""
        err = p.stderr.strip()
        if "HTTP 404" in err or "HTTP 422" in err:
            return DANGLING, f"{owner}/{repo} has no {ref}"
        return ERROR, err.splitlines()[0] if err else "gh api failed"
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    try:
        status, _ = http("GET", "https://api.github.com/" + path, headers)
    except ConnectionError as e:
        return ERROR, str(e)
    if status == 200:
        return OK, ""
    if status in (404, 422):
        return DANGLING, f"{owner}/{repo} has no {ref} (HTTP {status})"
    return ERROR, f"HTTP {status}"


def split_image(ref):
    name, _, digest = ref.partition("@")
    name = re.sub(r":[^/:]+$", "", name)  # drop a tag
    parts = name.split("/", 1)
    if len(parts) == 2 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        registry, repo = parts
    else:
        registry, repo = "docker.io", name
        if "/" not in repo:
            repo = "library/" + repo
    if registry in ("docker.io", "index.docker.io"):
        registry = "registry-1.docker.io"
    return registry, repo, digest


MANIFEST_ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json", "application/vnd.docker.distribution.manifest.v2+json"])


def fetch_token(url):
    req = urllib.request.Request(url, headers={"User-Agent": "check-pins-resolve"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
        raise ConnectionError(str(getattr(e, "reason", e)))


def resolve_image(ref, public_owners=("backbar-dev",)):
    registry, repo, digest = split_image(ref)
    url = f"https://{registry}/v2/{repo}/manifests/{digest}"
    headers = {"Accept": MANIFEST_ACCEPT}
    try:
        status, hdrs = http("HEAD", url, headers)
        if status == 401:
            challenge = hdrs.get("Www-Authenticate", "")
            realm = re.search(r'realm="([^"]+)"', challenge)
            if not realm or not challenge.lower().startswith("bearer"):
                return ERROR, "registry wants credentials"
            q = []
            svc = re.search(r'service="([^"]+)"', challenge)
            if svc:
                q.append("service=" + svc.group(1))
            q.append(f"scope=repository:{repo}:pull")
            tstatus, body = fetch_token(realm.group(1) + "?" + "&".join(q))
            if tstatus == 403 or "DENIED" in json.dumps(body):
                owner = repo.split("/")[0]
                if registry == "ghcr.io" and owner in public_owners:
                    return DANGLING, f"no such public package {registry}/{repo}"
                return ERROR, "token request denied (repository missing or private)"
            if tstatus != 200:
                return ERROR, f"token request returned HTTP {tstatus}"
            token = body.get("token") or body.get("access_token")
            if not token:
                return ERROR, "no token issued"
            headers["Authorization"] = "Bearer " + token
            status, hdrs = http("HEAD", url, headers)
    except (ConnectionError, json.JSONDecodeError) as e:
        return ERROR, str(e)
    if status == 200:
        return OK, ""
    if status == 404:
        return DANGLING, f"{registry} has no {repo}@{digest[:19]}"
    return ERROR, f"HTTP {status}"


def resolve_url(url):
    try:
        status, _ = http("HEAD", url)
        if status in (405, 501):
            status, _ = http("GET", url)
    except ConnectionError as e:
        return ERROR, str(e)
    if 200 <= status < 400:
        return OK, ""
    if status in (404, 410):
        return DANGLING, f"HTTP {status}"
    return ERROR, f"HTTP {status}"


class Resolver:
    def __init__(self, public_owners=("backbar-dev",)):
        self.public_owners = tuple(public_owners)

    def check(self, key):
        kind = key[0]
        if kind == "ref":
            return resolve_ref(*key[1:])
        if kind == "image":
            return resolve_image(key[1], self.public_owners)
        return resolve_url(key[1])


# ---------------------------------------------------------------- allow list

def load_allow(path):
    rules = []
    with open(path, encoding="utf-8") as fh:
        for n, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            pat, _, reason = line.partition(" ")
            reason = reason.strip()
            if not reason:
                raise ValueError(f"{path}:{n}: allow entry '{pat}' needs a reason after the pattern")
            rules.append((pat, reason))
    return rules


def allowed(pin, rules):
    for pat, reason in rules:
        if fnmatch.fnmatch(pin.text, pat) or fnmatch.fnmatch(f"{pin.file}:{pin.text}", pat):
            return reason
    return None


# ---------------------------------------------------------------- run

def run(pins, resolver, rules=(), strict=False, out=sys.stdout, err=sys.stderr, workers=8):
    gha = os.environ.get("GITHUB_ACTIONS") == "true"
    live = [p for p in pins if not allowed(p, rules)]
    keys = sorted({p.key for p in live}, key=repr)
    results = {}

    def one(k):
        try:
            return k, resolver.check(k)
        except Exception as e:  # a resolver bug must not look like a dangling pin
            return k, (ERROR, f"{type(e).__name__}: {e}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for k, r in ex.map(one, keys):
            results[k] = r
    dangling = errors = 0
    for p in sorted(live, key=lambda p: (p.file, p.line, p.text)):
        status, reason = results[p.key]
        if status == DANGLING:
            dangling += 1
            print(f"{p.file}:{p.line}: {p.text} does not resolve ({reason})", file=out)
            if gha:
                print(f"::error file={p.file},line={p.line}::{p.text} does not resolve ({reason})", file=out)
        elif status == ERROR:
            errors += 1
            print(f"{p.file}:{p.line}: warning: {p.text} could not be checked ({reason})", file=err)
            if gha:
                print(f"::warning file={p.file},line={p.line}::{p.text} could not be checked ({reason})", file=out)
    print(f"{len(pins)} pins found, {len(keys)} distinct checked, {dangling} dangling, {errors} not checkable, "
          f"{len(pins) - len(live)} allowed.", file=out)
    if dangling or (strict and errors):
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--allow", help="file of known exceptions: pattern, whitespace, reason")
    ap.add_argument("--public-owners", default="backbar-dev",
                    help="comma-separated ghcr.io owners whose packages are public, so a token denial means the package does not exist")
    ap.add_argument("--strict", action="store_true", help="treat a network error as a failure")
    a = ap.parse_args(argv)
    try:
        rules = load_allow(a.allow) if a.allow else []
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2
    return run(extract(a.root), Resolver([o for o in a.public_owners.split(',') if o]), rules, a.strict)


if __name__ == "__main__":
    sys.exit(main())
