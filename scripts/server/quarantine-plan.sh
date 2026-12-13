#!/usr/bin/env bash
# quarantine-plan.sh — print the quarantine plan for one app (docs/22-quarantine.md).
#
#   bash scaffold/scripts/server/quarantine-plan.sh <app>
#
# It reads the server repo (the app's compose file and route snippet, the
# generated route tables, its settings example) and prints, in order, the
# exact commands that would quarantine that app: freeze deploys, freeze the
# app and preserve the evidence, stop it, take its routes out in a signed
# commit, suspend its Renovate updates, withdraw what the gateway holds for
# it, record the quarantine, and reverse it.
#
# It is a dry run and nothing more. It changes no file, runs no container
# command, reads no secret value and touches no network; a reviewed command
# that carries the plan out is to come. Run it on the laptop, from the server
# repo, and follow docs/22 beside it.
set -euo pipefail

# The server repo root: this file is installed at <server>/scaffold/scripts/server/,
# so three levels up, unless the calling shim says otherwise.
ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"

usage() {
  echo "usage: quarantine-plan.sh <app>    (an app folder under apps/)" >&2
  exit 2
}

[[ $# -eq 1 ]] || usage
app="$1"
[[ "$app" =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "quarantine-plan: '$app' is not an app name (lower-case letters, digits and hyphens)" >&2; exit 2; }
[[ -d "$ROOT_DIR/apps/$app" ]] || { echo "quarantine-plan: there is no apps/$app in $ROOT_DIR" >&2; exit 1; }
[[ "$app" != auth && "$app" != auth-* ]] || {
  echo "quarantine-plan: apps/$app is a sign-in gateway. Quarantining it takes sign-in away from every app; follow docs/11 §2 for the whole server instead." >&2
  exit 1
}
command -v python3 >/dev/null || { echo "quarantine-plan: python3 is required" >&2; exit 1; }

exec python3 -I - "$ROOT_DIR" "$app" <<'PY'
import os
import re
import sys

root, app = sys.argv[1], sys.argv[2]
appdir = os.path.join(root, "apps", app)
compose_path = os.path.join(appdir, "docker-compose.yml")
project = "deploy"  # vps-deploy sets COMPOSE_PROJECT_NAME=deploy (docs/15)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


# --- What the repo says about the app ---------------------------------------

# An app with no compose file is routes only (a redirect, a static block):
# its quarantine is the route change alone.
compose = read(compose_path) or ""

try:
    import yaml  # PyYAML, as the other server checks use
    doc = yaml.safe_load(compose) or {}
except ImportError:
    sys.exit("quarantine-plan: PyYAML is required (python3 -m pip install pyyaml)")
except yaml.YAMLError as e:
    sys.exit(f"quarantine-plan: apps/{app}/docker-compose.yml is not valid YAML: {e}")

services = doc.get("services") or {}

# A service with neither an image nor a build only adds to a service another
# file defines, such as Caddy's mounts. That container is shared, so the plan
# never pauses or kills it; the quarantine commit drops the additions.
containers, images, shared = [], [], []
for name, svc in services.items():
    svc = svc or {}
    if not svc.get("image") and not svc.get("build"):
        shared.append(name)
        continue
    containers.append(svc.get("container_name") or f"{project}-{name}-1")
    images.append((name, str(svc.get("image") or "(built on the server)")))

volumes = []
for name, vol in (doc.get("volumes") or {}).items():
    vol = vol or {}
    if vol.get("external"):
        volumes.append((name, vol.get("name") or name, "external"))
    else:
        volumes.append((name, vol.get("name") or f"{project}_{name}", ""))

snippets = sorted(f for f in os.listdir(appdir) if f.endswith(".caddy"))
hosts = []
for s in snippets:
    for line in (read(os.path.join(appdir, s)) or "").splitlines():
        if line and not line[0].isspace() and not line.startswith(("#", "(")) and line.rstrip().endswith("{"):
            hosts.append(line.rstrip()[:-1].strip())


if not containers and not snippets:
    sys.exit(f"quarantine-plan: apps/{app} runs no container of its own and has no route snippet, so there is nothing to quarantine")


def tsv_rows(name, col0):
    rows = []
    for line in (read(os.path.join(root, ".generated", "caddy", name)) or "").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        cols = line.split("\t")
        if cols[0] == col0:
            rows.append(cols)
    return rows


member_groups = [r[1] for r in tsv_rows("member-readers.tsv", app) if len(r) > 1]
roles = sorted({r[1] for r in tsv_rows("app-roles.tsv", app) if len(r) > 1})

setting_names = []
for line in (read(os.path.join(appdir, ".env.example")) or "").splitlines():
    m = re.match(r"\s*#?\s*([A-Z][A-Z0-9_]*)=", line)
    if m and m.group(1) not in setting_names:
        setting_names.append(m.group(1))

# A SOPS dotenv file keeps each setting's name in clear and only its value
# encrypted, so the names can be listed without decrypting anything.
for line in (read(os.path.join(root, "secrets", "apps", app, ".env.sops")) or "").splitlines():
    m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=", line)
    if m and not m.group(1).startswith("sops_") and m.group(1) not in setting_names:
        setting_names.append(m.group(1))

include_line = f"  - apps/{app}/docker-compose.yml"
top_compose = read(os.path.join(root, "docker-compose.yml")) or ""
included = any(l.rstrip() == include_line for l in top_compose.splitlines())
has_hook = os.path.exists(os.path.join(appdir, "deploy.sh"))
sops_dir = os.path.isdir(os.path.join(root, "secrets", "apps", app))
renovate = next((f for f in ("renovate.json5", "renovate.json", ".github/renovate.json5")
                 if os.path.exists(os.path.join(root, f))), None)
token_setting = "MEMBER_READER_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", app.upper())
evidence = f"/var/lib/vps-quarantine/{app}/$STAMP"

# --- The plan ----------------------------------------------------------------

out = []
p = out.append


def step(n, title):
    p("")
    p(f"{n}. {title}")
    p("-" * (len(str(n)) + 2 + len(title)))


p(f"Quarantine plan for apps/{app} (docs/22-quarantine.md)")
p("")
p("This is a dry run. Nothing has been changed. The commands below are run by a")
p("person, in this order, each one recorded in the incident log (docs/11 §1).")
p("Commands marked [box] run on the server through the admin alias; commands")
p("marked [laptop] run in the server repo on the laptop.")
p("")
p("What the repository says about the app:")
p(f"  containers:     {', '.join(containers) or 'none (routes only)'}")
for svc, img in images:
    p(f"  image ({svc}):  {img}")
if shared:
    p(f"  adds to:        {', '.join(shared)} (shared; never paused or killed here)")
p(f"  volumes:        {', '.join(v[1] + (' (external)' if v[2] else '') for v in volumes) or 'none declared'}")
p(f"  sites:          {', '.join(hosts) or 'none (no route snippet)'}")
p(f"  roles:          {', '.join(roles) or 'none in app-roles.tsv'}")
p(f"  members read:   {', '.join(member_groups) or 'none'}")
p(f"  settings:       {', '.join(setting_names) or 'no .env.example'} (names only; values are never read)")
routes_only = not containers
if not routes_only:
    p(f"  in the stack:   {'yes' if included else 'NO: the include line is not live in docker-compose.yml'}")
if not routes_only and not included:
    p("")
    p("The app is not in the running stack according to the repository. Check on the")
    p("server that its containers are absent before going further.")

step(0, "Before anything changes")
p("Open the incident log and write the time in UTC, who is acting and why this")
p("app is being quarantined. If the server itself may be compromised, stop here")
p("and follow docs/11 §2 for the whole server instead.")
p("")
p("  [box]    sudo -i            # every command below runs as root on the box")
p("  [box]    STAMP=$(date -u +%Y%m%dT%H%M%SZ); echo \"$STAMP\"   # note it in the log")
p("  [box]    df -h /var/lib")
for _, vname, _ in volumes:
    p(f"  [box]    du -sh /var/lib/docker/volumes/{vname}/_data")

step(1, "Freeze deploys (the whole server, as docs/11 §2 step 3)")
if routes_only:
    p("A deploy would put the app's routes back. Freeze it until the quarantine")
    p("commit in step 4 is on main.")
else:
    p("A deploy runs compose up, which would start the app again. Freeze it until the")
    p("quarantine commit in step 4 is on main.")
p("")
p("  [box]    systemctl stop auto-deploy.timer deploy-trigger.service")
p("  [box]    systemctl mask auto-deploy.service")

step(2, "Freeze the app and preserve the evidence")
if routes_only:
    p("The app runs no container of its own, so the evidence is the access log and")
    p("the release in use.")
else:
    p("Pausing freezes the app's processes without ending them, so it can do nothing")
    p("further and its memory and connections stay as they were while the evidence is")
    p("taken.")
p("Nothing is overwritten: each item goes into a new directory, readable by root")
p("alone, with a checksum list at the end.")
p("")
p(f"  [box]    install -d -m 0700 {evidence}")
p(f"  [box]    cd {evidence}")
for c in containers:
    p(f"  [box]    docker pause {c}")
for c in containers:
    p(f"  [box]    docker inspect {c} > inspect-{c}.json")
    p(f"  [box]    docker inspect --format '{{{{.Image}}}}' {c} > image-id-{c}.txt")
    p(f"  [box]    docker image inspect --format '{{{{json .RepoDigests}}}}' \"$(cat image-id-{c}.txt)\" > image-digests-{c}.json")
    p(f"  [box]    docker diff {c} > diff-{c}.txt")
    p(f"  [box]    sudo docker logs --timestamps {c} > container-{c}.stdout.log 2> container-{c}.stderr.log")
p("  [box]    readlink -f /opt/deploy > release.txt; tail -n 20 /var/lib/vps-deploy/history > deploy-history.txt")
p("  [box]    cp -p /var/lib/docker/volumes/deploy_caddy_logs/_data/access.log* .")
for _, vname, _ext in volumes:
    p(f"  [box]    tar -C /var/lib/docker/volumes/{vname}/_data -cpf volume-{vname}.tar .")
p("  [box]    systemctl start log-export.service     # ship the journal off the box now")
p("  [box]    sha256sum -- * > SHA256SUMS; chmod 0400 -- *")
p("")
p("Copy the directory to the laptop and analyse it there, never on the box")
p("(docs/11 §3). Write the SHA256SUMS line for each file into the incident log.")

step(3, "Stop the app")
if routes_only:
    p("There is no container to stop. Step 4 takes the routes out.")
else:
    p("The app is killed rather than asked to stop, so it has no time to act. A")
    p("database on the platform recovers from this as from a power cut, and its copy")
    p("was taken in step 2. The volumes stay; the containers' tmpfs ends with them.")
    p("")
    for c in containers:
        p(f"  [box]    docker kill {c}")
    p("")
    p("The app's sites now answer with an error rather than the app. Step 4 takes the")
    p("routes out altogether.")

step(4, "The quarantine commit: routes out, Renovate off, and the record")
p("One signed commit on main records who quarantined the app and when, takes it")
p("out of the stack, and stops Renovate proposing updates for it. Deploys stay")
p("frozen until it is on main.")
p("")
if included:
    p(f"  [laptop] sed -i.bak 's|^{include_line}$|  # QUARANTINED (docs/22): - apps/{app}/docker-compose.yml|' docker-compose.yml && rm docker-compose.yml.bak")
for snip in snippets:
    p(f"  [laptop] git mv apps/{app}/{snip} apps/{app}/{snip}.quarantined")
if has_hook:
    p(f"  [laptop] git mv apps/{app}/deploy.sh apps/{app}/deploy.sh.quarantined")
    p("           (vps-deploy runs every executable apps/*/deploy.sh, in the stack or not)")
p("  [laptop] bash scaffold/docker/render-caddy-routes.sh && git add .generated")
if renovate:
    p(f"  [laptop] add this rule at the end of packageRules in {renovate}:")
    p("             {")
    p(f"               \"description\": \"Quarantined (docs/22): no updates for {app}\",")
    p(f"               \"matchFileNames\": [\"apps/{app}/**\"],")
    p("               \"enabled\": false,")
    p("             },")
else:
    p("  [laptop] this repository has no Renovate config, so there is nothing to suspend")
p(f"  [laptop] write apps/{app}/QUARANTINE.md: the time, the person, the reason, the")
p("           incident log's reference, the evidence directory and its SHA256SUMS")
p(f"  [laptop] git add -A docker-compose.yml apps/{app} {renovate or ''}".rstrip())
p(f"  [laptop] git commit -S -m \"Quarantine {app} (docs/22)\" && git push")
p("")
if routes_only:
    p("Then let the deploy run. It reloads Caddy without the app's routes.")
else:
    p("Then let the deploy run. It removes the app's containers (compose up")
    p("--remove-orphans) and leaves its volumes in place.")
if shared:
    p(f"It also recreates {', '.join(shared)} without what apps/{app} added to it,")
    p("which is expected.")
p("")
p("  [box]    systemctl unmask auto-deploy.service")
p("  [box]    systemctl start auto-deploy.timer deploy-trigger.service")
p("  [box]    systemctl start auto-deploy.service; journalctl -u auto-deploy.service -n 50 --no-pager")
for c in containers:
    p(f"  [box]    docker ps -a --filter name=^{c}$    # expect no line")

step(5, "Withdraw what the gateway and outside services hold for it")
if hosts:
    p("Once the routes are out, Caddy no longer asks the gateway about the app's")
    p("sites, the gateway's admin pages stop listing its roles, and no break-glass")
    p("card opens its pages. The gateway's session cookie never reached the app, so")
    p("nobody's session needs ending because of this app alone.")
else:
    p("The app has no route snippet, so the gateway holds no roles or sites for it.")
if member_groups:
    p("")
    p(f"The app reads members ({', '.join(member_groups)}). Remove its reader token from")
    p(f"the gateway's settings ({token_setting}, docs/07), then recreate the gateway:")
    p("")
    p(f"  [laptop] sops secrets/apps/auth/.env.sops    # delete the {token_setting} line(s)")
p("")
p("If the app may have reached beyond itself, end every session from the gateway's")
p("admin pages (\"Sign out everyone\") and follow docs/11 §5 for the rest.")
if setting_names:
    p("")
    p("Revoke, at each provider, every outside credential the app held, and replace")
    p("the app's own secrets before it returns. The settings by name:")
    for n in setting_names:
        p(f"    {n}")
    if sops_dir:
        p(f"  (the values are in secrets/apps/{app}/; set new ones with scripts/set-app-secret.sh)")

step(6, "Reversal")
p("The app returns only through another signed commit, once the investigation")
p("has found the cause and a fix is in place.")
p("")
items = [
    "Build a fixed image and note its digest. Replace every secret and outside credential listed in step 5.",
    "If the data may have been altered, restore the volume from a backup taken before the incident window instead of reusing it (docs/09).",
    f"In one signed commit: restore the include line, rename each apps/{app}/*.quarantined file back, pin the fixed digest, remove the Renovate rule, re-render .generated, and add the outcome to apps/{app}/QUARANTINE.md, which stays as the record.",
]
if member_groups:
    items.append(f"Give the app a new {token_setting} on the gateway.")
items.append("Keep the evidence directory until the incident is closed and its retention has passed (docs/11 §6); never delete it during the incident.")
import textwrap
for i, text in enumerate(items, 1):
    lines = textwrap.wrap(text, 74)
    p(f"  {i}. {lines[0]}")
    for l in lines[1:]:
        p(f"     {l}")
p("")
print("\n".join(out))
PY
