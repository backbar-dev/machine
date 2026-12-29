#!/bin/bash
# Test of the stack gate's privilege check (vps-deploy-stack-gate, docs/08).
# Run as root in a throwaway Ubuntu container, with the repository mounted:
#   docker run --rm -v "$PWD":/r:ro ubuntu:24.04 bash /r/ansible/roles/deploy-user/files/test_vps_deploy_stack_gate.sh
# docker is a stub that prints the stack under test as `docker compose config`
# would, so each case is one compose service. A service that asks for root on
# the host (privileged mode, a capability outside the allow-list, a device,
# the root user, an unconfined profile, no cap_drop ALL) must be refused, and
# one that does not must pass; an exception holds only when it comes from the
# root-owned file, and never from the release itself.
# shellcheck disable=SC2015,SC2016  # fail exits, and a ${X} in a case is Compose's
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
# python3-yaml, as on every server (the host-apply role): the gate reads a
# backbar.yaml copy's grants with it.
# Install test packages. If Ubuntu's mirror is mid-sync and serves a 404 or a
# short index, try once more through the Azure mirror, which carries the same
# archive and security pockets.
apt_install() {
  for mirror in default azure; do
    if [ "$mirror" = azure ]; then
      sed -i -E 's#http://(archive|security)\.ubuntu\.com#http://azure.archive.ubuntu.com#g' /etc/apt/sources.list.d/ubuntu.sources
    fi
    apt-get update -qq >/dev/null && apt-get install -y -qq "$@" >/dev/null && return 0
  done
  return 1
}
python3 -c 'import yaml' 2>/dev/null || apt_install python3 python3-yaml
fail() { echo "FAIL: $*"; exit 1; }
ok() { echo "ok: $*"; }
R="${R:-/r}"
GATE="$R/ansible/roles/deploy-user/files/vps-deploy-stack-gate"
CHECK="$R/ansible/files/compose-audit/check-compose-hardening.py"

mkdir -p /usr/local/sbin /usr/local/bin /usr/local/lib/vps-scaffold/bin /etc/vps-scaffold
install -m 0755 "$R/ansible/roles/deploy-user/files/python3-nobytecode" /usr/local/lib/vps-scaffold/bin/python3
install -m 0755 "$GATE" /usr/local/sbin/vps-deploy-stack-gate
install -m 0755 "$R/ansible/roles/deploy-user/files/vps-compose-project" /usr/local/lib/vps-scaffold/vps-compose-project
mkdir -p /usr/local/lib/vps-scaffold/compose-bin && ln -s ../vps-compose-project /usr/local/lib/vps-scaffold/compose-bin/docker
ln -s /usr/local/bin/docker /usr/bin/docker
install -m 0644 "$CHECK" /usr/local/lib/vps-scaffold/check-compose-hardening.py
install -m 0644 "$R/scripts/server/backbarlib.py" /usr/local/lib/vps-scaffold/backbarlib.py
# The Caddy check, which has nothing to do for a stack with no caddy service
# (docker/tests/test-caddy-config-gate.sh tests it with a real Caddy).
install -m 0644 "$R/scripts/server/check-caddy-adapt.sh" /usr/local/lib/vps-scaffold/check-caddy-adapt.sh
cat >/usr/local/bin/docker <<'EOF'
#!/bin/sh
if [ "$1" = compose ]; then
  names="$(env | cut -d= -f1 | sort | tr '\n' ' ')"
  want="COMPOSE_EXPERIMENTAL_GIT_REMOTE COMPOSE_EXPERIMENTAL_OCI_REMOTE COMPOSE_PROJECT_NAME HOME LANG PATH PWD VPS_RESTORE_LOCAL_TLS "
  [ "$names$PWD" = "$want/" ] || { echo "Compose was run from $PWD with: $names" >&2; exit 1; }
  # The launcher names the project's folder and files.
  [ "$2" = --project-directory ] || exit 1
  shift 3; while [ "$1" = -f ]; do shift 2; done; set -- compose "$@"
fi
if [ "$1 $2 $3" = "compose --profile *" ]; then cat /tmp/every.json 2>/dev/null || cat /tmp/stack.json; exit 0; fi
if [ "$1 $2" = "compose config" ]; then cat /tmp/stack.json; exit 0; fi
if [ "$1" = "version" ]; then echo 29.0.0; exit 0; fi
# The image named:1, and by-name:1, whose own user is a name. Each has a passwd.
if [ "$1" = create ]; then
  echo "$*" >>/tmp/created; for image; do :; done
  case "$image" in named:1|by-name:1) echo cid;; *) echo "Error response from daemon: No such image: $image" >&2; exit 1;; esac; exit 0
fi
case "$1 $2 $3" in "cp -L vps-name-look-up-"*) tar -C /tmp/passwd -c passwd; exit 0;; "rm -f -v") exit 0;; esac
if [ "$1 $2 $3" = "image inspect by-name:1" ]; then echo '[{"Config":{"User":"zero"}}]'; exit 0; fi
exit 1   # image inspect: no image is present, so only a user: in the file counts
EOF
chmod 0755 /usr/local/bin/docker

mkdir -p /opt/deploy-releases; rel="$(mktemp -d /opt/deploy-releases/XXXXXX)"
printf 'services: {}\n' >"$rel/docker-compose.yml"
# A release's scaffold whose own checks pass: the root-owned privilege check
# is what these cases test. A release with no scaffold gate is refused.
fake_scaffold() { mkdir -p "$rel/scaffold/docker"; printf 'import sys\nsys.exit(0)\n' >"$rel/scaffold/docker/render-egress.py"; }
fake_scaffold

# stack JSON: a hardened service, then the changes under test.
hardened='{"image":"app@sha256:aa","user":"10001:10001","cap_drop":["ALL"],"security_opt":["no-new-privileges:true"],"read_only":true}'
stack() {  # stack 'extra JSON members' (merged over the hardened service)
  python3 - "$hardened" "${1:-"{}"}" >/tmp/stack.json <<'PY'
import json, sys
svc = json.loads(sys.argv[1]); svc.update(json.loads(sys.argv[2]))
print(json.dumps({"services": {"web": svc}}))
PY
}
gate() { rc=0; out="$(/usr/local/sbin/vps-deploy-stack-gate "$rel" 2>&1)" || rc=$?; }
refused() {  # refused NAME 'extra JSON'
  stack "$2"; gate
  [[ $rc -eq 1 ]] || fail "$1 was not refused (exit $rc): $out"
  [[ "${out%%$'\n'*}" == "container privileges"$'\t'* || "${out%%$'\n'*}" == "Compose settings"$'\t'* ]] || fail "$1: the refusal's first line is not TITLE<TAB>WHY: $out"
  grep -qE 'deploy-web-1|^web: ' <<<"$out" || fail "$1: the refusal does not name the service: $out"
  ok "$1 is refused"
}
passes() {
  stack "$2"; gate
  [[ $rc -eq 0 ]] || fail "$1 was refused (exit $rc): $out"
  ok "$1 passes"
}

