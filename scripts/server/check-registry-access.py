#!/usr/bin/env python3
"""check-registry-access.py — confirm a server will be able to pull every image it runs.

Usage: check-registry-access.py [--no-decrypt] [REPO]

provision.sh and restore.sh run this at preflight, before anything touches
the box, because a server that cannot pull a private image fails at its
first deploy, long after bootstrap and the site play.

It reads REPO/docker-compose.yml (REPO defaults to the current directory),
follows its include: entries, and lists every image the stack names. Each
image's manifest is then read from its registry without a login. An image
that cannot be read that way is private (or misnamed), and the server pulls
it with the login in secrets/registry/<registry host>.env.sops, which the
deploy writes into root's Docker configuration (docs/13, "Registry logins").
When that login is in the repo, this script decrypts it with sops (the owner
or recovery key in SOPS_AGE_KEY_FILE) and reads the image with it, so a
token that has expired or cannot read the package is found now. With
--no-decrypt (a dry run) it checks only that the login file exists.

Only the manifest is read, never an image, and nothing is written. A token
is held in memory only: never printed, never on a command line, and sent
only to the registry's own host (or, for Docker Hub, auth.docker.io).

Output: one tab-separated line per image, then the exit status:
  OK<TAB><image><TAB><how>
  FAIL<TAB><image><TAB><what is missing and what to add>
  WARN<TAB><image><TAB><why it could not be checked>
  0 when no line is FAIL, 1 when one is, 2 when the compose files cannot be read.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    import yaml
except ImportError:  # pragma: no cover - restore.sh and provision.sh need PyYAML anyway
    yaml = None

ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])
DOCKER_HUB = {"docker.io", "index.docker.io", "registry-1.docker.io"}
# Where each registry's API answers, and the only hosts a login may be sent to.
API_HOST = {"docker.io": "registry-1.docker.io"}
AUTH_HOSTS = {"registry-1.docker.io": {"registry-1.docker.io", "auth.docker.io"}}
LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
HOST = re.compile(rf"^{LABEL}(?:\.{LABEL})+$")
TIMEOUT = 20


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: urllib would carry the Authorization
    header to wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(NoRedirect)


def http(url: str, headers: dict[str, str], method: str = "GET") -> tuple[int, dict[str, str], bytes]:
    """(status, headers with lower-case names, body). Network failures raise OSError."""
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(1 << 20)
    except urllib.error.HTTPError as e:
        hdrs = {k.lower(): v for k, v in (e.headers or {}).items()}
        return e.code, hdrs, b""


def parse_image(ref: str) -> tuple[str, str, str]:
    """(registry host, repository, tag or digest) for an image reference."""
    name, _, digest = ref.partition("@")
    tag = "latest"
    slash, colon = name.rfind("/"), name.rfind(":")
    if colon > slash:
        name, tag = name[:colon], name[colon + 1:]
    first = name.split("/", 1)[0]
    if "/" in name and ("." in first or ":" in first or first == "localhost"):
        host, repo = first, name[len(first) + 1:]
    else:
        host, repo = "docker.io", name if "/" in name else f"library/{name}"
    if host in DOCKER_HUB:
        host = "docker.io"
    return host, repo, digest or tag


def _challenge(header: str) -> dict[str, str] | None:
    """The parameters of a Bearer challenge, or None."""
    if not header.lower().startswith("bearer "):
        return None
    return dict(re.findall(r'(\w+)="([^"]*)"', header[7:]))


def probe(host: str, repo: str, reference: str, login: tuple[str, str] | None = None) -> str:
    """'ok', 'denied', or 'error: <why>'. With a login, the login is sent
    only to the registry's own token service."""
    api = API_HOST.get(host, host)
    url = f"https://{api}/v2/{repo}/manifests/{urllib.parse.quote(reference, safe=':')}"
    try:
        status, headers, _ = http(url, {"Accept": ACCEPT}, "HEAD")
        if status == 200:
            return "ok"
        if status != 401:
            return "denied" if status in (403, 404) else f"error: the registry answered HTTP {status}"
        chal = _challenge(headers.get("www-authenticate", ""))
        if chal is None or "realm" not in chal:
            return "error: the registry asked for a login in a form this check does not know"
        realm = urllib.parse.urlsplit(chal["realm"])
        if realm.scheme != "https":
            return "error: the registry's token service is not https"
        if login is not None and realm.hostname not in AUTH_HOSTS.get(api, {api}):
            return f"error: the registry sends logins to {realm.hostname}, which is not its own host, so the login was not sent"
        query = {"scope": f"repository:{repo}:pull"}
        if "service" in chal:
            query["service"] = chal["service"]
        sep = "&" if realm.query else "?"
        token_url = chal["realm"] + sep + urllib.parse.urlencode(query)
        th = {}
        if login is not None:
            th["Authorization"] = "Basic " + base64.b64encode(f"{login[0]}:{login[1]}".encode()).decode()
        status, _, body = http(token_url, th)
        if status in (401, 403):
            return "denied"
        if status != 200:
            return f"error: the registry's token service answered HTTP {status}"
        try:
            doc = json.loads(body)
            token = doc.get("token") or doc.get("access_token")
        except ValueError:
            token = None
        if not token:
            return "error: the registry's token service returned no token"
        status, _, _ = http(url, {"Accept": ACCEPT, "Authorization": f"Bearer {token}"}, "HEAD")
        if status == 200:
            return "ok"
        return "denied" if status in (401, 403, 404) else f"error: the registry answered HTTP {status}"
    except OSError as e:
        return f"error: could not reach {api} ({getattr(e, 'reason', e)})"


