#!/usr/bin/env bash
# The renderer and the deploy checks against the shapes of the production
# server repos (docker/tests/fixtures/server-shapes/, exported with
# scripts/tests/export-server-shape.py, names made generic). Each shape is
# copied with this scaffold in place, its settings stubbed as the server CI
# stubs them, rendered, resolved with docker compose config, and checked by
# render-egress.py --verify (and render-app-uids.py --verify where that
# exists), and by the stack gate's check of the Compose settings. Every shape must pass: a check that refuses a production shape
# would refuse that server's every deploy.
#
#   bash docker/tests/test-server-shapes.sh
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  echo "SKIP: needs docker compose"
  exit 0
fi
fails=0
for shape in "$REPO"/docker/tests/fixtures/server-shapes/*/; do
  name=$(basename "$shape")
  d="$WORK/$name"
  mkdir -p "$d/scaffold"
  cp -RL "$shape." "$d/"  # follow the symlinks that share identical fixture files
  (cd "$REPO" && git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf -) | tar -xf - -C "$d/scaffold"
  if (
    cd "$d"
    grep -rhoE '\$\{[A-Za-z_][A-Za-z0-9_]*' docker-compose.yml apps/*/docker-compose.yml 2>/dev/null \
      | sed 's/^..//' | sort -u | while read -r v; do echo "$v=cidummy0" >>.env; done
    echo "DOMAIN=example.org" >>.env
    for ex in apps/*/.env.example; do [[ -f $ex ]] && cp "$ex" "${ex%.example}"; done
    bash scaffold/docker/render-caddy-routes.sh >render.log 2>&1 || { echo "render failed:"; tail -5 render.log; exit 1; }
    # The scaffold update renders from a copy of the files that render-links.py
    # lists. A file missing from that list would show here as a difference.
    python3 -I -B scaffold/scripts/server/render-server.py >render.log 2>&1 || { echo "the update renders something else:"; tail -5 render.log; exit 1; }
    docker compose config --format json >full.json 2>config.err || { echo "config failed: $(head -c 300 config.err)"; exit 1; }
    python3 -I scaffold/docker/render-egress.py --verify . 29.0 <full.json
    # Every Compose setting that a server uses is one the stack gate accepts.
    settings() {
      docker compose -p deploy --profile '*' config --format json >every.json 2>config.err || { echo "config failed: $(head -c 300 config.err)"; return 1; }
      python3 -I -B scaffold/ansible/files/compose-audit/check-compose-hardening.py --only settings \
        --compose-config every.json --compose-project deploy --release .
    }
    settings
    if [[ $name == template ]]; then
      # A new server starts with outbound access enforced: an app added with
      # no marker at all is enforced, with no route out.
      grep -qx 'egress_enforced: true' .scaffold-server.yml
      mkdir -p apps/newapp
      printf 'services:\n  newapp:\n    image: registry.example/newapp:1\n    user: "65532:65532"\n    volumes:\n      - newapp_data:/data\nvolumes:\n  newapp_data: {}\n' \
        >apps/newapp/docker-compose.yml
      # shellcheck disable=SC2016  # a literal Caddy placeholder
      printf '# scaffold-lint: public -- the test app\nnewapp.{$DOMAIN} {\n\trespond "ok" 200\n}\n' >apps/newapp/newapp.caddy
      printf '  - apps/newapp/docker-compose.yml\n' >>docker-compose.yml
      bash scaffold/docker/render-caddy-routes.sh >render.log 2>&1 || { echo "render with a new app failed:"; tail -5 render.log; exit 1; }
      grep -qx 'egress: newapp is enforced' render.log || { echo "a new app on a new server is not enforced"; exit 1; }
      grep -q 'egress.yml' .generated/caddy/networks.yml
      docker compose config --format json >full.json 2>config.err || { echo "config failed: $(head -c 300 config.err)"; exit 1; }
      python3 -c 'import json,sys; c=json.load(open("full.json")); n=c["networks"]; sys.exit(0 if n["newapp_proxy"].get("internal") else 1)' \
        || { echo "the new app's network is not internal"; exit 1; }
      python3 -I scaffold/docker/render-egress.py --verify . 29.0 <full.json
    fi
    if [[ -f scaffold/docker/render-app-uids.py ]]; then
      python3 -I scaffold/docker/render-app-uids.py --verify . <full.json
    fi
    # The declaration check's gateway-build check: every image without
    # labels, the gateway's (where there is one) labelled standard, passes on
    # a server not marked as a demonstration server, and the demo build is
    # held there.
    python3 - <<'PY' || { echo "the declaration check refused or passed the wrong thing"; exit 1; }
import json, subprocess, sys
c = json.load(open("full.json"))
svcs = c["services"]
gw = svcs.get("auth", {}).get("image")
def run(labels, cfg):
    json.dump(labels, open("labels.json", "w"))
    json.dump(cfg, open("cfg.json", "w"))
    p = subprocess.run([sys.executable, "-I", "scaffold/scripts/server/check-app-declarations.py", "--root", ".",
                        "--labels", "labels.json", "--compose-config", "cfg.json", "--holds", "holds.tsv"],
                       capture_output=True, text=True)
    return p.returncode, open("holds.tsv").read()
labels = {v.get("image", ""): None for v in svcs.values()}
if gw:
    labels[gw] = {"org.backbar.gateway.build": "standard"}
rc, holds = run(labels, c)
assert rc == 0 and holds == "", (rc, holds)
if gw:
    labels[gw] = {"org.backbar.gateway.build": "demo"}
    rc, holds = run(labels, c)
    assert rc == 1 and holds.startswith("auth\t"), (rc, holds)
PY
    rm -f labels.json cfg.json holds.tsv
    # A declared link between the first two apps that are not a gateway
    # (render-app-links.py): one internal network that those two web services
    # alone join, and the deploy checks still pass. Apps that extend Caddy are
    # among them on some shapes.
    pair=()
    while IFS= read -r a; do pair+=("$a"); done < <(grep -oE '^  - apps/[^/]+/docker-compose\.yml' docker-compose.yml \
      | sed -E 's#.*apps/([^/]+)/.*#\1#' | grep -vE '^(auth(-.*)?|ntfy)$' \
      | while IFS= read -r a; do grep -q '^  caddy:' "apps/$a/docker-compose.yml" && echo "0 $a" || echo "1 $a"; done \
      | sort -s -k1,1 | cut -d' ' -f2 | head -2)
    if [[ ${#pair[@]} -eq 2 ]]; then
      printf '# scaffold-link-from: %s 8081 lifecycle -- the shape test\n' "${pair[0]}" >>"apps/${pair[1]}/docker-compose.yml"
      printf '# scaffold-link-from: %s 2525 mail -- the shape test\n' "${pair[1]}" >>"apps/${pair[0]}/docker-compose.yml"
      bash scaffold/docker/render-caddy-routes.sh >render.log 2>&1 || { echo "render with a link failed:"; tail -5 render.log; exit 1; }
      docker compose config --format json >full.json 2>config.err || { echo "config with a link failed: $(head -c 300 config.err)"; exit 1; }
      python3 -I scaffold/docker/render-egress.py --verify . 29.0 <full.json
      python3 -I scaffold/docker/render-app-links.py --verify . <full.json
      settings
      python3 - "${pair[@]}" <<'PY' || { echo "the link network is not as declared"; exit 1; }
import json, sys
a, b = sorted(sys.argv[1:3])
key = f"link_{a}_{b}"
c = json.load(open("full.json"))
on = sorted(s for s, v in c["services"].items() if key in (v.get("networks") or {}))
sys.exit(0 if on == [a, b] and c["networks"][key].get("internal") is True else 1)
PY
      echo "  $name: a link between ${pair[0]} and ${pair[1]} renders and passes" >&2
    fi
    # What Machine renders for an app with a backbar.yaml: its networks and
    # overlays as well as its own file.
    if [[ -d apps/auth ]]; then
      examples=scaffold/spec/backbar-yaml/v1/examples/valid
      sed -i.bak 's/provision_data_class: .*/provision_data_class: health/' ansible/inventory.yml 2>/dev/null \
        || { mkdir -p ansible; printf 'all:\n  vars:\n    provision_data_class: health\n' >ansible/inventory.yml; }
      for app in frontdesk wardboard; do
        mkdir -p "apps/$app"
        printf 'services:\n  %s:\n    image: registry.example/app:1\n    user: "10009:10009"\n    cap_drop: [ALL]\n    security_opt: ["no-new-privileges:true"]\n' "$app" >"apps/$app/docker-compose.yml"
        printf '  - apps/%s/docker-compose.yml\n' "$app" >>docker-compose.yml
      done
      for app in complete container-settings services mongo-unbacked local-publishers two-postgres service-files; do
        mkdir -p "apps/$app"
        cp "$examples/$app.backbar.yaml" "apps/$app/backbar.yaml"
        cp "$examples/$app.backbar-decisions.yaml" "apps/$app/backbar-decisions.yaml"
        printf '  - apps/%s/docker-compose.yml\n' "$app" >>docker-compose.yml
      done
      python3 scaffold/scripts/server/render-backbar-compose.py --root . >render.log 2>&1 || { echo "the examples do not render:"; tail -5 render.log; exit 1; }
      for ex in apps/*/.env.example; do [[ -f "${ex%.example}" ]] || cp "$ex" "${ex%.example}"; done
      bash scaffold/docker/render-caddy-routes.sh >render.log 2>&1 || { echo "render with the examples failed:"; tail -5 render.log; exit 1; }
      settings
    fi
  ); then
    echo "ok: $name renders and passes the deploy checks"
  else
    echo "FAIL: $name"
    fails=$((fails + 1))
  fi
done
if [[ $fails -ne 0 ]]; then
  echo "$fails server shape(s) failed"
  exit 1
fi
echo "all server shapes pass"