rm -f /etc/vps-scaffold/stack-exceptions.json
echo enforce >/etc/vps-scaffold/stack-gate-mode
passes "a hardened service" '{}'
passes "NET_BIND_SERVICE, which is on the allow-list" '{"cap_add":["NET_BIND_SERVICE"]}'
refused "privileged: true" '{"privileged":true}'
refused "cap_add SYS_ADMIN" '{"cap_add":["SYS_ADMIN"]}'
refused "cap_add NET_ADMIN" '{"cap_add":["NET_ADMIN"]}'
refused "cap_add ALL" '{"cap_add":["ALL"]}'
refused "a device" '{"devices":["/dev/sda:/dev/xvda"]}'
refused "a device cgroup rule" '{"device_cgroup_rules":["c 1:3 mr"]}'
refused "user 0:0" '{"user":"0:0"}'
refused "user 0" '{"user":"0"}'
refused "user root" '{"user":"root"}'
refused "no user, and no image to say otherwise" '{"user":""}'
# A user name is looked up in the image, on this server, where no app has a uid
# of its own. One that stands for root, or cannot be looked up, is as root.
mkdir -p /tmp/passwd
printf 'root:x:0:0::/:/bin/sh\nzero:x:0:0::/:/bin/sh\nblank:x:::/:/bin/sh\napp:x:1500:1500::/:/bin/sh\napp:x:0:0::/:/bin/sh\n' >/tmp/passwd/passwd
refused "a name that stands for root" '{"image":"named:1","user":"zero"}'
[[ "$out" == *'"zero" stands for root in the image'* ]] || fail "the refusal does not give the reason: $out"
refused "a name whose uid is not a plain number" '{"image":"named:1","user":"blank"}'
refused "a name of the image's own that stands for root" '{"image":"by-name:1","user":""}'
refused "a name the image does not have" '{"image":"named:1","user":"ghost"}'
[[ "$out" == *'"ghost" could not be looked up: '* ]] || fail "the refusal does not give the reason: $out"
refused "a name in an image that is not here" '{"image":"absent:1","user":"app"}'
[[ "$out" == *'the image is not on this computer'* ]] || fail "the refusal does not give the reason: $out"
passes "a name that stands for an ordinary uid" '{"image":"named:1","user":"app"}'
: >/tmp/created
passes "a user given as a number" '{"image":"named:1"}'
[[ ! -s /tmp/created ]] || fail "a numeric user was looked up: $(cat /tmp/created)"
refused "seccomp unconfined" '{"security_opt":["no-new-privileges:true","seccomp=unconfined"]}'
refused "apparmor unconfined" '{"security_opt":["no-new-privileges:true","apparmor=unconfined"]}'
# N2: a profile of the file's own choosing is refused as unconfined is.
refused "a seccomp profile of its own" '{"security_opt":["no-new-privileges:true","seccomp=/etc/x.json"]}'
refused "an AppArmor profile of its own" '{"security_opt":["no-new-privileges:true","apparmor=other"]}'
# Round 17: another container's namespaces, and an OOM exemption.
refused "pid: service:caddy" '{"pid":"service:caddy"}'
refused "ipc: service:caddy" '{"ipc":"service:caddy"}'
refused "oom_score_adj -1000" '{"oom_score_adj":-1000}'
refused "oom_kill_disable" '{"oom_kill_disable":true}'
refused "oom_score_adj -800 on a service other than Caddy or the gateway" '{"oom_score_adj":-800}'
passes "oom_score_adj -799" '{"oom_score_adj":-799}'
refused "cgroup_parent system.slice" '{"cgroup_parent":"system.slice"}'
passes "cgroup_parent vps-batch.slice, a memory tier" '{"cgroup_parent":"vps-batch.slice"}'
refused "cgroup_parent vps-other.slice, a name that is not a tier" '{"cgroup_parent":"vps-other.slice"}'
refused "a mount of Caddy's data volume" '{"volumes":[{"type":"volume","source":"caddy_data","target":"/x"}]}'
refused "no cap_drop" '{"cap_drop":[]}'
refused "cap_drop that is not ALL" '{"cap_drop":["NET_RAW"]}'

# A backbar.yaml copy's service keeps root and capabilities from the seven
# only where the release's backbar-decisions.yaml grants them, its
# vps-scaffold.relax label says the same, and it runs the pinned image.
pin="mongo:8.0@sha256:$(printf '1%.0s' $(seq 64))"
mkdir -p "$rel/apps/cat"
# A copy: its backbar.yaml, which declares db, and a compose file that
# defines cat--db.
printf 'backbar: 1\nservices:\n  - { name: db, image: mongo:8.0 }\n' >"$rel/apps/cat/backbar.yaml"
printf 'services:\n  cat:\n    image: x\n  cat--db:\n    image: y\n' >"$rel/apps/cat/docker-compose.yml"
# grant 'relax: [root], capabilities: [KILL]': revision 16's grant for db,
# less its service and why; an empty argument grants nothing.
grant() {
  if [[ -n "$1" ]]; then
    printf 'backbar-decisions: 1\nimage: x\nservices: { db: "%s" }\ngrants:\n  relax: [{ service: db, %s, why: x }]\n' "$pin" "$1"
  else
    printf 'backbar-decisions: 1\nimage: x\nservices: { db: "%s" }\n' "$pin"
  fi >"$rel/apps/cat/backbar-decisions.yaml"
}
# A copy's container as Machine's renderer writes it: root's checker allows
# a copy nothing else.
copy_hardened='{"restart":"unless-stopped","user":"10001:10001","cap_drop":["ALL"],"security_opt":["no-new-privileges:true"],"read_only":true,"cgroup_parent":"vps-noswap.slice","mem_limit":"268435456","pids_limit":128,"volumes":[{"type":"volume","source":"cat_db_data","target":"/data","volume":{"nocopy":true}}],"networks":{"cat_private":{"aliases":["db"]}}}'
copy_top='{"networks":{"cat_private":{"name":"deploy_cat_private","internal":true,"ipam":{}}},"volumes":{"cat_db_data":{"name":"deploy_cat_db_data"},"victim_data":{"name":"deploy_victim_data"}}}'
copy_svc() {  # copy_svc LABEL CAPS-JSON IMAGE
  python3 - "$copy_hardened" "$1" "$2" "$3" "$copy_top" >/tmp/stack.json <<'PY'
import json, sys
svc = json.loads(sys.argv[1])
svc.update({"image": sys.argv[4], "user": "0:0", "cap_add": json.loads(sys.argv[3])})
if sys.argv[2]:
    svc["labels"] = {"vps-scaffold.relax": sys.argv[2]}
doc = json.loads(sys.argv[5]); doc["services"] = {"cat--db": svc}
print(json.dumps(doc))
PY
}
copy_case() {  # copy_case NAME WANT(pass|refuse) GRANT LABEL CAPS IMAGE
  grant "$3"; copy_svc "$4" "$5" "$6"; gate
  if [[ "$2" == pass ]]; then
    [[ $rc -eq 0 ]] || fail "$1 was refused (exit $rc): $out"; ok "$1 passes"
  else
    if [[ $rc -ne 1 ]] || ! grep -q 'cat--db' <<<"$out"; then fail "$1 was not refused (exit $rc): $out"; fi
    ok "$1 is refused"
  fi
}
copy_case "a copy's granted root, CHOWN and KILL" pass "relax: [root], capabilities: [CHOWN, KILL]" "CHOWN KILL root" '["CHOWN","KILL"]' "$pin"
copy_case "a copy's root and KILL with no label" refuse "relax: [root], capabilities: [CHOWN, KILL]" "" '["CHOWN","KILL"]' "$pin"
copy_case "a copy's label wider than its grant" refuse "relax: [root], capabilities: [CHOWN]" "CHOWN KILL root" '["CHOWN","KILL"]' "$pin"
copy_case "a copy's capability outside the seven" refuse "relax: [root], capabilities: [CHOWN, KILL]" "CHOWN KILL root" '["CHOWN","KILL","NET_RAW"]' "$pin"
copy_case "a copy's grant for another image" refuse "relax: [root], capabilities: [CHOWN, KILL]" "CHOWN KILL root" '["CHOWN","KILL"]' "mongo:7.0@sha256:$(printf '2%.0s' $(seq 64))"