def _include_paths(entry) -> list[str]:
    if isinstance(entry, str):
        return [entry]
    if isinstance(entry, dict):
        p = entry.get("path")
        if isinstance(p, str):
            return [p]
        if isinstance(p, list):
            return [x for x in p if isinstance(x, str)]
    return []


def compose_images(path: str, seen: set[str] | None = None) -> list[str]:
    """Every image named by a compose file and the files it includes."""
    seen = set() if seen is None else seen
    real = os.path.realpath(path)
    if real in seen:
        return []
    seen.add(real)
    with open(path, encoding="utf-8") as f:
        doc = yaml.safe_load(f) or {}
    if not isinstance(doc, dict):
        return []
    images = []
    base = os.path.dirname(path)
    for entry in doc.get("include") or []:
        for p in _include_paths(entry):
            images += compose_images(os.path.join(base, p), seen)
    for svc in (doc.get("services") or {}).values():
        if isinstance(svc, dict) and isinstance(svc.get("image"), str):
            images.append(svc["image"].strip())
    return images


def read_login(path: str) -> tuple[str, str] | None:
    """USERNAME and TOKEN from a SOPS login file, or None. sops' own error
    output is discarded, because it can quote file content."""
    try:
        out = subprocess.run(
            ["sops", "--decrypt", "--input-type", "dotenv", "--output-type", "dotenv", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    vals = {}
    for line in out.stdout.decode("utf-8", "replace").splitlines():
        k, sep, v = line.partition("=")
        if sep and k in ("USERNAME", "TOKEN"):
            vals[k] = v
    if vals.get("USERNAME") and vals.get("TOKEN"):
        return vals["USERNAME"], vals["TOKEN"]
    return None


def login_file(repo: str, host: str) -> str | None:
    names = sorted(DOCKER_HUB) if host == "docker.io" else [host]
    for n in names:
        p = os.path.join(repo, "secrets", "registry", f"{n}.env.sops")
        if os.path.isfile(p):
            return p
    return None


def add_hint(host: str) -> str:
    return (f"Add a read-only login for {host}: printf '%s' <account> | bash scripts/set-app-secret.sh --registry {host} USERNAME, "
            f"then the token with: bash scripts/set-app-secret.sh --prompt --registry {host} TOKEN, "
            f"commit secrets/registry/{host}.env.sops and push (scaffold/docs/13-secrets.md, 'Registry logins')")


def check(repo: str, decrypt: bool) -> tuple[list[tuple[str, str, str]], int]:
    compose = os.path.join(repo, "docker-compose.yml")
    lines: list[tuple[str, str, str]] = []
    try:
        images = compose_images(compose)
    except (OSError, ValueError, yaml.YAMLError) as e:
        return [("FAIL", compose, f"could not read the compose files ({e})")], 2
    logins: dict[str, tuple[str, str] | None] = {}
    for image in sorted(set(images)):
        if "$" in image:
            lines.append(("WARN", image, "names a variable, so this check cannot tell which image it is"))
            continue
        host, repo_name, ref = parse_image(image)
        anon = probe(host, repo_name, ref)
        if anon == "ok":
            lines.append(("OK", image, "public"))
            continue
        if anon.startswith("error"):
            lines.append(("WARN", image, f"could not be checked: {anon[7:]}"))
            continue
        lf = login_file(repo, host)
        if lf is None:
            lines.append(("FAIL", image, f"cannot be read without a login (a private image, or a name or digest that does not exist), "
                                         f"and the repo holds no login for {host}. {add_hint(host)}"))
            continue
        rel = os.path.relpath(lf, repo)
        if not decrypt:
            lines.append(("OK", image, f"private; {rel} is present (not tried in a dry run)"))
            continue
        if lf not in logins:
            logins[lf] = read_login(lf)
        login = logins[lf]
        if login is None:
            lines.append(("FAIL", image, f"{rel} could not be decrypted, or does not set both USERNAME and TOKEN. "
                                         f"Check that the owner or recovery key is in SOPS_AGE_KEY_FILE. {add_hint(host)}"))
            continue
        result = probe(host, repo_name, ref, login)
        if result == "ok":
            lines.append(("OK", image, f"private; the login in {rel} can read it"))
        elif result == "denied":
            lines.append(("FAIL", image, f"the login in {rel} cannot read it: the token may have expired, or it may not have "
                                         f"read access to this package. Make a new read-only token and set it with: "
                                         f"bash scripts/set-app-secret.sh --prompt --registry {host} TOKEN"))
        else:
            lines.append(("WARN", image, f"the login in {rel} could not be tried: {result[7:]}"))
    failed = any(kind == "FAIL" for kind, _, _ in lines)
    return lines, 1 if failed else 0


def main(argv: list[str]) -> int:
    args = [a for a in argv if a != "--no-decrypt"]
    if len(args) > 1 or any(a.startswith("-") for a in args):
        print(__doc__.split("\n\n", 2)[1], file=sys.stderr)
        return 2
    if yaml is None:
        print("FAIL\tdocker-compose.yml\tPyYAML is not installed (pip install pyyaml)")
        return 2
    lines, rc = check(args[0] if args else ".", "--no-decrypt" not in argv)
    for kind, image, why in lines:
        print(f"{kind}\t{image}\t{why}")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