# The review of #32 (probes/probe.sh), each a case. probe SVC LABEL EXTRA
# writes a granted-root service of copy cat with EXTRA merged in.
probe() {
  python3 - "$1" "$2" "$3" "$pin" "$copy_hardened" "$copy_top" "${4:-}" >/tmp/stack.json <<'PY'
import json, sys
name, label, extra, pin, hardened, top, override = sys.argv[1:]
s = json.loads(hardened)
s.update({"image": pin, "user": "0:0"})
s.update(json.loads(extra))
if label:
    s.setdefault("labels", {})["vps-scaffold.relax"] = label
doc = json.loads(top)
# Change only the property under test. Volume probes also need a valid network.
if override:
    doc.update(json.loads(override))
doc["services"] = {name: s}
print(json.dumps(doc))
PY
  gate
}
probe_refused() {  # probe_refused NAME SVC LABEL EXTRA [TOP]
  probe "$2" "$3" "$4" "${5:-}"
  [[ $rc -eq 1 ]] || fail "$1 was not refused (exit $rc): $out"
  ok "$1 is refused"
}
probe_passes() {
  probe "$2" "$3" "$4"
  [[ $rc -eq 0 ]] || fail "$1 was refused (exit $rc): $out"
  ok "$1 passes"
}
grant "relax: [root], capabilities: [KILL]"
probe_passes "granted root and KILL" cat--db "KILL root" '{"cap_add":["KILL"]}'
probe_refused "a private network with a different driver" cat--db "KILL root" '{"cap_add":["KILL"]}' \
  '{"networks":{"cat_private":{"name":"deploy_cat_private","internal":true,"driver":"macvlan"}}}'
probe_passes "granted root and KILL, written CAP_KILL" cat--db "KILL root" '{"cap_add":["CAP_KILL"]}'
probe_refused "cap_add ALL under a grant" cat--db "KILL root" '{"cap_add":["ALL"]}'
probe_refused "cap_add DAC_READ_SEARCH under a grant" cat--db "KILL root" '{"cap_add":["DAC_READ_SEARCH"]}'
# M1: under a grant, cap_add is a subset of the granted capabilities, so the
# general allow-list (NET_BIND_SERVICE) and the ungranted seven are refused.
probe_refused "NET_BIND_SERVICE beyond a grant of KILL" cat--db "KILL root" '{"cap_add":["KILL","NET_BIND_SERVICE"]}'
probe_refused "DAC_OVERRIDE beyond a grant of KILL" cat--db "KILL root" '{"cap_add":["KILL","DAC_OVERRIDE"]}'
grant "relax: [root]"
probe_refused "NET_BIND_SERVICE under a grant of root alone" cat--db "root" '{"cap_add":["NET_BIND_SERVICE"]}'
probe_refused "DAC_OVERRIDE under a grant of root alone" cat--db "root" '{"cap_add":["DAC_OVERRIDE"]}'
probe_passes "granted root alone" cat--db "root" '{}'
# L1: capabilities without root are no grant.
grant "relax: [writable_root], capabilities: [KILL]"
probe_refused "capabilities granted without root" cat--db "KILL" '{"user":"65532:65532","cap_add":["KILL"]}'
# M2: the grant is read with backbarlib's strict loader.
dec="$rel/apps/cat/backbar-decisions.yaml"
for case in \
    "a duplicate grants key|grants: {}\ngrants:\n  relax: [{ service: db, relax: [root], why: x }]" \
    "a duplicate relax key|grants:\n  relax: [{ service: dbx, relax: [], why: y }]\n  relax: [{ service: db, relax: [root], why: x }]" \
    "an anchor and alias|x: &r [root]\ngrants:\n  relax: [{ service: db, relax: *r, why: x }]" \
    "a !!set tag|grants:\n  relax: [{ service: db, relax: !!set { root: null }, why: x }]" \
    "a merge key|b: &b { service: db, why: x }\ngrants:\n  relax: [{ <<: *b, relax: [root] }]" \
    "explicit !!str tags|grants:\n  relax: [{ service: !!str db, relax: [!!str root], why: x }]"; do
  # shellcheck disable=SC2059  # the case's text holds the escapes
  printf "backbar-decisions: 1\nimage: x\nservices: { db: \"%s\" }\n${case#*|}\n" "$pin" >"$dec"
  probe_refused "a grant written with ${case%%|*}" cat--db "root" '{}'
done
grant "relax: [root]"
# H1: what a container shares with the host is refused for every service,
# and a granted service has no bind and no group_add at all.
for extra in '{"pid":"host"}' '{"network_mode":"host"}' '{"network_mode":"container:caddy"}' \
    '{"ipc":"host"}' '{"uts":"host"}' '{"userns_mode":"host"}' '{"cgroup":"host"}' \
    '{"sysctls":{"net.ipv4.ip_forward":"1"}}' '{"group_add":["999"]}' '{"volumes_from":["other"]}' \
    '{"security_opt":["no-new-privileges:false"]}' '{"security_opt":[]}' \
    '{"volumes":[{"type":"bind","source":"/","target":"/host"}]}' \
    '{"volumes":[{"type":"bind","source":"/var/run/docker.sock","target":"/s"}]}' \
    '{"volumes":[{"type":"bind","source":"/etc/sudoers.d","target":"/x"}]}' \
    '{"volumes":[{"type":"bind","source":"/var/lib/docker/volumes","target":"/x"}]}'; do
  probe_refused "a granted service with $extra" cat--db "root" "$extra"
  stack "$extra"; gate
  [[ $rc -eq 1 ]] || fail "a service with no grant and $extra was not refused (exit $rc): $out"
  ok "a service with no grant and $extra is refused"
done
# N1 and round 17: a copy's container keeps only what Machine writes.
grant "relax: [root], capabilities: [DAC_OVERRIDE]"
probe_passes "granted root and DAC_OVERRIDE, as Machine writes the copy" cat--db "DAC_OVERRIDE root" '{"cap_add":["DAC_OVERRIDE"]}'
for extra in \
    '{"cap_add":["DAC_OVERRIDE"],"volumes":[{"type":"volume","source":"victim_data","target":"/steal"}]}' \
    '{"cap_add":["DAC_OVERRIDE"],"volumes":["victim_data:/steal"]}' \
    '{"cap_add":["DAC_OVERRIDE"],"ports":["127.0.0.1:2375:2375"]}' \
    '{"cap_add":["DAC_OVERRIDE"],"pid":"service:caddy"}' '{"cap_add":["DAC_OVERRIDE"],"ipc":"service:caddy"}' \
    '{"cap_add":["DAC_OVERRIDE"],"oom_score_adj":-100}' '{"cap_add":["DAC_OVERRIDE"],"cgroup_parent":"-.slice"}' \
    '{"cap_add":["DAC_OVERRIDE"],"shm_size":"1g"}' '{"cap_add":["DAC_OVERRIDE"],"runtime":"runc"}' \
    '{"cap_add":["DAC_OVERRIDE"],"extra_hosts":["host.docker.internal:host-gateway"]}' \
    '{"cap_add":["DAC_OVERRIDE"],"env_file":[{"path":"/etc/vps-scaffold/deploy-key"}]}' \
    '{"cap_add":["DAC_OVERRIDE"],"tmpfs":["/x:exec"]}'; do
  probe_refused "a copy's container with $extra" cat--db "DAC_OVERRIDE root" "$extra"
done
probe_refused "a copy's volume that binds / through driver_opts" cat--db "DAC_OVERRIDE root" '{"cap_add":["DAC_OVERRIDE"]}' \
  '{"volumes":{"cat_db_data":{"name":"deploy_cat_db_data","driver_opts":{"type":"none","o":"bind","device":"/"}}}}'
probe_refused "a copy's external volume" cat--db "DAC_OVERRIDE root" '{"cap_add":["DAC_OVERRIDE"]}' \
  '{"volumes":{"cat_db_data":{"name":"deploy_cat_db_data","external":true}}}'
probe_refused "a copy's volume named for another app's" cat--db "DAC_OVERRIDE root" '{"cap_add":["DAC_OVERRIDE"]}' \
  '{"volumes":{"cat_db_data":{"name":"deploy_victim_data"}}}'
grant "relax: [root]"
mkdir -p "$rel/apps/cat/data"
probe_refused "a granted service with a bind from inside its own app folder" cat--db "root" \
  "{\"volumes\":[{\"type\":\"bind\",\"source\":\"$rel/apps/cat/data\",\"target\":\"/d\"}]}"
passes "a service with no grant and a bind from inside the release" \
  "{\"volumes\":[{\"type\":\"bind\",\"source\":\"$rel/apps/cat/data\",\"target\":\"/d\",\"read_only\":true}]}"
ln -s / "$rel/apps/cat/escape"
refused "a bind through a link in the release that leads out of it" \
  "{\"volumes\":[{\"type\":\"bind\",\"source\":\"$rel/apps/cat/escape/etc\",\"target\":\"/d\"}]}"
rm -f "$rel/apps/cat/escape"
passes "sysctls net.ipv4.ip_forward=0, as Caddy sets it" '{"sysctls":{"net.ipv4.ip_forward":"0"}}'
# L3: the copy is read strictly. a---b is no copy's service; a copy's grant
# needs its backbar.yaml and a compose file that defines the service.
mkdir -p "$rel/apps/a-"
printf 'backbar-decisions: 1\nimage: x\nservices: { b: "%s" }\ngrants:\n  relax: [{ service: b, relax: [root], why: x }]\n' "$pin" >"$rel/apps/a-/backbar-decisions.yaml"
printf 'backbar: 1\n' >"$rel/apps/a-/backbar.yaml"
printf 'services:\n  a---b:\n    image: y\n' >"$rel/apps/a-/docker-compose.yml"
probe_refused "service a---b read as copy a-, service b" a---b "root" '{}'
rm -rf "$rel/apps/a-"
probe_refused "service Cat--db" Cat--db "root" '{}'
mv "$rel/apps/cat/backbar.yaml" /tmp/backbar.hold
probe_refused "a grant in a folder with no backbar.yaml" cat--db "root" '{}'
mv /tmp/backbar.hold "$rel/apps/cat/backbar.yaml"
printf 'services:\n  cat:\n    image: x\n' >"$rel/apps/cat/docker-compose.yml"
probe_refused "a grant for a service the copy's compose file does not define" cat--db "root" '{}'
printf 'services:\n  cat:\n    image: x\n  cat--db:\n    image: y\n' >"$rel/apps/cat/docker-compose.yml"
probe_refused "the pinned digest under another name" cat--db "root" \
  '{"image":"docker.io/library/mongo:8.0@sha256:1111111111111111111111111111111111111111111111111111111111111111"}'
mv "$dec" /tmp/real.yaml; ln -s /tmp/real.yaml "$dec"
probe_refused "a decisions file that is a link" cat--db "root" '{}'
rm "$dec"; mv /tmp/real.yaml "$dec"
copy_case "a copy's root with no grant" refuse "" "CHOWN KILL root" '["CHOWN","KILL"]' "$pin"
rm -rf "$rel/apps"

# The same refusal for a release whose scaffold predates the stack gate, and
# for one whose scaffold would pass whatever it is given.
stack '{"privileged":true}'
gate; [[ $rc -eq 1 ]] || fail "a release's own passing checkers excused a privileged service (exit $rc)"
ok "a release's scaffold cannot excuse a privileged service"
# A release whose scaffold has no stack gate is refused, even when every
# service passes the privilege check.
rm -rf "$rel/scaffold"
stack '{}'; gate
if [[ $rc -ne 1 ]] || ! grep -q "has no stack gate" <<<"$out"; then fail "a release with no scaffold gate was not refused (exit $rc): $out"; fi
fake_scaffold
ok "a release whose scaffold has no stack gate is refused"

# Exceptions: the root-owned file, for the named container and control only.
cat >/etc/vps-scaffold/stack-exceptions.json <<'EOF'
{"deploy-web-1@app": ["privileged"]}
EOF
passes "a privileged service the inventory excepts" '{"privileged":true}'
refused "the same service with another privilege as well" '{"privileged":true,"cap_add":["SYS_ADMIN"]}'
cat >/etc/vps-scaffold/stack-exceptions.json <<'EOF'
{"deploy-other-1@app": ["privileged"]}
EOF
refused "an exception for another container" '{"privileged":true}'
cat >/etc/vps-scaffold/stack-exceptions.json <<'EOF'
{"deploy-web-1": ["privileged"]}
EOF
refused "an exception that names no image" '{"privileged":true}'
cat >/etc/vps-scaffold/stack-exceptions.json <<'EOF'
{"deploy-web-1@other/app": ["privileged"]}
EOF
refused "an exception for the same service name with another image" '{"privileged":true}'
cat >/etc/vps-scaffold/stack-exceptions.json <<'EOF'
{"deploy-old-1@app": ["privileged"]}
EOF
refused "an exception for the service before it was renamed" '{"privileged":true}'
rm -f /etc/vps-scaffold/stack-exceptions.json
# An exceptions file in the release is the release's own say, and is not read.
mkdir -p "$rel/ansible"
printf '{"deploy-web-1@app": ["privileged"]}\n' >"$rel/ansible/stack-exceptions.json"
printf 'audit_compose_exceptions:\n  deploy-web-1: [privileged, non_root, cap_add_minimal]\n' >"$rel/ansible/audit-exceptions.yml"
refused "privileged, with an exception written into the release" '{"privileged":true}'

# A volume-owner init container has the shape the renderers write: root, no
# network, a read-only root, CHOWN and DAC_OVERRIDE, and named volumes only.
# The label that marks it is not evidence, so a hand-written service that
# carries it is held to every control, whichever part of the shape it lacks.
vols='"volumes":[{"type":"volume","source":"data","target":"/v/data"}]'
base='"labels":{"vps-scaffold.audit":"init-volume-owner"},"user":"0:0","network_mode":"none","read_only":true,"cap_drop":["ALL"],"security_opt":["no-new-privileges:true"]'
init="{$base,\"cap_add\":[\"CHOWN\",\"DAC_OVERRIDE\"],$vols}"
passes "a volume-owner init container of the scaffold's shape" "$init"
refused "a root container that only claims to be a volume-owner init" '{"labels":{"vps-scaffold.audit":"init-volume-owner"},"user":"0:0","network_mode":"bridge"}'
refused "a labelled root service with a bind mount" "{$base,\"cap_add\":[\"CHOWN\",\"DAC_OVERRIDE\"],\"volumes\":[{\"type\":\"bind\",\"source\":\"/etc\",\"target\":\"/h\"}]}"
refused "a labelled root service with a further capability" "{$base,\"cap_add\":[\"CHOWN\",\"DAC_OVERRIDE\",\"FOWNER\"],$vols}"
refused "a labelled root service that is not read-only" "{$base,\"read_only\":false,\"cap_add\":[\"CHOWN\",\"DAC_OVERRIDE\"],$vols}"
refused "a labelled root service with no volume" "{$base,\"cap_add\":[\"CHOWN\",\"DAC_OVERRIDE\"]}"

# In enforce mode a gate that cannot find its checker refuses to run, rather than passing.
echo enforce >/etc/vps-scaffold/stack-gate-mode
mv /usr/local/lib/vps-scaffold/check-compose-hardening.py /tmp/check.hold
stack '{}'; gate
[[ $rc -eq 2 ]] || fail "a missing checker did not stop the gate (exit $rc): $out"
mv /tmp/check.hold /usr/local/lib/vps-scaffold/check-compose-hardening.py
ok "a missing checker stops the gate"

# The gate writes no bytecode into the release it judges, even when a script
# of the release's own scaffold runs python3 -I, which ignores the variable.
mkdir -p "$rel/scaffold/docker" "$rel/scaffold/scripts/server"
# shellcheck disable=SC2016  # $SERVER_ROOT is for the script written here
printf '#!/bin/bash\npython3 -I "$SERVER_ROOT/scaffold/docker/render-egress.py"\nexit 0\n' >"$rel/scaffold/scripts/server/check-generated-sync.sh"
cat >"$rel/scaffold/docker/helper.py" <<'EOF'
x = 1
EOF
# Imports its neighbour by path, as render-egress.py imports stacklib.py: the
# import is what writes a __pycache__ unless the gate forbids it.
cat >"$rel/scaffold/docker/render-egress.py" <<'EOF'
import importlib.util, os
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper.py")
spec = importlib.util.spec_from_file_location("helper", p)
spec.loader.exec_module(importlib.util.module_from_spec(spec))
EOF
printf 'import sys\nsys.exit(0)\n' >"$rel/scaffold/docker/render-app-uids.py"
stack '{}'; gate
[[ -z "$(find "$rel" -name '__pycache__' -o -name '*.pyc' | head -1)" ]] || fail "the gate left bytecode in the release: $(find "$rel" -name '*.pyc')"
ok "the gate writes no bytecode into the release"

# server-push leaves the Docker version to this gate, which passes the server's
# own to the release's check, and 0 when Docker gives none.
printf 'import sys\nprint(sys.argv[3])\nsys.exit(int(sys.argv[3].split(".")[0]) < 26)\n' >"$rel/scaffold/docker/render-egress.py"
cp /usr/local/bin/docker /tmp/docker.good
for version in 25.0.5 ""; do
  sed "s/echo 29.0.0; exit 0/echo '$version'; [ -n '$version' ]; exit/" /tmp/docker.good >/usr/local/bin/docker
  stack '{}'; gate
  [[ $rc -eq 1 && "${out%%$'\n'*}" == "outbound access"$'\t'* ]] || fail "Docker '$version' was not refused (exit $rc): $out"
  grep -qx -- "[[:space:]]*${version:-0}" <<<"$out" || fail "the gate did not pass on Docker '$version': $out"
done
cp /tmp/docker.good /usr/local/bin/docker
gate; [[ $rc -eq 0 ]] || fail "Docker 29 was refused (exit $rc): $out"
ok "an old Docker, and one that gives no version, are refused"
printf 'import sys\nsys.exit(0)\n' >"$rel/scaffold/docker/render-egress.py"

# Warn mode, the default: nothing is refused, and one alert names each service
# and the entry that would excuse it, repeated only when the findings change.
rm -f /etc/vps-scaffold/stack-gate-mode /etc/vps-scaffold/stack-exceptions.json
mkdir -p /var/lib/vps-deploy
rm -f /var/lib/vps-deploy/stack-gate-warned
cat >/usr/local/bin/vps-notify <<'N'
#!/bin/sh
printf 'ALERT %s\n%s\n--\n' "$1" "$2" >>/tmp/notify.log
N
chmod 0755 /usr/local/bin/vps-notify
: >/tmp/notify.log
alerts() { grep -c '^ALERT' /tmp/notify.log || true; }
stack '{"user":"root"}'; gate
[[ $rc -eq 0 ]] || fail "warn mode refused a root service (exit $rc): $out"
[[ "$(alerts)" == 1 ]] || fail "warn mode did not send one alert: $(cat /tmp/notify.log)"
grep -q 'deploy-web-1' /tmp/notify.log || fail "the alert does not name the service: $(cat /tmp/notify.log)"
grep -qF '"deploy-web-1@app": [non_root]' /tmp/notify.log || fail "the alert does not give the exact entry: $(cat /tmp/notify.log)"
ok "warn mode refuses nothing and alerts with the exact exception entry"
gate; [[ "$(alerts)" == 1 ]] || fail "the same findings alerted twice"
stack '{"image":"named:1","user":"zero"}'; gate
[[ $rc -eq 0 && "$(alerts)" == 2 ]] && grep -qF '"deploy-web-1@named": [non_root]' /tmp/notify.log || fail "warn mode did not alert for a name that stands for root (exit $rc): $out"
ok "warn mode alerts for a name that stands for root"
stack '{"user":"root"}'; gate; : >/tmp/notify.log; printf 'ALERT\n' >/tmp/notify.log
# A refusal after a warning still leads with its own title.
sed -i 's/sys.exit(0)/print("on board_proxy"); sys.exit(1)/' "$rel/scaffold/docker/render-app-uids.py"
gate
[[ $rc -eq 1 && "${out%%$'\n'*}" == "volume owners"$'\t'* ]] || fail "a warning hides the refusal that follows it (exit $rc): $out"
sed -i 's/print("on board_proxy"); sys.exit(1)/sys.exit(0)/' "$rel/scaffold/docker/render-app-uids.py"
ok "a refusal after a warning is still read as that refusal"
stack '{"user":"0:0","image":"other"}'; gate; [[ $rc -eq 0 && "$(alerts)" == 2 ]] || fail "new findings did not alert (exit $rc)"
ok "an alert is repeated only when the findings change"
stack '{}'; gate; [[ $rc -eq 0 ]] || fail "a clean stack in warn mode (exit $rc): $out"
[[ ! -e /var/lib/vps-deploy/stack-gate-warned ]] || fail "a clean stack left the warning record"
ok "a clean stack clears the record"
mv /usr/local/lib/vps-scaffold/check-compose-hardening.py /tmp/check.hold
stack '{}'; gate; [[ $rc -eq 2 ]] || fail "warn mode did not stop on a missing checker (exit $rc)"
mv /tmp/check.hold /usr/local/lib/vps-scaffold/check-compose-hardening.py
ok "warn mode stops as well when the checker is missing"
mv /usr/local/lib/vps-scaffold/compose-bin /tmp/bin.hold
gate; [[ $rc -eq 2 && "$out" == *"run the host play"* ]] || fail "a missing launcher was not named (exit $rc): $out"
mv /tmp/bin.hold /usr/local/lib/vps-scaffold/compose-bin
for old in vps-compose-project check-compose-hardening.py; do
  cp -p /usr/local/lib/vps-scaffold/$old /tmp/new.hold
  if [[ $old == vps-* ]]; then printf '#!/bin/sh\nexit 1\n' >/usr/local/lib/vps-scaffold/$old; else sed -i 's/"settings"/"later"/' /usr/local/lib/vps-scaffold/$old; fi
  gate; [[ $rc -eq 2 && "$out" == *"older than this gate"*"run the host play"* ]] || fail "an old $old was not named (exit $rc): $out"
  cp -p /tmp/new.hold /usr/local/lib/vps-scaffold/$old
done
ok "a missing or old launcher, or an old checker, stops the gate, which says what to run"

# The Compose settings, still in warn mode: only known ones pass.
setting_refused() {  # setting_refused SETTING 'extra JSON' ['top-level JSON']
  python3 - "$hardened" "$2" "${3:-"{}"}" >/tmp/stack.json <<'PY'
import json, sys
svc, extra, top = map(json.loads, sys.argv[1:])
svc.update(extra)
print(json.dumps({**top, "services": {"web": svc}}))
PY
  gate
  [[ $rc -eq 1 && "${out%%$'\n'*}" == "Compose settings"$'\t'* ]] || fail "$1 was not refused in warn mode (exit $rc): $out"
  grep -qF "$1" <<<"$out" || fail "the refusal does not name $1: $out"
  ok "the setting $1 is refused in warn mode"
}
# Each setting of a service in Compose's reference that the gate does not
# accept, and one that does not exist yet.
for setting in annotations attach blkio_config build configs container_name cpu_count cpu_percent cpu_period cpu_quota \
    cpu_rt_period cpu_rt_runtime cpu_shares cpuset credential_spec develop dns dns_opt dns_search domainname env_file \
    extends external_links gpus isolation label_file links mac_address mem_swappiness memswap_limit models platform \
    post_start pre_stop provider runtime scale secrets stdin_open storage_opt tty ulimits use_api_socket a_later_setting; do
  setting_refused "web: $setting" "{\"$setting\":\"x\"}"
done
setting_refused "web: a_later_setting" '{"a_later_setting":false}'
for user in 00 +0 -1 " 0" 0x0 01000 10001:00 10001:+0 10001:; do
  setting_refused "web: user \"$user\" (user and group must be plain numbers or names" "{\"user\":\"$user\"}"
done
setting_refused "web: privileged" '{"privileged":true}'
setting_refused "web: devices" '{"devices":["/dev/sda"]}'
setting_refused "web: pid" '{"pid":"host"}'
setting_refused "web: group_add" '{"group_add":["0"]}'
setting_refused "web: volumes" '{"volumes":[{"type":"bind","source":"/var/run/docker.sock","target":"/s"}]}'
setting_refused "volumes.type: image" '{"volumes":[{"type":"image","source":"x","target":"/s"}]}'
setting_refused "volumes.bind.propagation: rshared" '{"volumes":[{"type":"bind","source":"/a","target":"/s","bind":{"propagation":"rshared"}}]}'
setting_refused "logging.driver: syslog" '{"logging":{"driver":"syslog"}}'
setting_refused "networks.driver_opts" '{"networks":{"n":{"driver_opts":{"a":"b"}}}}'
setting_refused "deploy.resources.reservations.devices" '{"deploy":{"resources":{"reservations":{"devices":[{"count":1}]}}}}'
setting_refused "pull_policy: build" '{"pull_policy":"build"}'
setting_refused "the stack: secrets" '{}' '{"secrets":{"s":{"file":"/x"}}}'
setting_refused "the stack: configs" '{}' '{"configs":{"s":{"file":"/x"}}}'
setting_refused "the stack: models" '{}' '{"models":{"m":{"model":"x"}}}'
setting_refused "networks.n.driver: macvlan" '{}' '{"networks":{"n":{"driver":"macvlan"}}}'
setting_refused "networks.n.enable_ipv6" '{}' '{"networks":{"n":{"enable_ipv6":true}}}'
setting_refused "volumes.v.driver: other" '{}' '{"volumes":{"v":{"driver":"other"}}}'
for opts in '{"type":"overlay","device":"overlay","o":"lowerdir=/a,upperdir=/b,workdir=/c"}' '{"type":"none","o":"bind","device":"/a"}' \
    '{"type":"nfs","device":":/a","o":"addr=192.0.2.1"}'; do
  setting_refused "volumes.v.driver_opts" '{}' "{\"volumes\":{\"v\":{\"driver_opts\":$opts}}}"
done
passes "every setting that servers use" '{"command":["a"],"entrypoint":null,"environment":{"A":null},"expose":["80"],"init":true,
  "restart":"unless-stopped","labels":{"a":"b"},"logging":{"driver":"json-file","options":{"max-size":"1m"}},"mem_limit":"1","mem_reservation":"1",
  "pids_limit":9,"profiles":["jobs"],"tmpfs":["/tmp"],"working_dir":"/w","depends_on":{"db":{"condition":"service_healthy","required":true}},
  "healthcheck":{"test":["CMD","x"],"interval":"5s"},"networks":{"n":{"aliases":["q"],"ipv4_address":"192.0.2.4"},"m":null},
  "ports":[{"mode":"ingress","target":80,"published":"8080","protocol":"tcp"}],"cgroup_parent":"vps-noswap.slice","oom_score_adj":-5,
  "sysctls":{"net.ipv4.ip_forward":"0"},"extra_hosts":["a=192.0.2.2"],"stop_grace_period":"5s",
  "volumes":[{"type":"volume","source":"v","target":"/v","volume":{"nocopy":true}},{"type":"tmpfs","target":"/q","tmpfs":{"size":"1","mode":448}}]}'
cat >/etc/vps-scaffold/stack-exceptions.json <<'EOF'
{"deploy-web-1@app": ["privileged"]}
EOF
passes "a privileged service the inventory excepts, in warn mode" '{"privileged":true}'
setting_refused "web: a_later_setting" '{"privileged":true,"a_later_setting":"x"}'
rm -f /etc/vps-scaffold/stack-exceptions.json
# A service of a profile that is not active is in the second answer alone.
stack '{}'
printf '{"services":{"job":{"image":"x","profiles":["jobs"],"a_later_setting":true}}}' >/tmp/every.json
gate; rm -f /tmp/every.json
if [[ $rc -ne 1 ]] || ! grep -qF 'job: a_later_setting' <<<"$out"; then fail "a service of an inactive profile was not judged (exit $rc): $out"; fi
ok "a service of an inactive profile is judged"
# Every privilege but the root user is refused in warn mode as well.
for extra in '{"cap_add":["SYS_ADMIN"]}' '{"network_mode":"host"}' '{"security_opt":[]}' '{"cap_drop":[]}' \
    '{"security_opt":["no-new-privileges:true","seccomp=unconfined"]}' '{"sysctls":{"net.ipv4.ip_forward":"1"}}' \
    '{"cgroup_parent":"system.slice"}' '{"oom_score_adj":-1000}'; do
  setting_refused "web: 5" "$extra"
done
setting_refused "networks_own_names" '{"networks":{"n":null}}' '{"networks":{"n":{"external":true,"name":"other"}}}'
echo '{"deploy-web-1@app": ["cap_add_minimal"]}' >/etc/vps-scaffold/stack-exceptions.json
passes "a capability the inventory excepts, in warn mode" '{"cap_add":["SYS_ADMIN"]}'
echo '{"deploy-web-1@app": ["no_host_network", "no_sensitive_mounts", "binds_in_release", "no_group_add"]}' >/etc/vps-scaffold/stack-exceptions.json
setting_refused "web: 5" '{"network_mode":"host"}'
setting_refused "web: volumes" '{"volumes":[{"type":"bind","source":"/var/run/docker.sock","target":"/s"}]}'
setting_refused "web: group_add" '{"group_add":["0"]}'
rm -f /etc/vps-scaffold/stack-exceptions.json

# Each service is judged under its own name, whatever its container is called.
python3 - "$hardened" >/tmp/stack.json <<'PY'
import json, sys
a, b = json.loads(sys.argv[1]), json.loads(sys.argv[1])
a.update(container_name="deploy-web-1", a_later_setting="x")
print(json.dumps({"services": {"first": a, "web": b}}))
PY
gate
[[ $rc -eq 1 ]] && grep -qx 'first: a_later_setting' <<<"$out" && grep -qx 'first: container_name' <<<"$out" \
  || fail "a service with its container's name set was not judged (exit $rc): $out"
ok "a service that names its container is judged under the service's name"

# The paths in the release's own files, which the resolved stack does not show.
stack '{}'
mkdir -p "$rel/apps/one/sub" "$rel/apps/two" /srv/other
printf 'services: {}\n' | tee "$rel/apps/one/extra.yml" "$rel/apps/one/sub/more.yml" "$rel/apps/two/docker-compose.yml" /srv/other/x.yml >/dev/null
ln -s /srv/other "$rel/apps/one/link"
printf 'include:\n  - apps/one/docker-compose.yml\n  - path: apps/two/docker-compose.yml\n' >"$rel/docker-compose.yml"
path_case() {  # path_case NAME WANT(refused|passes) TEXT [WORDS], for apps/one's Compose file
  printf '%b\n' "$3" >"$rel/apps/one/docker-compose.yml"; gate
  if [[ "$2" == passes ]]; then [[ $rc -eq 0 ]] || fail "$1 was refused (exit $rc): $out"
  else [[ $rc -eq 1 && "${out%%$'\n'*}" == "Compose settings"$'\t'* ]] && grep -qF "the stack: ${4:-apps/one/}" <<<"${out//\'apps/apps}" || fail "$1 was not refused (exit $rc): $out"; fi
  ok "$1: $2"
}
path_case "files of the app's own folder" passes 'include:\n  - extra.yml\n  - { path: [./sub/more.yml, extra.yml], project_directory: ., env_file: .env }\nservices:\n  a:\n    extends: { file: extra.yml, service: b }\n    env_file: [.env, { path: sub/.env, required: false }]\n    labels: { on: 2024-13-45 }\n    environment: { A: "${B:-c}" }\n    volumes: ["data:/d", "./sub:/s:ro", "/v"]'
for text in '- /opt/deploy/apps/one/extra.yml' '- "${X:-extra.yml}"' '- ../two/docker-compose.yml' '- link/x.yml' '- link/../extra.yml' \
    '- { path: /opt/deploy/apps/one/extra.yml }' '- { path: [extra.yml, "$X"] }' '- { path: extra.yml, project_directory: /opt/deploy/apps/one }' \
    '- { path: extra.yml, project_directory: ../two }' '- { path: extra.yml, env_file: /opt/deploy/.env }' '- { path: extra.yml, env_file: [.env, "${X}"] }'; do
  path_case "include $text" refused "include:\\n  $text"
done
path_case "include on one line" refused 'include: [ "x-${X:-0}.yml" ]'
path_case "include in JSON" refused '{"include": ["/opt/deploy/apps/one/extra.yml"]}'
path_case "include by an alias" refused 'x-a: &a [ "/opt/deploy/apps/one/extra.yml" ]\ninclude: *a'
path_case "include by a merge key" refused 'x-a: &a { include: [ "/opt/deploy/apps/one/extra.yml" ] }\n<<: *a'
tag="$(printf /opt/deploy/apps/one/extra.yml | base64 -w0)"; mkdir -p "$rel/apps/one/$(dirname "$tag")"; echo 'services: {}' >"$rel/apps/one/$tag"
path_case "a value with a tag" refused "include: [ !!binary \"$tag\" ]"
path_case "a key with a tag" refused "!!binary \"$(printf include | base64)\": [ extra.yml ]"
for text in 'include: !override [ extra.yml ]' 'include: !reset []' 'include: ! [ extra.yml ]' 'services: { a: { image: !!str x } }' '%YAML 1.1\n---\nservices: {}' \
    '%TAG ! tag:example.org,2000:\n---\nservices: {}' 'services: {}\n# a\0302\0205#' 'services: {}\n# a\0342\0200\0250#' 'services: {}\n# a\0342\0200\0251#' \
    'services: {}\n# a\0357\0273\0277#' 'services: {}\n# a\0177' 'services: {}\n# a\01' 'services: {}\n# a\r# b'; do
  path_case "the text $text" refused "$text"
done
path_case "a byte order mark at the start, and Windows line ends" passes '\0357\0273\0277services: {}\r\n# a\r'
path_case "include in a second document" refused 'services: {}\n---\ninclude: [ /opt/deploy/apps/one/extra.yml ]'
path_case "extends" refused 'services: { a: { extends: { service: b, file: /opt/deploy/apps/one/extra.yml } } }'
path_case "env_file" refused 'services: { a: { env_file: /opt/deploy/apps/one/.env } }'
path_case "env_file in its long form" refused 'services: { a: { env_file: [ { path: "$X" } ] } }'
path_case "label_file" refused 'services: { a: { label_file: ../two/labels } }'
for source in '${X:+vv}${X-/}:/host:ro' '$X:/host' '${X:-a:b}:/host' '${X}'; do
  path_case "a volume $source" refused "services: { a: { volumes: [ \"$source\" ] } }"
done
path_case "a volume in its long form" refused 'services: { a: { volumes: [ { type: bind, source: "${X}", target: /x } ] } }'
path_case "a volume whose options hold a variable" refused 'services: {}\nvolumes: { v: { driver_opts: { device: "${X}" } } }'
mkdir -p /opt/old; echo P=x >/opt/old/toggle.env; ln -s /opt/old/toggle.env "$rel/apps/one/sub/.env"
path_case "a .env link beside an included file" refused 'include: [ sub/more.yml ]'
rm -rf "$rel/apps/one/sub/.env" /opt/old
path_case "a file that is not there" refused 'include: [ sub/none.yml ]'
# A container may not write to what the deploy reads again.
bound() {  # bound SOURCE [MORE]: the resolved service mounts apps/one/SOURCE
  stack "{\"volumes\":[{\"type\":\"bind\",\"source\":\"$rel/apps/one$1\",\"target\":\"/x\"${2:-}}]}"
}
mkdir -p "$rel/apps/one"/{data,conf}; echo a >"$rel/apps/one/data/sites.yaml"; echo 'services: {}' >"$rel/apps/one/data/more.yml"; echo b >"$rel/apps/one/conf/b.txt"
uses='include: [ data/more.yml ]\nservices: { a: { env_file: [ settings.txt ] } }'
echo A=1 >"$rel/apps/one/settings.txt"
for source in "" /docker-compose.yml /data /data/more.yml /settings.txt; do
  bound "$source"; path_case "a writable mount of apps/one$source" refused "$uses" 'web may write to'
  bound "$source" ',"read_only":true'; path_case "a read-only mount of apps/one$source" passes "$uses"
done
bound /data/sites.yaml; path_case "a writable mount of one file beside them" passes "$uses"
bound /conf; path_case "a writable mount of a folder without them" passes "$uses"
for name in .env deploy.sh one.caddy docker-compose.override.yml; do
  echo x >"$rel/apps/one/conf/$name"; path_case "a writable mount of a folder with $name" refused "$uses" 'web may write to'; rm "$rel/apps/one/conf/$name"
done
# Nor may it write to a folder on the way to the source of another mount.
two() {  # two WRITABLE OTHER [KIND]: job may write to the first and web mounts the second, read-only
  python3 - "$hardened" "$rel/apps/one" "$@" >/tmp/two.json <<'PY'
import json, sys
svc, base, first, second, *kind = sys.argv[1:]
def service(source, ro):
    return json.loads(svc) | {"volumes": [{"type": "bind", "source": base + source, "target": "/x", "read_only": ro}]}
doc = {"services": {"job": service(first, False), "web": service(second, True)}}
if kind:
    which, ro = ("job", False) if kind[0] == "writable" else ("web", True)
    source = first if which == "job" else second
    doc["services"][which]["volumes"] = [{"type": "volume", "source": "v", "target": "/x", "read_only": ro}]
    doc["volumes"] = {"v": {"driver_opts": {"type": "none", "o": "bind", "device": base + source}}}
print(json.dumps(doc))
PY
  mv /tmp/two.json /tmp/stack.json
}
mkdir -p "$rel/apps/one"/{store/sub/deep,store2,apart}; ln -s ../apart "$rel/apps/one/store/hop"; ln -s store/hop "$rel/apps/one/start"
for pair in "/store /store/sub" "/store /store/sub/deep" "/store /store/none"; do
  two "${pair% *}" "${pair#* }"; path_case "a writable folder and a mount: $pair" refused "services: {}" 'job may write to apps/one/store, which holds'
done
two /store /store/sub writable; path_case "a writable volume that binds a folder on the way" refused "services: {}" 'job may write to apps/one/store'
two /store /store/sub other; path_case "a volume that binds a folder inside a writable one" refused "services: {}" 'job may write to apps/one/store'
for pair in "/store /store" "/store /store2" "/store/sub /store" "/apart /store/sub"; do two "${pair% *}" "${pair#* }"; path_case "mounts that stand apart: $pair" passes "services: {}"; done
# No part of a path may be a link, as the path is written.
ln -s loop/loop "$rel/apps/one/loop"; ln -s store/sub/.. "$rel/apps/one/back"; ln -s . "$rel/apps/one/here"
for source in /store/hop /start /back /loop /here/store2; do
  two /store2 "$source"; path_case "a mount through a link: $source" refused "services: {}" "apps/one/"
  grep -q 'is a link' <<<"$out" || fail "the refusal of $source names no link: $out"
done
two /store2 /start other; path_case "a volume that binds a link" refused "services: {}" "apps/one/start' is a link. Name the file or folder itself."
stack '{}'
echo 'services: {}' >"$rel/apps/one/part.txt"; echo A=1 >"$rel/apps/one/part.env"
ln -s store/sub/../../part.txt "$rel/apps/one/begin.txt"; ln -s part.env "$rel/apps/one/begin.env"; ln -s ../part.env "$rel/apps/one/sub/.env"
for text in 'include: [ begin.txt ]' 'include: [ here/part.txt ]' 'include: [ start/../part.txt ]' 'include: [ { path: part.txt, env_file: begin.env } ]' \
    'include: [ { path: part.txt, project_directory: here } ]' 'services: { a: { extends: { file: begin.txt, service: b } } }' \
    'services: { a: { env_file: begin.env } }' 'services: { a: { label_file: here/part.env } }' 'services: { a: { volumes: [ "./start/../store2:/x:ro" ] } }' \
    'services: { a: { volumes: [ { type: bind, source: start/../store2, target: /x } ] } }' 'volumes: { v: { driver_opts: { type: none, o: bind, device: ./start/../store2 } } }' \
    'include: [ { path: [ part.txt ], project_directory: sub } ]'; do
  path_case "a link in $text" refused "$text" "apps/one/"
  grep -q 'is a link' <<<"$out" || fail "the refusal of $text names no link: $out"
done
path_case "a named volume with the name of a link" passes 'services: { a: { volumes: [ "start:/x" ] } }'
ln -s part.env "$rel/apps/one/.env"; path_case "an app's .env that is a link" refused "services: {}" "apps/one/.env' is a link"; rm "$rel/apps/one/.env"
for file in .env docker-compose.yml apps/one/docker-compose.yml; do
  [[ -e "$rel/$file" ]] || echo A=1 >"$rel/$file"
  path_case "nothing" passes "services: {}" >/dev/null
  mv "$rel/$file" "$rel/$file.txt"; ln -s "${file##*/}.txt" "$rel/$file"; gate
  [[ $rc -eq 1 ]] && grep -qF "the stack: '$file' is a link. Name the file or folder itself." <<<"$out" || fail "$file was read through a link (exit $rc): $out"
  rm "$rel/$file"; mv "$rel/$file.txt" "$rel/$file"
done
rm "$rel/.env"
ok "a Compose file and a .env file that are links are refused"
rm -r "$rel/apps/one"/{part.txt,part.env,begin.txt,begin.env,back,here,sub/.env}
rm -r "$rel/apps/one"/{store,store2,apart,start,loop}
python3 - "$hardened" "$rel/apps/one" >/tmp/stack.json <<'PY'
import json, sys
svc = json.loads(sys.argv[1]) | {"volumes": [{"type": "volume", "source": "v", "target": "/x"}]}
print(json.dumps({"services": {"web": svc}, "volumes": {"v": {"driver_opts": {"type": "none", "o": "bind", "device": sys.argv[2]}}}}))
PY
path_case "a volume that binds the app's folder" refused "$uses" 'web may write to'
stack '{}'
path_case "a file that is not YAML" refused 'services: { a: ['
printf 'include: [ /opt/deploy/x.yml ]\n' >"$rel/apps/one/sub/more.yml"
path_case "a file that an included file names" refused 'include: [ sub/more.yml ]'
rm -rf "$rel/apps" /srv/other; printf 'services: {}\n' >"$rel/docker-compose.yml"

# A rollback that a person runs goes on with an alert, for these alone.
rolled() { rc=0; : >/tmp/notify.log; out="$(VPS_DEPLOY_ACTION=rollback /usr/local/sbin/vps-deploy-stack-gate "$rel" 2>&1)" || rc=$?; }
stack '{"a_later_setting":"x","cap_add":["SYS_ADMIN"]}'; rolled
[[ $rc -eq 0 ]] && grep -q 'web: a_later_setting' /tmp/notify.log || fail "a rollback was refused, or sent no alert (exit $rc): $out"
echo enforce >/etc/vps-scaffold/stack-gate-mode
rolled; [[ $rc -eq 1 && "${out%%$'\n'*}" == "container privileges"$'\t'* ]] || fail "enforce mode did not refuse a rollback's privileges (exit $rc): $out"
stack '{"a_later_setting":"x"}'; rolled; [[ $rc -eq 0 ]] || fail "a rollback was refused for a setting (exit $rc): $out"
gate; [[ $rc -eq 1 ]] || fail "a deploy passed with a setting that is not known (exit $rc)"
ok "a rollback that a person runs is warned about its settings, and its privileges are judged as the mode says"

stack '{"privileged":true}'; gate; [[ $rc -eq 1 ]] || fail "enforce mode did not refuse (exit $rc)"
ok "enforce mode refuses"

echo "all stack gate tests passed"
