#!/usr/bin/env bash
# Checks for scripts/server/new-server, run by CI and by hand:
#
#   bash scripts/tests/test-new-server.sh
#
# Each case runs in a scratch server repository shaped like Theatre (the
# scaffold is this checkout, linked in as scaffold/), with HOME, git's global
# settings and the SSH folder in a scratch folder, and with stubs on PATH for
# ssh, ssh-keyscan, gh and the Ansible commands. Hetzner is a local stub API, so
# nothing is spent. It checks:
#   - the questions, the example and both JSON Schemas; the shipped example
#     passes check once its placeholders are filled, and fails with every
#     problem listed at once while they are not;
#   - run --dry-run from a fixed answers file writes an inventory that passes
#     check-inventory.sh and matches the golden file, and creates nothing else;
#   - every --json line matches the events schema, and the last is the result;
#   - flags override the answers file, which overrides the defaults;
#   - a missing answer with no terminal, or with --json, stops at once with
#     answer-missing and the missing ids; an invalid answer stops with
#     answer-invalid; in both cases nothing is created;
#   - a real run stops for the recovery key, even when --recovery-key-stored
#     is given on the run that makes it, and deletes nothing; the next run
#     with the flag resumes and stops for the mail password, which a person
#     types unseen at a terminal; the run then commits signed, shows the DNS
#     records that are missing, and goes on to provision.sh without them; a
#     third run repeats nothing;
#   - email needs a service; a refused mail password is asked for again, and
#     no email is sent; Amazon SES needs no bounce alerts;
#   - a token file, the AWS sign-in, its region and Amazon SES are checked
#     before a server is bought, and in a dry run;
#   - each template app that holds data gets its backup settings, encrypted,
#     and a repository password that a later run keeps;
#   - health data needs an encrypted disk in every country, and an Australian
#     region only under Australian rules;
#   - new-server refuses to start over changes it did not make to the files
#     it writes, and pushes only through provision's guard: a commit with its
#     subject that changes another file is refused and nothing is pushed;
#     its own commit reaches origin's main by its SHA;
#   - a protected main uses the review branch. Unreadable protection stops
#     the run before a server is bought;
#   - a stale known_hosts entry for the address stops with host-key-mismatch;
#   - the admin key has a passphrase, held only by the (stubbed) keychain and
#     never written to a file: while it is in use, no file under the work
#     directory holds it;
#   - outside a test run, loopback, private and documentation addresses are
#     refused;
#   - Hetzner creation is stubbed: one server, labelled, its host key handed
#     over in cloud-init and pinned; a rerun creates no second server; a token
#     file others can read is refused;
#   - no secret (the generated ones, the Hetzner token) reaches an argument list or the output; git, openssl, age-keygen,
#     ssh-keygen, bash and python3 are logged as well as the stubs.
# Needs git, ssh-keygen, python3 with PyYAML, sops 3.12 or later, age 1.3 or
# later, openssl, and htpasswd or Python's bcrypt. No network.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
golden="$here/scripts/tests/fixtures/new-server/inventory.golden.yml"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
apipid="" dnspid=""
cleanup() { if [[ -n "${box:-}" ]]; then docker stop -t 1 "$box" >/dev/null 2>&1 || true; fi; if [[ -n "$dnspid" ]]; then kill "$dnspid" 2>/dev/null || true; fi; if [[ -n "$apipid" ]]; then kill "$apipid" 2>/dev/null || true; wait "$apipid" 2>/dev/null || true; fi; rm -rf "$work"; }
trap cleanup EXIT; [[ -z "${KEEP:-}" ]] || { trap - EXIT; echo "work: $work"; }
stubs="$work/bin" log="$work/argv.log"
mkdir -p "$stubs" "$work/home/.ssh"
chmod 700 "$work/home/.ssh"
: > "$log"
export HOME="$work/home" NEW_SERVER_SSH_DIR="$work/home/.ssh"
export GIT_CONFIG_GLOBAL="$work/gitconfig" GIT_CONFIG_NOSYSTEM=1
export SOPS_AGE_KEY_FILE="$work/home/.config/sops/age/keys.txt"
export NEW_SERVER_POLL_SECS=0.1 NEW_SERVER_WAIT_SECS=10 NEW_SERVER_SSH_WAIT_SECS=10
# A test run: documentation addresses and a local Hetzner stub are allowed,
# and the admin key takes the keychain path whatever the platform.
export NEW_SERVER_TEST=1 NEW_SERVER_TEST_KEYCHAIN=1
unset HCLOUD_TOKEN_FILE SSH_AUTH_SOCK || true
git config --global init.defaultBranch main

# --- stubs: every call is logged with its arguments --------------------------
real_sops="$(command -v sops)"
# A disposable age recipient lets the scratch repositories start with an
# encrypted dotenv containing synthetic log-export settings.
age-keygen -o "$work/coverage.age" 2>/dev/null
coverage_recipient="$(age-keygen -y "$work/coverage.age")"
write_coverage_fixture() {
  {
    printf 'log_export_aws_access_key_id=fixture-id\nlog_export_aws_secret_access_key=fixture-value\n'
    case "$1" in
      coverage) ;;
      host-policy) printf 'deploy_trust_github_merges=off\n' ;;
      cloudwatch-only)
        printf 'notify_heartbeat_aws_access_key_id=fixture-heartbeat-id\nnotify_heartbeat_aws_secret_access_key=fixture-heartbeat-value\n'
        ;;
      duplicate) printf 'notify_ntfy_url=%s\n' "$2" ;;
      *) printf 'notify_deadman_url=%s\n' "$2" ;;
    esac
  } | "$real_sops" --config /dev/null --encrypt --age "$coverage_recipient" \
      --input-type dotenv --output-type dotenv /dev/stdin > "$work/$1.sops"
}
write_coverage_fixture coverage ""
write_coverage_fixture host-policy ""
write_coverage_fixture cloudwatch-only ""
write_coverage_fixture empty-monitor ""
write_coverage_fixture duplicate "https://monitor.example.test/private-ping"
write_coverage_fixture inside "https://127.0.0.1/private-ping"
write_coverage_fixture outside "https://monitor.example.test/private-ping"
cat > "$stubs/sops" <<EOF
#!/usr/bin/env bash
printf 'sops %s\n' "\$*" >> "$log"
SOPS_AGE_KEY="\$(cat "$work/coverage.age")" exec "$real_sops" "\$@"
EOF
# gh: admin of the repository, with the branch endpoint response supplied below.
cat > "$stubs/gh" <<EOF
#!/usr/bin/env bash
printf 'gh %s\n' "\$*" >> "$log"
case "\$1 \$2" in
  "api repos/example/server-clinic") echo true; exit 0 ;;
  "api repos/example/server-clinic/branches/main")
    if [[ -e "$work/protected" ]]; then cat "$work/protected"; else echo false; fi
    exit 0 ;;
esac
exit 0
EOF
# ssh-add: a stand-in agent and keychain. A key added through SSH_ASKPASS is
# checked against the passphrase the helper gives, which is noted for the
# leak scan; --apple-use-keychain keeps it in the stand-in keychain, from
# which a later add with no person (SSH_ASKPASS_REQUIRE=never) loads it.
real_keygen="$(command -v ssh-keygen)"
cat > "$stubs/ssh-add" <<EOF
#!/usr/bin/env bash
printf 'ssh-add %s\n' "\$*" >> "$log"
if [[ "\$1" == -L ]]; then cat "$work/agent-keys" 2>/dev/null; exit 0; fi
key="\${*: -1}"
pub="\$(cut -d' ' -f1,2 "\$key.pub" 2>/dev/null || "$real_keygen" -y -P '' -f "\$key" 2>/dev/null)"
if [[ "\${SSH_ASKPASS_REQUIRE:-}" == force && -n "\${SSH_ASKPASS:-}" ]]; then
  pass="\$("\$SSH_ASKPASS")"
  "$real_keygen" -y -P "\$pass" -f "\$key" > "$work/added.pub" 2>/dev/null || { echo "bad passphrase" >&2; exit 1; }
  # While the helper is live, no file under the work directory (the repo,
  # its git directory, HOME, the logs) may hold the passphrase. Only the
  # names of any files that do are noted, never the passphrase.
  [[ \${#pass} -ge 32 ]] && echo "\${#pass}" > "$work/admin-pass-length"
  grep -rlF -- "\$pass" "$work" > "$work/admin-pass-files" 2>/dev/null || true
  pub="\$(cut -d' ' -f1,2 "$work/added.pub")"
  [[ " \$* " == *" --apple-use-keychain "* ]] && echo "\$pub" >> "$work/keychain"
elif ! grep -qxF "\$pub" "$work/keychain" 2>/dev/null; then
  echo "no passphrase in the keychain" >&2; exit 1
fi
echo "\$pub" >> "$work/agent-keys"
EOF
# ssh: -G answers with the scratch known_hosts; any other call succeeds,
# reading what it is given on stdin.
cat > "$stubs/ssh" <<EOF
#!/usr/bin/env bash
printf 'ssh %s\n' "\$*" >> "$log"
if [[ "\$1" == -G ]]; then printf 'hostname %s\nuserknownhostsfile %s\n' "\$2" "$work/home/.ssh/known_hosts"; exit 0; fi
[[ -t 0 ]] || cat > /dev/null
exit 0
EOF
# ssh-keyscan: the key the Hetzner stub was handed, or a fixed key.
ssh-keygen -q -t ed25519 -N '' -C host -f "$work/fixed-host-key"
cat > "$stubs/ssh-keyscan" <<EOF
#!/usr/bin/env bash
printf 'ssh-keyscan %s\n' "\$*" >> "$log"
ip="\${*: -1}"
if [[ -s "$work/handed-host-key.pub" ]]; then k="\$(cat "$work/handed-host-key.pub")"; else k="\$(cut -d' ' -f1,2 "$work/fixed-host-key.pub")"; fi
printf '%s %s\n' "\$ip" "\$k"
EOF
# No public DNS service is asked. A stand-in on the loopback address says that
# no name has a record, or gives the address in dns-in-use for every A lookup.
python3 - "$work" <<'PY' &
import os, socket, sys
work = sys.argv[1]
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.1", 0))
with open(work + "/dns-port.new", "w") as f:
    f.write(str(s.getsockname()[1]))
os.replace(work + "/dns-port.new", work + "/dns-port")
while True:
    msg, addr = s.recvfrom(512)
    end = msg.index(b"\0", 12) + 5
    rr = b""
    if msg[end - 4:end - 2] == b"\0\1" and os.path.exists(work + "/dns-in-use"):
        rr = b"\xc0\x0c\0\1\0\1\0\0\0\x3c\0\4" + socket.inet_aton(open(work + "/dns-in-use").read().strip())
    s.sendto(msg[:2] + b"\x81\x80\0\1" + bytes([0, bool(rr)]) + b"\0\0\0\0" + msg[12:end] + rr, addr)
PY
dnspid=$!
for _ in $(seq 100); do [[ -s "$work/dns-port" ]] && break; sleep 0.1; done
BACKBAR_DNS_RESOLVERS="127.0.0.1:$(cat "$work/dns-port")"
export BACKBAR_DNS_RESOLVERS
# aws: temporary credentials, and an empty answer to every other call. A name
# in aws-refuses makes that call fail.
cat > "$stubs/aws" <<EOF
#!/usr/bin/env bash
printf 'aws %s\n' "\$*" >> "$log"
if grep -qxF "\$1 \$2" "$work/aws-refuses" 2>/dev/null; then echo "AccessDenied: the stub refused \$2" >&2; exit 255; fi
if [[ "\$1 \$2" == "configure export-credentials" ]]; then echo '{"Version": 1, "AccessKeyId": "ASIASTUB", "SecretAccessKey": "s", "SessionToken": "t"}'; else echo '{}'; fi
EOF
for t in ansible-playbook ansible-galaxy; do
  printf '#!/usr/bin/env bash\nprintf "%s %%s\\n" "$*" >> "%s"\nexit 0\n' "$t" "$log" > "$stubs/$t"
done
# The real tools, logged on the way through. /bin/sh, so that the bash
# wrapper does not call itself.
for t in git openssl age-keygen ssh-keygen bash python3; do
  real="$(command -v "$t")"
  printf '#!/bin/sh\nprintf "%s %%s\\n" "$*" >> "%s"\nexec "%s" "$@"\n' "$t" "$log" "$real" > "$stubs/$t"
done
chmod +x "$stubs"/*
export PATH="$stubs:$PATH"

# A signing key with no passphrase, so the tests sign without an agent.
ssh-keygen -q -t ed25519 -N '' -C signer -f "$work/sign"

# --- a scratch server repository shaped like Theatre --------------------------
make_repo() {
  local r="$1" origin="$1.origin.git" coverage="${2:-full}" alias="${3:-clinic-example-test}"
  mkdir -p "$r/ansible" "$r/secrets/host"
  if [[ "$coverage" != fresh ]]; then
    {
      printf 'all:\n  children:\n    servers:\n      hosts:\n        %s:\n' "$alias"
      if [[ "$coverage" == missing-logs ]]; then
        printf '          log_export_accept_none: true\n'
      elif [[ "$coverage" == example-logs ]]; then
        printf '          log_export_s3_uri: "s3://YOUR_BUCKET/logs"\n'
        cp "$work/coverage.sops" "$r/secrets/host/vars.env.sops"
      else
        printf '          log_export_s3_uri: "s3://fixture-offhost-logs/clinic"\n'
        case "$coverage" in
          missing-settings) ;;
          cloudwatch-with-ip) cp "$work/cloudwatch-only.sops" "$r/secrets/host/vars.env.sops" ;;
          inside|outside|empty-monitor|duplicate|cloudwatch-only|host-policy) cp "$work/$coverage.sops" "$r/secrets/host/vars.env.sops" ;;
          *) cp "$work/coverage.sops" "$r/secrets/host/vars.env.sops" ;;
        esac
      fi
      case "$coverage" in
        empty-merge-trust) printf '          deploy_trust_github_merges: ""
' ;;
        no-merge-trust) printf '          deploy_trust_github_merges: false\n' ;;
        disabled-logs) printf '          log_export_enabled: false\n' ;;
        missing-heartbeat|cloudwatch-only) printf '          log_export_enabled: "on"\n' ;;
        quoted-cloudwatch) printf '          notify_heartbeat_cloudwatch: "1"\n' ;;
      esac
      case "$coverage" in
        cloudwatch-only) printf '          notify_heartbeat_cloudwatch: "on"\n' ;;
        incomplete-cloudwatch) printf '          notify_heartbeat_cloudwatch: true\n' ;;
        cloudwatch-with-ip) printf '          notify_heartbeat_cloudwatch: true\n          notify_deadman_url: "https://1.1.1.1/check"\n' ;;
        example-monitor) printf '          notify_deadman_url: "https://monitor.example.test/REPLACE"\n' ;;
        public-ip) printf '          notify_deadman_url: "https://1.1.1.1/check"\n' ;;
        local-monitor) printf '          notify_deadman_url: "https://127.0.0.1/ping"\n' ;;
        same-server) printf '          notify_deadman_url: "https://status.clinic.example.test/ping"\n' ;;
        missing-heartbeat) printf '          notify_deadman_accept_none: true\n' ;;
        inside|outside|empty-monitor) ;;
        *) printf '          notify_deadman_url: "https://monitor.example.test/ping/clinic"\n' ;;
      esac
    } > "$r/ansible/inventory.yml"
  fi
  mkdir -p "$r/apps/auth" "$r/backup/services"
  : > "$r/apps/auth/docker-compose.yml"
  printf 'SERVICE_NAME=ntfy\nRESTIC_REPOSITORY=\nRESTIC_PASSWORD=\nDB_NAME=\nBACKUP_PATHS=/var/lib/docker/volumes/deploy_ntfy_lib/_data\nSQLITE_SNAPSHOT=true\nOPTIONAL=false\n' \
    > "$r/backup/services/ntfy.env.example"
  if [[ "$coverage" != fresh && "$coverage" != missing-backup ]]; then
    mkdir -p "$r/secrets/backup/services"
    cp "$work/coverage.sops" "$r/secrets/backup/config.env.sops"
    cp "$work/coverage.sops" "$r/secrets/backup/services/ntfy.env.sops"
  fi
  mkdir -p "$r/scripts" "$r/apps/ntfy" "$r/apps/holding" "$r/.generated/caddy" "$r/ansible" "$r/secrets"
  ln -s "$here" "$r/scaffold"
  cp "$here/server-files/scripts/new-server" "$r/scripts/new-server"
  printf -- '---\ninclude:\n  - scaffold/docker/caddy.base.yml\n  - apps/ntfy/docker-compose.yml\n' > "$r/docker-compose.yml"
  printf 'services: {}\n' > "$r/apps/ntfy/docker-compose.yml"
  # shellcheck disable=SC2016  # the renderer's own placeholder
  printf '# Generated\n{$DOMAIN}\tpublic\ta holding page\n' > "$r/.generated/caddy/route-access.tsv"
  printf 'ansible/hosts\nreports/\n' > "$r/.gitignore"
  if [[ "$coverage" == same-server ]]; then
    # shellcheck disable=SC2016  # the renderer's placeholder
    printf 'status.{$DOMAIN}\tpublic\tlocal status\n' >> "$r/.generated/caddy/route-access.tsv"
  fi
  cat > "$r/.sops.yaml" <<'EOF'
creation_rules:
  - path_regex: ^secrets/recovery\.sops$
    age: >-
      <owner public key>,
      <recovery public key>
  - path_regex: ^secrets/.*\.sops$
    age: >-
      <owner public key>,
      <recovery public key>
EOF
  git -C "$r" init -q
  git -C "$r" config user.email owner@example.test
  git -C "$r" config user.name Owner
  git -C "$r" config gpg.format ssh
  git -C "$r" config user.signingkey "$work/sign"
  git -C "$r" config commit.gpgsign true
  git -C "$r" add -A
  git -C "$r" commit -q -m "Theatre"
  git init -q --bare "$origin"
  git -C "$r" remote add origin git@github.com:example/server-clinic.git
  git -C "$r" config "url.$origin.insteadOf" git@github.com:example/server-clinic.git
  git -C "$r" push -q origin HEAD:refs/heads/main
}

ns() { python3 "$here/scripts/server/new-server" "$@"; }

# A minimal JSON Schema validator for the keywords the two schemas use, so the
# test needs no jsonschema package; with jsonschema installed, each schema is
# also checked as a schema.
cat > "$work/validate.py" <<'PY'
import json, re, sys
def ok(s, v):
    if s is True: return True
    t = s.get("type")
    if t:
        types = {"object": dict, "array": list, "string": str, "boolean": bool}
        if not isinstance(v, types[t]) or (t != "boolean" and isinstance(v, bool)): return False
    if "const" in s and v != s["const"]: return False
    if "enum" in s and v not in s["enum"]: return False
    if "pattern" in s and isinstance(v, str) and not re.search(s["pattern"], v): return False
    if "minLength" in s and isinstance(v, str) and len(v) < s["minLength"]: return False
    if isinstance(v, dict):
        if any(k not in v for k in s.get("required", [])): return False
        props = s.get("properties", {})
        for k, x in v.items():
            if k in props:
                if not ok(props[k], x): return False
            elif s.get("additionalProperties") is False: return False
    if isinstance(v, list) and "items" in s and not all(ok(s["items"], x) for x in v): return False
    for sub in s.get("allOf", []):
        if not ok(sub, v): return False
    if "if" in s and ok(s["if"], v) and not ok(s.get("then", True), v): return False
    if "oneOf" in s and sum(ok(x, v) for x in s["oneOf"]) != 1: return False
    return True
schema = json.load(open(sys.argv[1]))
try:
    import jsonschema
    jsonschema.Draft202012Validator.check_schema(schema)
except ImportError:
    pass
bad = 0
for path in sys.argv[2:]:
    if path.endswith(".jsonl"):
        docs = [json.loads(l) for l in open(path) if l.strip()]
    else:
        import yaml
        docs = [yaml.safe_load(open(path))]
    for d in docs:
        if not ok(schema, d):
            print("does not match:", json.dumps(d)); bad += 1
sys.exit(1 if bad else 0)
PY

# --- the questions, the example and the schemas ---------------------------------
ns questions --json > "$work/questions.json"
python3 - "$work/questions.json" <<'PY' && ok "questions --json lists each question with its id, prompt, kind, default, pattern, help and secret: false" || bad "questions --json has every field"
import json, sys
qs = json.load(open(sys.argv[1]))["questions"]
need = {"id", "flag", "prompt", "kind", "required", "default", "pattern", "secret", "when", "help"}
assert qs and all(need <= set(q) and q["secret"] is False for q in qs)
ids = [q["id"] for q in qs]
for i in ("domain", "owner_email", "data_class", "server", "ip", "location", "type", "aws_profile"):
    assert i in ids, i
assert all(q.get("choices") for q in qs if q["kind"] == "choice")
PY
ns schema > "$work/answers.schema.json"
ns schema --events > "$work/events.schema.json"
ns example > "$work/example.yaml"
cp "$work/example.yaml" "$work/filled.yaml"
python3 - "$work/filled.yaml" <<'PY'
import re, sys
p = sys.argv[1]
s = open(p).read()
fill = {"domain": "clinic.example.test", "owner_email": "owner@example.test", "server": "existing", "ip": "192.0.2.10",
        "aws_profile": "clinic", "aws_region": "eu-north-1", "email_from": "sign-in@example.test"}
s = s.replace('aws_profile: ""', 'aws_profile: "<x>"')
for k, v in fill.items():
    s = re.sub(rf'^{k}: "<.*>"$', f'{k}: "{v}"', s, flags=re.M)
open(p, "w").write(s)
PY
ns check "$work/filled.yaml" >/dev/null && ok "the example passes check once its placeholders are filled" || bad "the filled example passes check"
python3 "$work/validate.py" "$work/answers.schema.json" "$work/filled.yaml" && ok "the filled example matches the answers schema" || bad "the filled example matches the answers schema"
rc=0; out="$(ns check "$work/example.yaml")" || rc=$?
[[ $rc == 3 && "$out" == *"domain still holds"* && "$out" == *"owner_email still holds"* && "$out" == *"server still holds"* ]] \
  && ok "check lists every placeholder at once and exits 3" || bad "check lists every placeholder at once: $out"
cat > "$work/wrong.yaml" <<'EOF'
domain: "Not a domain"
owner_email: "nobody"
data_class: health
server: hetzner
australian_health_rules: true
health_hosting_confirmed: false
dns: route53
colour: blue
EOF
rc=0; out="$(ns check --json "$work/wrong.yaml")" || rc=$?
python3 - "$out" <<'PY' && ok "check lists each problem in one sentence, every one at once" || bad "check lists every problem: $out"
import json, sys
d = json.loads(sys.argv[1])
ids = {p["id"] for p in d["problems"]}
assert d["ok"] is False
assert {"colour", "domain", "owner_email", "server", "health_hosting_confirmed", "dns", "smtp_host"} <= ids, ids
assert all(p["message"].endswith(".") for p in d["problems"])
PY
if [[ -f "$here/../theatre/new-server.example.yaml" ]]; then
  cmp -s "$work/example.yaml" "$here/../theatre/new-server.example.yaml" \
    && ok "Theatre's shipped example is the one new-server prints" || bad "Theatre's new-server.example.yaml differs from new-server example"
fi

ipbad=0
for addr in 127.0.0.1 10.1.2.3 192.168.1.5 169.254.1.1 192.0.2.10 0.0.0.0; do
  sed "s/^ip: .*/ip: \"$addr\"/" "$work/filled.yaml" > "$work/ip.yaml"
  rc=0; out="$(env -u NEW_SERVER_TEST python3 "$here/scripts/server/new-server" check "$work/ip.yaml")" || rc=$?
  [[ $rc == 3 && "$out" == *"public IPv4 address"* ]] || { bad "check refuses the address $addr outside a test run"; ipbad=1; }
done
((ipbad)) || ok "outside a test run, check refuses loopback, private, link-local and documentation addresses"

# new-server's list of the files it writes is the list provision's guard allows.
py_list="$(python3 - "$here/scripts/server/new-server" <<'PY'
import ast, sys
for n in ast.parse(open(sys.argv[1]).read()).body:
    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "NS_FILES":
        print(" ".join(sorted(ast.literal_eval(n.value))))
PY
)"
# shellcheck disable=SC1091,SC2154  # NEW_SERVER_FILES is set by the sourced file
sh_list="$(bash -c 'source "$1/scripts/server/lib/orchestrate.sh"; printf "%s\n" "${NEW_SERVER_FILES[@]}" | sort | tr "\n" " "' _ "$here")"
[[ -n "$py_list" && "$py_list " == "$sh_list" ]] && ok "new-server and provision's guard agree on the files new-server's commit may change" \
  || bad "NS_FILES ($py_list) and NEW_SERVER_FILES ($sh_list) differ"

# --- the strings, the guide and init's where lines -------------------------------
python3 - "$here/scripts/server" <<'PY' && ok "new-server-strings.json is the YAML strings file, for a laptop without PyYAML" || bad "new-server-strings.json differs from the YAML; run scripts/server/new-server render-strings"
import json, sys, yaml
d = sys.argv[1]
assert json.load(open(d + "/new-server-strings.json")) == yaml.safe_load(open(d + "/new-server-strings.yaml"))
PY
ns guide > "$work/guide.md"
python3 - "$work/guide.md" "$here/scripts/server" <<'PY' && ok "the guide has numbered steps, each saying what happens when it has worked and when it has not" || bad "the guide's shape"
import re, sys, yaml
g = open(sys.argv[1]).read()
st = yaml.safe_load(open(sys.argv[2] + "/new-server-strings.yaml"))
steps = re.findall(r"^## (\d+)\. ", g, re.M)
assert steps == [str(i) for i in range(1, len(st["guide"]["steps"]) + 1)], steps
assert g.count(f"**{st['guide']['worked']}**") == len(steps) and g.count(f"**{st['guide']['not_worked']}**") == len(steps)
token = st["questions"]["hetzner_token_file"]
assert all(token[k] in g for k in ("where", "where_macos", "where_linux")) and st["questions"]["dns"]["where"] in g
assert all(f"```bash\n{c}\n```" in g for c in token["where_commands"] + token["where_linux_commands"])
blocks = re.findall(r"^```bash\n(.*?)^```$", g, re.M | re.S)
assert blocks and all(b.count("\n") == 1 for b in blocks), [b for b in blocks if b.count("\n") != 1]
prose = re.sub(r"^```bash\n.*?^```$", "", g, flags=re.M | re.S)
for c in ("pbpaste", "chmod", "umask", "gh auth login\n"):
    assert c not in prose, c
assert any(b.strip().startswith("(umask 077;") for b in blocks)
assert "## Before you start" in g
PY
if [[ -f "$here/../theatre/SETTING-UP.md" ]]; then
  cmp -s "$work/guide.md" "$here/../theatre/SETTING-UP.md" \
    && ok "Theatre's SETTING-UP.md is the guide new-server prints" || bad "Theatre's SETTING-UP.md differs from new-server guide"
fi
# init shows a where line under each question that needs something from outside.
# SERVER_ROOT keeps out the folder that holds this checkout: when that is a
# server repository, init asks for the settings which that repository lacks.
mkdir -p "$work/initrepo"
SERVER_ROOT="$work/initrepo" python3 - "$here/scripts/server/new-server" "$work/initrepo/answers.yaml" > "$work/init.out" 2>&1 <<'PY' || true
import os, pty, subprocess, sys, time
m, sl = pty.openpty()
answers = [
    "clinic.example.test", "owner@example.test", "", "hetzner", "", "", "", "",
    "", "mail.example.test",  # a blank SMTP server is asked for again
    "https://monitor.example.test/ping/clinic",
]
p = subprocess.Popen([sys.executable, sys.argv[1], "init", "--answers", sys.argv[2]], stdin=sl, stdout=sl, stderr=sl)
os.close(sl)
out = b""
for a in answers:
    os.write(m, (a + "\n").encode())
os.write(m, b"\x04")
deadline = time.time() + 20
while p.poll() is None and time.time() < deadline:
    try:
        out += os.read(m, 65536)
    except OSError:
        break
try:
    while True:
        b = os.read(m, 65536)
        if not b: break
        out += b
except OSError:
    pass
p.wait(timeout=5)
sys.stdout.write(out.decode(errors="replace"))
PY
flat="$(tr -s ' \r\n' '   ' < "$work/init.out")"
[[ "$flat" == *"Where to find it:"* && "$flat" == *"Generate API token"* && "$flat" == *"aws login --profile backbar"* ]] \
  && grep -q 'server: "hetzner"' "$work/initrepo/answers.yaml" 2>/dev/null \
  && ok "init shows where to find the Hetzner token and the AWS profile, under their questions" || bad "init shows the where lines: $(tail -5 "$work/init.out")"
[[ "$flat" != *"Who sets the server's DNS records:"* ]] \
  && grep -qFx 'dns: "manual"' "$work/initrepo/answers.yaml" \
  && grep -qFx 'deadman_url: "https://monitor.example.test/ping/clinic"' "$work/initrepo/answers.yaml" \
  && ok "init writes manual DNS and keeps the monitor answer when the AWS profile is blank" \
  || bad "init manual DNS or monitor answer with a blank AWS profile"

SERVER_ROOT="$work/initrepo" python3 - "$here/scripts/server/new-server" "$work/initrepo/health.yaml" <<'PY' && ok "health asks for an existing server's address and hosting confirmation" || bad "health server choice"
import runpy, sys, yaml
from unittest.mock import patch

wizard = runpy.run_path(sys.argv[1])
answers = ["clinic.example.test", "owner@example.test", "health", "yes", "yes", "192.0.2.10", "", "", "",
           "mail.example.test", ""]
with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), \
     patch("builtins.input", side_effect=answers):
    assert wizard["main"](["init", "--answers", sys.argv[2]]) == 0
saved = yaml.safe_load(open(sys.argv[2]))
assert saved["server"] == "existing" and saved["ip"] == "192.0.2.10"
assert saved["health_hosting_confirmed"] is True and saved["dns"] == "manual"
PY

# --- setup-laptop, with a stand-in Homebrew -----------------------------------------
iso="$work/iso"; mkdir -p "$iso"
ln -s "$(command -v python3)" "$iso/python3"
real_py="$(command -v python3)"
cat > "$work/brew" <<EOF
#!/bin/sh
printf 'brew %s\n' "\$*" >> "$work/brew.log"
make() { printf '#!/bin/sh\necho "%s"\n' "\$2" > "$iso/\$1"; /bin/chmod +x "$iso/\$1"; }
case "\$1" in
  --prefix) echo "$work/brewprefix" ;;
  install|upgrade) shift
    for f in "\$@"; do case "\$f" in
      git) make git "git version 2.50.0" ;;
      openssh) make ssh x; make ssh-keygen x; make ssh-keyscan x ;;
      openssl@4) make openssl "OpenSSL 3.5.0" ;;
      sops) make sops "sops 3.12.1" ;;
      age) make age-keygen "v1.3.1" ;;
      ansible) make ansible-playbook x; make ansible-galaxy x ;;
      gh) make gh "gh version 2.80.0" ;;
      awscli) make aws "aws-cli/2.32.0 Python/3.13" ;;
      curl) make curl x ;;
      docker-compose) make docker-compose 5.8.1 ;;
      httpd) make htpasswd x ;;
      qrencode) make qrencode x ;;
    esac; done ;;
esac
EOF
chmod +x "$work/brew"
laptop() { env PATH="$iso" NEW_SERVER_TEST_BREW_PREFIXES="${prefixes:-}" "$real_py" "$here/scripts/server/new-server" setup-laptop "$@"; }
rc=0; out="$(NEW_SERVER_TEST_PLATFORM=darwin laptop 2>&1)" || rc=$?
[[ $rc == 3 && "$out" == *"Stop code: homebrew-missing"* && "$out" == *"raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"* && ! -e "$work/brew.log" ]] \
  && ok "without Homebrew, setup-laptop prints the official install command and stops, installing nothing" || bad "setup-laptop without Homebrew: $out"
mkdir -p "$work/oldbrew/bin" && cp "$work/brew" "$work/oldbrew/bin/brew"
rc=0; out="$(prefixes="$work/oldbrew" NEW_SERVER_TEST_PLATFORM=darwin laptop 2>&1)" || rc=$?
[[ $rc == 3 && "$out" == *"Stop code: homebrew-not-on-path"* && "$out" == *"$work/oldbrew/bin/brew shellenv"* ]] \
  && ok "with Homebrew installed but not on PATH, setup-laptop gives the line that puts it there" || bad "setup-laptop with Homebrew off PATH: $out"
ln -s "$work/brew" "$iso/brew"
rc=0; NEW_SERVER_TEST_PLATFORM=darwin laptop --json > "$work/laptop1.jsonl" 2>&1 || rc=$?
python3 "$work/validate.py" "$work/events.schema.json" "$work/laptop1.jsonl" \
  && [[ $rc == 0 && "$(tail -1 "$work/laptop1.jsonl")" == *'"outcome": "done"'* ]] \
  && grep -Eq '^brew install git openssh openssl@4 sops age ansible gh awscli curl docker-compose( httpd)? qrencode$' "$work/brew.log" \
  && ok "setup-laptop installs every missing tool with one brew install, and its lines match the events schema" || bad "setup-laptop installs the tools (rc $rc): $(tail -2 "$work/laptop1.jsonl")"
: > "$work/brew.log"
printf '#!/bin/sh\necho "sops 3.11.0"\n' > "$iso/sops"
rc=0; out="$(NEW_SERVER_TEST_PLATFORM=darwin laptop 2>&1)" || rc=$?
[[ $rc == 0 && "$(cat "$work/brew.log")" == $'brew --prefix\nbrew upgrade sops' ]] \
  && ok "a second run installs nothing, and upgrades only a tool that is too old" || bad "setup-laptop is idempotent: $(cat "$work/brew.log") $out"
rc=0; out="$(env PATH="$iso" NEW_SERVER_TEST_PLATFORM=darwin "$real_py" -c '
import sys
sys.modules["yaml"] = None  # as on macOS before setup-laptop
p = sys.argv[1]
sys.argv = ["new-server", "setup-laptop"]
exec(compile(open(p).read(), p, "exec"), {"__name__": "__main__", "__file__": p})' "$here/scripts/server/new-server" 2>&1)" || rc=$?
[[ "$out" == *"Every tool new-server needs is installed"* || "$out" == *"installing the Python module pyyaml"* ]] \
  && ok "setup-laptop runs, from the strings' JSON copy, on a Python without PyYAML" || bad "setup-laptop without PyYAML (rc $rc): $out"
: > "$work/brew.log"
printf '#!/bin/sh\necho "LibreSSL 3.3.6"\n' > "$iso/openssl"
rc=0; out="$(NEW_SERVER_TEST_PLATFORM=darwin laptop 2>&1)" || rc=$?
[[ $rc == 0 ]] && grep -qx 'brew install openssl@4' "$work/brew.log" \
  && ok "the openssl that macOS has is replaced by an install, because Homebrew has nothing to upgrade" || bad "setup-laptop with LibreSSL: $(cat "$work/brew.log") $out"
: > "$work/brew.log"
printf '#!/bin/sh\necho "something unexpected"\n' > "$iso/aws"
rc=0; out="$(NEW_SERVER_TEST_PLATFORM=darwin laptop 2>&1)" || rc=$?
[[ $rc == 0 ]] && grep -qx 'brew upgrade awscli' "$work/brew.log" \
  && ok "a version that cannot be read is treated as too old, not as fine" || bad "an unreadable version: $(cat "$work/brew.log") $out"
rm -f "$iso/sops" "$iso/gh"
rc=0; out="$(NEW_SERVER_TEST_PLATFORM=linux laptop 2>&1)" || rc=$?
[[ $rc == 3 && "$out" == *"Stop code: tools-linux"* && "$out" == *"sudo apt-get install"* && "$out" == *"this computer: gh, sops."* ]] \
  && ok "on Linux, setup-laptop prints the install commands and names what is missing" || bad "setup-laptop on Linux: $out"

# --- the dry run writes the golden inventory, and nothing else ------------------
repo="$work/dry"
make_repo "$repo"
cat > "$work/answers.yaml" <<'EOF'
domain: clinic.example.test
owner_email: owner@example.test
data_class: personal
server: existing
ip: 192.0.2.10
root_key_file: ~/.ssh/id_ed25519
smtp_host: mail.example.test
EOF

# The version checks must agree with setup-laptop before setup does any work.
mkdir "$work/old-tools"
cat > "$work/old-tools/sops" <<EOF
#!/bin/sh
if [ "\$1" = --version ]; then echo 'sops 3.11.0'; else exec "$stubs/sops" "\$@"; fi
EOF
printf '#!/bin/sh\necho "unknown"\n' > "$work/old-tools/age-keygen"
chmod +x "$work/old-tools"/*
rc=0
(cd "$repo" && PATH="$work/old-tools:$PATH" scripts/new-server run --answers "$work/answers.yaml" --json </dev/null) \
  > "$work/old.jsonl" 2> "$work/old.err" || rc=$?
[[ $rc == 3 ]] && grep -Fq '"code": "tools-missing"' "$work/old.jsonl" \
  && grep -Fq 'sops 3.12 or later' "$work/old.jsonl" && grep -Fq 'age-keygen 1.3 or later' "$work/old.jsonl" \
  && ok "run stops for old and unreadable tools" || bad "run preflight with old tools (rc $rc)"
rc=0
(cd "$repo" && PATH="$work/old-tools:$PATH" scripts/new-server run --answers "$work/answers.yaml" --dry-run --json) \
  > "$work/old-dry.jsonl" 2> "$work/old-dry.err" || rc=$?
[[ $rc == 3 ]] && grep -Fq 'tools-missing' "$work/old-dry.jsonl" \
  && ok "a dry run stops for old tools as a real run does, before anything is bought" || bad "a dry run with old tools (rc $rc)"

rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json) > "$work/dry.jsonl" 2> "$work/dry.err" || rc=$?
[[ $rc == 0 ]] && ok "run --dry-run exits 0" || bad "run --dry-run exits 0 (got $rc): $(tail -3 "$work/dry.err")"
python3 "$work/validate.py" "$work/events.schema.json" "$work/dry.jsonl" && ok "every --json line matches the events schema" || bad "the --json lines match the events schema"
[[ "$(tail -1 "$work/dry.jsonl" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["event"], d["outcome"], d["dry_run"])')" == "result done True" ]] \
  && ok "the last line is the result object" || bad "the last line is the result object"
[[ -f "$repo/ansible/inventory.yml" ]] && SERVER_ROOT="$repo" bash "$here/scripts/server/check-inventory.sh" >/dev/null 2>&1 \
  && ok "the dry run's inventory passes check-inventory.sh" || bad "the dry run's inventory passes check-inventory.sh"
signer="$(cut -d' ' -f1,2 "$work/sign.pub")"
sed "s#$signer#SIGNING-KEY#" "$repo/ansible/inventory.yml" > "$work/inventory.got" 2>/dev/null || true
diff -u "$golden" "$work/inventory.got" && ok "the inventory matches the golden file" || bad "the inventory matches the golden file"
[[ -z "$(find "$work/home/.ssh" -name 'clinic-*')" && ! -e "$repo/secrets/.env.sops" && ! -e "$SOPS_AGE_KEY_FILE" ]] \
  && ok "the dry run made no key and no secret" || bad "the dry run made no key and no secret"
[[ "$(git -C "$repo" rev-list --count HEAD)" == 1 && -z "$(git -C "$repo" status --porcelain -- .sops.yaml)" ]] \
  && ok "the dry run committed nothing and left .sops.yaml alone" || bad "the dry run committed nothing"

# A preconfigured CloudWatch heartbeat can be the only monitor with a blank AWS profile.
repo="$work/cloudwatch-only"
make_repo "$repo" cloudwatch-only
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --aws-profile "" --dry-run --json) \
    > "$work/cloudwatch.jsonl" 2> "$work/cloudwatch.err" \
  && grep -q '"step": "aws", "state": "skip"' "$work/cloudwatch.jsonl" \
  && grep -qF 'notify_heartbeat_cloudwatch: "on"' "$repo/ansible/inventory.yml" \
  && ok "a blank AWS profile keeps the existing CloudWatch heartbeat" \
  || bad "a blank AWS profile should accept the existing CloudWatch heartbeat"
(cd "$repo" &&
  (umask 077 && sops --decrypt --input-type dotenv --output-type dotenv secrets/host/vars.env.sops > "$work/cloudwatch.env") &&
  python3 -I "$here/scripts/server/inventory-to-ini.py" ansible/inventory.yml "$work/cloudwatch.env" ansible/hosts >/dev/null &&
  bash -c '
    set -euo pipefail
    source "$1"
    is_placeholder "$(inv_get notify_deadman_url)" &&
      ! inv_true notify_deadman_accept_none &&
      [[ "$(inv_get notify_heartbeat_cloudwatch)" == true ]] &&
      inv_true notify_heartbeat_cloudwatch &&
      [[ "$(inv_value log_export_enabled)" == on ]]
  ' _ "$here/scripts/server/lib/orchestrate.sh") \
  && ok "provision recognises the existing CloudWatch heartbeat in ansible/hosts" \
  || bad "provision should recognise the existing CloudWatch heartbeat in ansible/hosts"

# --- precedence: flags, then the file, then the defaults -------------------------
repo="$work/override"
make_repo "$repo" full other-example-test
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json \
  --domain other.example.test --ip 192.0.2.20 --data-class public) > "$work/prec.jsonl" 2>/dev/null || rc=$?
inv="$repo/ansible/inventory.yml"
[[ $rc == 0 ]] && grep -q '^        other-example-test:$' "$inv" && grep -q 'ansible_host: "192.0.2.20"' "$inv" \
  && grep -q 'provision_data_class: "public"' "$inv" \
  && ok "a flag overrides the answers file" || bad "a flag overrides the answers file"
repo="$work/defaults"
make_repo "$repo"
inv="$repo/ansible/inventory.yml"
printf 'domain: clinic.example.test\nowner_email: owner@example.test\nserver: existing\nip: 192.0.2.10\nsmtp_host: mail.example.test\n' > "$work/nodefault.yaml"
(cd "$repo" && scripts/new-server run --answers "$work/nodefault.yaml" --dry-run --json) >/dev/null 2>&1 || true
grep -q 'provision_data_class: "public"' "$inv" && grep -q 'ansible_host: "192.0.2.10"' "$inv" \
  && ok "the answers file overrides the defaults, and an unanswered question takes its default" || bad "file over defaults"
printf 'owner_email: owner@example.test\naustralian_health_rules: true\nsmtp_host: mail.example.test\n' > "$work/health-missing.yaml"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/health-missing.yaml" --dry-run --json --data-class health \
  --health-hosting-confirmed yes </dev/null) > "$work/health.jsonl" 2>&1 || rc=$?
python3 - "$work/health.jsonl" <<'PY' && [[ $rc == 3 ]] && ok "every invalid and missing answer, and a missing hosting record, are reported in one stop" || bad "one stop lists every problem (rc $rc)"
import json, sys
r = [json.loads(l) for l in open(sys.argv[1]) if l.strip()][-1]
assert r["stop"]["code"] == "answer-invalid", r
m = r["stop"]["message"]
assert "hosting-jurisdiction-record.md" in m and "domain needs an answer" in m and "server needs an answer" in m, m
PY
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json --data-class health \
  --australian-health-rules yes --health-hosting-confirmed yes) > "$work/norecord.jsonl" 2>&1 || rc=$?
[[ $rc == 3 ]] && tail -1 "$work/norecord.jsonl" | grep -q '"code": "hosting-record-missing"' \
  && ok "a missing hosting record alone stops with the code that RUNBOOK gives" || bad "hosting-record-missing (rc $rc): $(tail -1 "$work/norecord.jsonl")"
mkdir -p "$repo/compliance" && : > "$repo/compliance/hosting-jurisdiction-record.md"
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json --data-class health \
  --australian-health-rules no --health-rules-checked yes) >/dev/null 2>&1 \
  && ok "another country's rules allow a health server once the person has checked them" || bad "health without Australian rules"
for confirm in "--australian-health-rules no" "--australian-health-rules no --health-rules-checked no" \
    "--australian-health-rules yes --health-rules-checked yes" "--australian-health-rules no --health-rules-checked yes --server hetzner"; do
  rc=0
  # shellcheck disable=SC2086  # the flags are split on purpose
  (cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json --data-class health $confirm </dev/null) \
    > "$work/hr.jsonl" 2>&1 || rc=$?
  [[ $rc == 3 ]] && grep -Eq '"code": "answer-(missing|invalid)"' "$work/hr.jsonl" \
    && ok "a health server is refused with $confirm" || bad "health with $confirm (rc $rc)"
done
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json --data-class health \
  --australian-health-rules yes --health-hosting-confirmed yes) >/dev/null 2>&1 \
  && grep -q 'provision_data_class: "health"' "$inv" && ok "a flag answers a question the file leaves out" || bad "a flag answers a question the file leaves out"

# --- a missing or invalid answer stops before anything is created ----------------
repo="$work/missing"
make_repo "$repo"
printf 'owner_email: owner@example.test\nsmtp_host: mail.example.test\n' > "$work/missing.yaml"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/missing.yaml" --json </dev/null) > "$work/missing.jsonl" 2>&1 || rc=$?
python3 - "$work/missing.jsonl" <<'PY' && [[ $rc == 3 ]] && ok "--json with answers missing stops with answer-missing and names them" || bad "answer-missing with --json (rc $rc)"
import json, sys
lines = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
r = lines[-1]
assert r["event"] == "result" and r["outcome"] == "stopped", r
assert r["stop"]["code"] == "answer-missing" and r["stop"]["missing"] == ["domain", "server"], r
PY
rc=0
out="$(cd "$repo" && scripts/new-server run --answers "$work/missing.yaml" </dev/null 2>&1)" || rc=$?
[[ $rc == 3 && "$out" == *"Stop code: answer-missing"* && "$out" == *"domain, server"* ]] \
  && ok "with no terminal, a missing answer stops at once instead of asking" || bad "no-terminal missing answer: $out"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --ip 999.1.1.1 --json </dev/null) > "$work/invalid.jsonl" 2>&1 || rc=$?
[[ $rc == 3 ]] && grep -q '"code": "answer-invalid"' "$work/invalid.jsonl" \
  && ok "an invalid answer stops with answer-invalid" || bad "an invalid answer stops with answer-invalid"
[[ -z "$(git -C "$repo" status --porcelain -- ansible/inventory.yml)" && ! -e "$(git -C "$repo" rev-parse --absolute-git-dir)/backbar-new-server" \
   && -z "$(find "$work/home/.ssh" -name 'clinic-*')" && ! -e "$SOPS_AGE_KEY_FILE" ]] \
  && ok "nothing was created before the answers were complete" || bad "nothing was created before the answers were complete"

# --- a real run stops, resumes, and repeats nothing ------------------------------
repo="$work/real"
make_repo "$repo"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --json </dev/null) > "$work/r1.jsonl" 2> "$work/r1.err" || rc=$?
code() { tail -1 "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("stop", {}).get("code", ""))'; }
[[ $rc == 3 && "$(code "$work/r1.jsonl")" == recovery-key-unconfirmed ]] \
  && ok "the first run stops for the recovery key" || bad "the first run stops for the recovery key (rc $rc, $(code "$work/r1.jsonl")): $(tail -2 "$work/r1.err")"
python3 - "$work/r1.jsonl" <<'PY' && ok "a stop gives the exact command to paste, with the flag it needs" || bad "the stop's action carries the command to run again"
import json, sys
r = [json.loads(l) for l in open(sys.argv[1]) if l.strip()][-1]
a = r["stop"]["action"]
assert r["stop"]["code"] == "recovery-key-unconfirmed"
assert "scripts/new-server run --answers " in a and a.endswith(" --recovery-key-stored") and "{rerun}" not in a, a
assert "pbcopy < " in a or " cat " in a, a
PY
recfile="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("recovery_file") or "")' "$(git -C "$repo" rev-parse --absolute-git-dir)/backbar-new-server/state.json")"
[[ -n "$recfile" && -f "$SOPS_AGE_KEY_FILE" ]] && ! grep -q '<' "$repo/.sops.yaml" \
  && ok "the owner and recovery keys are made and named in .sops.yaml" || bad "the keys are named in .sops.yaml"
recpriv="$(grep -o 'AGE-SECRET-KEY-[A-Z0-9-]*' "$recfile" | head -1 || true)"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --json --recovery-key-stored </dev/null) > "$work/r2.jsonl" 2> "$work/r2.err" || rc=$?
[[ $rc == 3 && "$(code "$work/r2.jsonl")" == email-password ]] && ! grep -q '"step": "server"' "$work/r2.jsonl" \
  && ok "the rerun resumes, and without a terminal it stops for the mail password before the server" || bad "the rerun stops for the mail password (rc $rc, $(code "$work/r2.jsonl")): $(tail -3 "$work/r2.err")"
# A person types the password at a terminal, where it does not show.
cat > "$work/typed.py" <<'PY'
import os, pty, select, sys, time
# prompt=file for each value, in the order they are asked for
todo = [(p.split("=")[0], open(p.split("=")[1]).read()) for p in sys.argv[1].split(",")]
log, argv = sys.argv[2], sys.argv[3:]
pid, fd = pty.fork()
if pid == 0:
    os.execvp(argv[0], argv)
out, seen, end = b"", 0, time.time() + 240
while time.time() < end:
    if select.select([fd], [], [], 1)[0]:
        try:
            b = os.read(fd, 65536)
        except OSError:
            break
        if not b:
            break
        out += b
    if todo and todo[0][0].encode() in out[seen:]:
        seen = len(out)
        time.sleep(1)  # a person takes a moment to start typing
        os.write(fd, todo.pop(0)[1].encode() + b"\n")
open(log, "wb").write(out)
sys.exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) if not todo else 99)
PY
mail_pass="mail-$(openssl rand -hex 16)"
printf '%s' "$mail_pass" > "$work/mail-pass"
mail_user="token-$(openssl rand -hex 16)"  # with some services the username is a secret too
printf '%s' "$mail_user" > "$work/mail-user"
typed_mail="Value for SMTP_USERNAME (not shown)=$work/mail-user,Value for SMTP_PASSWORD (not shown)=$work/mail-pass"
rc=0
(cd "$repo" && python3 "$work/typed.py" "$typed_mail" "$work/r2.err" \
  scripts/new-server run --answers "$work/answers.yaml") || rc=$?
[[ $rc == 3 ]] && ! grep -qF -e "$mail_pass" -e "$mail_user" "$work/r2.err" "$log" \
  && [[ "$(cd "$repo" && sops --decrypt --input-type dotenv --output-type dotenv secrets/apps/auth/.env.sops | grep -E '^(SMTP|EMAIL)_' | sort | tr '\n' ' ')" \
     == "EMAIL_BACKEND=smtp EMAIL_FROM=Login <auth@clinic.example.test> SMTP_HOST=mail.example.test SMTP_PASSWORD=$mail_pass SMTP_PORT=587 SMTP_USERNAME=$mail_user " ]] \
  && ok "the mail username and password are typed unseen into SOPS, beside the other mail settings" || bad "the mail password (rc $rc): $(tail -5 "$work/r2.err")"
grep -q 'connection to mail.example.test on port 587 failed' "$work/r2.err" \
  && ok "an SMTP server that cannot be reached is a warning, not a stop" || bad "an unreachable mail server"
tr -d '\r' < "$work/r2.err" | grep -A1 'Name: clinic.example.test' | grep -q 'Value: 192.0.2.10' && grep -q 'Stop code: preflight-gates' "$work/r2.err" \
  && grep -q '^bash .*provision.sh clinic-example-test --no-ask-pass --skip-dns-check' "$log" \
  && ok "without DNS, the run shows the records and goes on to provision.sh" || bad "the run goes on without DNS: $(tail -5 "$work/r2.err")"
made="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("commit") or "")' "$(git -C "$repo" rev-parse --absolute-git-dir)/backbar-new-server/state.json")"
[[ -n "$made" && "$(git -C "$repo.origin.git" rev-parse main)" == "$made" ]] \
  && ok "new-server's own commit is pushed to main by its SHA, through provision's guard" || bad "the settings commit reaches main"
git -C "$repo" show "$made:apps/auth/signing-keys.pub" 2>/dev/null | grep -Eq '^[A-Za-z0-9_-]{43} [A-Za-z0-9_-]{43}$' \
  && ok "the commit holds the public line of the gateway's signing key" || bad "the gateway's public signing key is not in the commit"
python3 "$work/validate.py" "$work/events.schema.json" "$work/r1.jsonl" "$work/r2.jsonl" \
  && ok "the real run's lines match the events schema" || bad "the real run's lines match the events schema"
[[ ! -e "$recfile" ]] && ok "the recovery key file is deleted once it is stored" || bad "the recovery key file is deleted"
[[ -f "$work/home/.ssh/clinic-example-test-admin" && -f "$work/home/.ssh/clinic-example-test-deploy" ]] \
  && ok "the admin and deploy SSH keys are made" || bad "the admin and deploy SSH keys are made"
! "$real_keygen" -y -P '' -f "$work/home/.ssh/clinic-example-test-admin" >/dev/null 2>&1 \
  && [[ -s "$work/admin-pass-length" ]] && grep -qxF "$(cut -d' ' -f1,2 "$work/home/.ssh/clinic-example-test-admin.pub")" "$work/keychain" \
  && "$real_keygen" -y -P '' -f "$work/home/.ssh/clinic-example-test-deploy" >/dev/null 2>&1 \
  && ok "the admin key has a passphrase, held only by the keychain; the deploy key has none" || bad "the admin key's passphrase"
if [[ "$(uname -s)" == Darwin ]]; then keychain=1; else keychain=0; fi  # Linux's ssh does not know UseKeychain
[[ "$(grep -c '^  UseKeychain yes$' "$work/home/.ssh/backbar/clinic-example-test.conf")" -le $keychain ]] \
  && ! grep -q IgnoreUnknown "$work/home/.ssh/backbar/clinic-example-test.conf" \
  && grep -q '^  AddKeysToAgent yes$' "$work/home/.ssh/backbar/clinic-example-test.conf" \
  && ok "the SSH alias adds the admin key to the agent, and names the keychain only on macOS" || bad "the SSH alias has AddKeysToAgent and UseKeychain"
grep -q '^192.0.2.10 ssh-ed25519 ' "$work/home/.ssh/known_hosts" && ok "the host key is pinned in known_hosts" || bad "the host key is pinned"
grep -q "^Include $work/home/.ssh/backbar/\*.conf$" "$work/home/.ssh/config" \
  && grep -q 'HostName 192.0.2.10' "$work/home/.ssh/backbar/clinic-example-test.conf" \
  && ok "the SSH alias is written and included" || bad "the SSH alias is written and included"
[[ -f "$repo/ansible/inventory.yml" ]] && SERVER_ROOT="$repo" bash "$here/scripts/server/check-inventory.sh" >/dev/null 2>&1 \
  && ok "the committed inventory passes check-inventory.sh" || bad "the committed inventory passes check-inventory.sh"
grep -qF 'log_export_s3_uri: "s3://fixture-offhost-logs/clinic"' "$repo/ansible/inventory.yml" \
  && grep -qF 'notify_deadman_url: "https://monitor.example.test/ping/clinic"' "$repo/ansible/inventory.yml" \
  && ! grep -Eq '(log_export|notify_deadman)_accept_none:' "$repo/ansible/inventory.yml" \
  && ok "provisioning preserves existing coverage without adding waivers" \
  || bad "provisioning must preserve existing coverage without adding waivers"
[[ "$(git -C "$repo" log -1 --format=%s)" == "new-server: settings for clinic-example-test" ]] \
  && git -C "$repo" cat-file commit HEAD | grep -q '^gpgsig' \
  && ok "the settings are committed, signed" || bad "the settings are committed, signed"
[[ "$(python3 -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))' "$repo/ansible/hosts" 2>/dev/null)" == 0o600 ]] \
  && ok "ansible/hosts is written for provision.sh, mode 600" || bad "ansible/hosts is written, mode 600"
commits="$(git -C "$repo" rev-list --count HEAD)"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --json </dev/null) > "$work/r3.jsonl" 2> "$work/r3.err" || rc=$?
grep '"step": "dns"' "$work/r3.jsonl" | python3 -c '
import json, sys
e = json.loads(sys.stdin.read().splitlines()[0])
assert e["state"] == "warn" and e["records"] == [{"type": "A", "name": "clinic.example.test", "value": "192.0.2.10"}], e' \
  && ok "--json gives an assistant the records to pass on" || bad "the dns event's records"
[[ $rc == 3 && "$(code "$work/r3.jsonl")" == preflight-gates && "$(git -C "$repo" rev-list --count HEAD)" == "$commits" ]] \
  && grep -q '"step": "commit", "state": "skip"' "$work/r3.jsonl" \
  && ok "a third run repeats nothing and stops at the same place" || bad "a third run repeats nothing"
: > "$work/agent-keys"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --json </dev/null) > "$work/r4.jsonl" 2> "$work/r4.err" || rc=$?
[[ $rc == 3 && "$(code "$work/r4.jsonl")" == preflight-gates ]] && grep -q "keychain" "$log" \
  && grep -qxF "$(cut -d' ' -f1,2 "$work/home/.ssh/clinic-example-test-admin.pub")" "$work/agent-keys" \
  && ok "a later run loads the admin key from the keychain with no person" || bad "a later run loads the admin key (rc $rc, $(code "$work/r4.jsonl"))"

# A commit with new-server's subject that changes another file is not pushed.
origin_main="$(git -C "$repo" rev-parse origin/main)"
mkdir -p "$repo/apps/holding" && echo stray > "$repo/apps/holding/stray"
git -C "$repo" add apps/holding/stray
git -C "$repo" commit -q -m "new-server: settings for clinic-example-test"
rc=0
(cd "$repo" && NEW_SERVER_TEST_DNS_OK=1 scripts/new-server run --answers "$work/answers.yaml" --json </dev/null) > "$work/r5.jsonl" 2> "$work/r5.err" || rc=$?
[[ $rc == 3 && "$(code "$work/r5.jsonl")" == repo-not-ready ]] && grep -q 'apps/holding/stray' "$work/r5.jsonl" \
  && [[ "$(git -C "$repo.origin.git" rev-parse main)" == "$origin_main" ]] \
  && ok "a commit with new-server's subject that changes another file is refused, and nothing is pushed" \
  || bad "the stray commit is refused (rc $rc, $(code "$work/r5.jsonl"))"
git -C "$repo" reset -q --hard HEAD~1
rc=0
(cd "$repo" && NEW_SERVER_TEST_DNS_OK=1 scripts/new-server run --answers "$work/answers.yaml" --json </dev/null) > "$work/r6.jsonl" 2> "$work/r6.err" || rc=$?
python3 "$work/validate.py" "$work/events.schema.json" "$work/r6.jsonl" && [[ "$(tail -1 "$work/r6.jsonl" | python3 -c 'import json,sys; print(json.load(sys.stdin)["event"])')" == result ]] \
  && ok "whatever provision.sh does next, the run ends in a result line" || bad "the run after the push ends in a result line"
[[ "$(code "$work/r6.jsonl")" == preflight-gates ]] && grep -q 'problem(s) before changing the server' "$work/r6.jsonl" \
  && ok "provision's failed preflight gates become the preflight-gates stop, each gate in the message" || bad "failed gates map to preflight-gates ($(code "$work/r6.jsonl"))"

# --- provision.sh against a server that has only root and its image -----------
# A real Ubuntu 24.04 container with a real sshd and a real ssh client, because
# a stub answers whatever the script expects. provision.sh runs as new-server
# runs it, from its own checks to stage 2, and Ansible's part is a small
# stand-in that makes the admin account as bootstrap does.
if ! docker info >/dev/null 2>&1; then
  if [[ -n "${CI:-}" ]]; then bad "the first stages against a real server need Docker"; else echo "skip: the first stages against a real server need Docker"; fi
else
  image="ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b"
  box="$(docker run -d --rm --init --memory 1g -p 127.0.0.1::22 "$image" sleep 1800)"
  docker exec "$box" sh -c 'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends openssh-server sudo && mkdir -p /run/sshd /root/.ssh && chmod 700 /root/.ssh && /usr/sbin/sshd' >/dev/null 2>&1 \
    || bad "the test server could not be prepared"
  port="$(docker port "$box" 22/tcp | sed -n 's/^127\.0\.0\.1://p')"
  ssh-keygen -q -t ed25519 -N '' -C test -f "$work/box-key"
  # The way to the container, and then the person's own settings with what
  # new-server wrote into them. The admin key's passphrase is in the stand-in
  # keychain, so a key without one is offered beside it.
  printf 'Host clinic-example-test 192.0.2.10\n  HostName 192.0.2.10\n  ProxyCommand nc 127.0.0.1 %s\n  HostKeyAlias box\n  UserKnownHostsFile %s\n  IdentityFile %s\nHost *\nInclude %s\n' \
    "$port" "$work/box-known-hosts" "$work/box-key" "$work/home/.ssh/config" > "$work/box-ssh-config"
  # ssh reaches the server through a command, which ssh-keyscan cannot, so a
  # person has accepted the server's host key beforehand.
  printf 'box %s\n' "$(docker exec "$box" cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" > "$work/box-known-hosts"
  mkdir "$work/box-bin"
  real_ssh="$(PATH="${PATH#"$stubs:"}" command -v ssh)"
  printf '#!/bin/sh\nexec "%s" -F "%s" "$@"\n' "$real_ssh" "$work/box-ssh-config" > "$work/box-bin/ssh"
  cat > "$work/box-bin/ansible-playbook" <<EOF
#!/usr/bin/env bash
printf 'ansible-playbook %s\n' "\$*" >> "$work/box-plays"
[[ "\$*" == *bootstrap.yml* && "\$*" != *--syntax-check* ]] || exit 0
ssh -n root@192.0.2.10 'useradd -m -s /bin/bash admin && echo "admin ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/admin && install -d -m 700 -o admin /home/admin/.ssh && install -m 600 -o admin /root/.ssh/authorized_keys /home/admin/.ssh/'
EOF
  chmod +x "$work/box-bin"/*
  first_stages() {
    rc=0
    out="$(cd "$repo" && PATH="$work/box-bin:$PATH" PF_TCP_OPEN=true \
      bash scaffold/scripts/server/provision.sh clinic-example-test --no-ask-pass --skip-dns-check </dev/null 2>&1)" || rc=$?
  }
  : > "$(git -C "$repo" rev-parse --absolute-git-dir)/backbar-provision-bootstrapped"
  # The server accepts no key yet.
  first_stages
  [[ $rc != 0 && "$out" == *"refused the SSH sign-in as root with the key"*"Permission denied"* && "$out" != *"2/11"* ]] \
    && ok "a refused key is called refused, with ssh's own words" || bad "a refused key (rc $rc): $(tail -5 <<< "$out")"
  docker exec -i "$box" sh -c 'cat > /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys' < "$work/box-key.pub"
  # One line that ssh does not know breaks every connection from this computer.
  cp "$work/box-ssh-config" "$work/box-ssh-config.good"
  printf 'Host another\n  NoSuchOption yes\n' >> "$work/box-ssh-config"
  first_stages
  [[ $rc != 0 && "$out" == *"ssh cannot read its settings on this computer"* && "$out" != *"refused the"* && "$out" != *"1/11"* ]] \
    && ok "a fault in this computer's SSH settings is not called a refused key" || bad "broken SSH settings (rc $rc): $(tail -5 <<< "$out")"
  cp "$work/box-ssh-config.good" "$work/box-ssh-config"
  # The release that the server's own file names decides, so another one stops the run.
  docker exec "$box" sh -c 'mv /etc/os-release /root/os-release && sed "s/24\.04/22.04/" /root/os-release > /etc/os-release'
  first_stages
  [[ $rc != 0 && "$out" == *"the server runs ubuntu 22.04, and Backbar needs Ubuntu 24.04"* && "$out" != *"1/11"* ]] \
    && ok "another Ubuntu release stops the run before stage 1" || bad "Ubuntu 22.04 (rc $rc): $(tail -5 <<< "$out")"
  docker exec "$box" cp /root/os-release /etc/os-release
  first_stages
  [[ "$out" == *"the server is ubuntu 24.04 with "*" MB of memory"* && "$out" != *"gate(s) failed"* ]] \
    && ok "the preflight reads a real Ubuntu 24.04 server and lets it pass" || bad "the preflight on a real server (rc $rc): $(grep -v ✓ <<< "$out" | tail -8)"
  [[ "$out" == *"1/11"*"2/11"*"admin has passwordless sudo"*"3/11"* ]] && grep -q 'bootstrap.yml' "$work/box-plays" \
    && ok "provision.sh goes from a server with only root to the admin account, and past stage 2" || bad "stages 1 and 2 on a real server (rc $rc): $(tail -8 <<< "$out")"
  docker stop -t 1 "$box" >/dev/null
fi

# Run only provision against a stage 4 stub that requires review.
mkdir "$work/rekey-checkpoint"
cat > "$work/rekey-checkpoint/provision.sh" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
# shellcheck disable=SC1090
source "$CHECKPOINT_ORCHESTRATE"
stage "4/11 Encrypt the secrets to the server's key and push to main"
info "main is protected on GitHub"
_rekey_pr_head() { echo "fixture-head false example main WAIT"; }
_rekey_pr_pinned https://github.com/example/server-clinic/pull/42 example/server-clinic fixture-head
SH
rc=0
SERVER_ROOT="$work/rekey-checkpoint" CHECKPOINT_ORCHESTRATE="$here/scripts/server/lib/orchestrate.sh" \
  python3 - "$here/scripts/server/new-server" "$work/answers.yaml" > "$work/rekey-checkpoint.jsonl" <<'PYTEST' || rc=$?
import os
import runpy
import sys
from types import SimpleNamespace

ns = runpy.run_path(sys.argv[1])

def provision_only(self):
    self.answers()
    self.state = SimpleNamespace(set=lambda **fields: None, get=lambda key: None)
    self.scaffold = lambda name: os.path.join(os.environ["SERVER_ROOT"], name)
    self.provision()

ns["Run"].go = provision_only
sys.exit(ns["main"](["run", "--answers", sys.argv[2], "--json"]))
PYTEST
[[ $rc == 3 && "$(code "$work/rekey-checkpoint.jsonl")" == github-refused ]] \
  && grep -qF '"message": "the pull request https://github.com/example/server-clinic/pull/42 needs review. Once it is approved, re-run the same command."' "$work/rekey-checkpoint.jsonl" \
  && ok "the stage 4 stop gives the pull request to approve" || bad "the stage 4 review checkpoint (rc $rc)"

# A stale entry for the address in known_hosts stops the run.
printf '192.0.2.10 %s\n' "$(cut -d' ' -f1,2 "$work/sign.pub")" >> "$work/home/.ssh/known_hosts"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --json \
  --host-key-fingerprint "$("$real_keygen" -lf "$work/fixed-host-key.pub" | cut -d' ' -f2)" </dev/null) > "$work/r7.jsonl" 2>&1 || rc=$?
[[ $rc == 3 && "$(code "$work/r7.jsonl")" == host-key-mismatch ]] && grep -q 'ssh-keygen -R 192.0.2.10' "$work/r7.jsonl" \
  && ok "a stale known_hosts entry for the address stops with host-key-mismatch" || bad "a stale known_hosts entry stops (rc $rc, $(code "$work/r7.jsonl"))"

# Changes that new-server did not make to the files it writes stop it at once.
repo="$work/dirty"
make_repo "$repo"
printf '# an extra recipient\n' >> "$repo/.sops.yaml"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --json </dev/null) > "$work/dirty.jsonl" 2>&1 || rc=$?
[[ $rc == 3 && "$(code "$work/dirty.jsonl")" == repo-not-ready ]] && grep -q '.sops.yaml' "$work/dirty.jsonl" \
  && grep -q '<recovery public key>' "$repo/.sops.yaml" \
  && ok "an uncommitted change new-server did not make stops the run before anything is written" || bad "a foreign change stops the run (rc $rc)"

# A repository in a folder whose name has a space: every command a stop
# prints still pastes, because each path in it is shell-quoted.
spaced="$work/with space"
mkdir -p "$spaced"
make_repo "$spaced/repo"
cp "$work/answers.yaml" "$spaced/answers file.yaml"
rc=0
(cd "$spaced/repo" && scripts/new-server run --answers "$spaced/answers file.yaml" --json </dev/null) > "$work/sp.jsonl" 2> "$work/sp.err" || rc=$?
python3 - "$work/sp.jsonl" "$spaced/answers file.yaml" <<'PY' && ok "in a folder with a space, the stop's commands paste as they are" || bad "quoted paths in a stop (rc $rc): $(tail -2 "$work/sp.err")"
import json, os, re, shlex, sys
r = [json.loads(l) for l in open(sys.argv[1]) if l.strip()][-1]
a = r["stop"]["action"]
assert r["stop"]["code"] == "recovery-key-unconfirmed", r
copy = re.search(r"(?:pbcopy <|cat) (.+?) The run", a).group(1)
assert os.path.isfile(shlex.split(copy)[0]), copy
rerun = shlex.split(re.search(r"(scripts/new-server run .*)$", a).group(1))
assert rerun[rerun.index("--answers") + 1] == sys.argv[2], rerun
PY

# No generated secret reaches an argument list or the output.
secrets_plain="$(cd "$work/real" && find secrets -name '*.sops' -exec sops --decrypt --input-type dotenv --output-type dotenv {} \; | cut -d= -f2- | tr -d "'")"
leaks=0
while IFS= read -r s; do
  [[ ${#s} -ge 12 ]] || continue
  [[ "$s" == *example.test* ]] && continue
  for f in "$log" "$work"/r?.jsonl "$work"/r?.err; do grep -qF -- "$s" "$f" && { leaks=1; echo "  leak in $f"; }; done
done <<< "$secrets_plain"
[[ -n "$recpriv" ]] && grep -qF -- "$recpriv" "$log" "$work"/r?.jsonl "$work"/r?.err && leaks=1
[[ -e "$work/admin-pass-files" && ! -s "$work/admin-pass-files" ]] \
  && ok "while the passphrase was in use, no file under the work directory held it" \
  || bad "a file held the admin passphrase: $(cat "$work/admin-pass-files" 2>/dev/null)"
((leaks == 0)) && [[ -n "$secrets_plain" ]] && ok "no generated secret is in an argument list or the output" || bad "a secret reached an argument list or the output (leaks $leaks, ${#secrets_plain} characters of secrets)"

# --- Hetzner, stubbed: no spend ---------------------------------------------------
cat > "$work/hetzner_stub.py" <<'PY'
import http.server, json, os, sys, yaml
state = {"servers": [], "keys": [], "creates": 0}
work = sys.argv[1]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def authed(self):
        if self.headers.get("Authorization") != "Bearer " + open(os.path.join(work, "token")).read().strip():
            self.reply(401, {"error": {"message": "unauthorised"}}); return False
        return True
    def do_GET(self):
        if not self.authed(): return
        if self.path.startswith("/servers?"):
            return self.reply(200, {"servers": state["servers"]})
        if self.path.startswith("/servers/"):
            return self.reply(200, {"server": state["servers"][0]})
        if self.path.startswith("/ssh_keys?"):
            return self.reply(200, {"ssh_keys": state["keys"]})
        self.reply(404, {"error": {"message": "no route"}})
    def do_POST(self):
        if not self.authed(): return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/ssh_keys":
            state["keys"].append({"id": 7, "name": body["name"]})
            return self.reply(201, {"ssh_key": state["keys"][-1]})
        if self.path == "/servers":
            state["creates"] += 1
            ud = yaml.safe_load(body["user_data"].split("\n", 1)[1])
            open(os.path.join(work, "handed-host-key.pub"), "w").write(ud["ssh_keys"]["ed25519_public"])
            json.dump(body, open(os.path.join(work, "create-request.json"), "w"))
            s = {"id": 42, "name": body["name"], "status": "running", "labels": body["labels"],
                 "public_net": {"ipv4": {"ip": "192.0.2.42"}}}
            state["servers"].append(s)
            open(os.path.join(work, "creates"), "w").write(str(state["creates"]))
            return self.reply(201, {"server": s})
        self.reply(404, {"error": {"message": "no route"}})
srv = http.server.HTTPServer(("127.0.0.1", 0), H)
open(os.path.join(work, "port"), "w").write(str(srv.server_port))
srv.serve_forever()
PY
token="$(openssl rand -hex 32)"
(umask 077 && printf '%s\n' "$token" > "$work/token")
python3 "$work/hetzner_stub.py" "$work" & apipid=$!
for _ in $(seq 50); do [[ -s "$work/port" ]] && break; sleep 0.1; done
NEW_SERVER_HETZNER_API="http://127.0.0.1:$(cat "$work/port")"
export NEW_SERVER_HETZNER_API
# A blank profile needs existing log export and an outside monitor.
# Stop before purchase on old waivers, conflicts or incomplete settings.
for coverage in fresh example-logs example-monitor public-ip cloudwatch-with-ip missing-logs disabled-logs missing-settings missing-heartbeat missing-backup incomplete-cloudwatch quoted-cloudwatch local-monitor inside outside same-server empty-monitor duplicate; do
  repo="$work/$coverage"
  make_repo "$repo" "$coverage"
  supplied=""
  if [[ "$coverage" == outside || "$coverage" == empty-monitor ]]; then supplied="https://monitor.example.test/duplicate"; fi
  rc=0
  (cd "$repo" && scripts/new-server run --answers "$work/answers.yaml" --server hetzner --hetzner-token-file "$work/token" \
      --deadman-url "$supplied" --json </dev/null) \
    > "$work/$coverage.jsonl" 2> "$work/$coverage.err" || rc=$?
  [[ $rc == 3 && "$(code "$work/$coverage.jsonl")" == inventory-invalid \
      && ! -e "$work/creates" && -z "$(git -C "$repo" status --porcelain -- ansible/inventory.yml)" ]] \
    && grep -qF "scripts/new-server run --answers" "$work/$coverage.jsonl" \
    && ! grep -Eq '"step": "server"|private-ping' "$work/$coverage.jsonl" "$work/$coverage.err" \
    && ok "$coverage stops before purchase and leaves the inventory alone" \
    || bad "$coverage must stop before purchase (rc $rc, $(code "$work/$coverage.jsonl"))"
done
# Fixing a setup error must never turn a preview into a purchase.
rc=0
(cd "$work/fresh" && scripts/new-server run --answers "$work/answers.yaml" --server hetzner --hetzner-token-file "$work/token" \
    --dry-run --json </dev/null) > "$work/preview.jsonl" 2> "$work/preview.err" || rc=$?
python3 - "$work/preview.jsonl" "$work/fresh.jsonl" "$rc" <<'PY' && ok "setup retries keep the purchase mode" || bad "setup retry mode"
import json, re, shlex, sys
assert sys.argv[3] == "3"
for path, preview in zip(sys.argv[1:3], [True, False]):
    stop = json.loads(open(path).readlines()[-1])["stop"]
    assert stop["code"] == "inventory-invalid"
    command = shlex.split(re.search(r"(scripts/new-server run .*)$", stop["action"]).group(1))
    assert command[command.index("--server") + 1] == "hetzner"
    assert ("--dry-run" in command) == preview
PY
(cd "$work/outside" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json) \
    > "$work/secret-monitor.jsonl" 2>&1 \
  && ! grep -q 'private-ping' "$work/secret-monitor.jsonl" "$work/outside/ansible/inventory.yml" \
  && ok "an existing encrypted monitor is checked privately" || bad "existing encrypted monitor"
(cd "$work/missing-heartbeat" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json \
    --deadman-url https://monitor.example.test/check) > "$work/answer-monitor.jsonl" 2>&1 \
  && grep -qF 'notify_deadman_url: "https://monitor.example.test/check"' "$work/missing-heartbeat/ansible/inventory.yml" \
  && ! grep -q '_accept_none:' "$work/missing-heartbeat/ansible/inventory.yml" \
  && ok "a supplied monitor completes existing log coverage" || bad "a supplied monitor should complete log coverage"
(cd "$work/fresh" && scripts/new-server run --answers "$work/answers.yaml" --dry-run --json \
    --aws-profile clinic --aws-region eu-north-1) > "$work/aws-preview.jsonl" 2>&1 \
  && grep -q 'notify_heartbeat_region: "eu-north-1"' "$work/fresh/ansible/inventory.yml" \
  && ! grep -q '_accept_none:' "$work/fresh/ansible/inventory.yml" \
  && ok "an explicit profile keeps the AWS setup path" || bad "AWS setup preview"
printf 'domain: clinic.example.test\nowner_email: owner@example.test\nserver: hetzner\nhetzner_token_file: %s\nsmtp_host: mail.example.test\n' "$work/token" > "$work/hz.yaml"
# Whatever can be checked before a purchase is, and a dry run checks it too.
refused_early() {  # <name> <stop code> <arguments>
  local name="$1" want="$2" mode; shift 2
  for mode in "" --dry-run; do
    rc=0
    (cd "$work/fresh" && scripts/new-server run --answers "$work/hz.yaml" --json ${mode:+"$mode"} "$@" </dev/null) > "$work/early.jsonl" 2>&1 || rc=$?
    [[ $rc == 3 && "$(code "$work/early.jsonl")" == "$want" && ! -e "$work/creates" && ! -e "$work/fresh/secrets/apps" ]] \
      || { bad "$name ${mode:-real run} (rc $rc, $(code "$work/early.jsonl"))"; return; }
  done
  ok "$name stops before a purchase, and in a dry run"
}
aws=(--aws-profile clinic --aws-region eu-north-1)
refused_early "a missing Hetzner token file" hetzner-token "${aws[@]}" --hetzner-token-file "$work/no-such-token"
printf '%064d\n' 0 > "$work/wrong-token"; chmod 600 "$work/wrong-token"
refused_early "a token that Hetzner refuses" hetzner-refused "${aws[@]}" --hetzner-token-file "$work/wrong-token"
refused_early "an AWS profile without a region" answer-missing --aws-profile clinic
for call in "configure export-credentials=aws-signin" "sts get-caller-identity=aws-refused" "sesv2 get-account=aws-refused"; do
  echo "${call%=*}" > "$work/aws-refuses"
  refused_early "AWS refusing ${call%=*}" "${call#*=}" "${aws[@]}" --smtp-host ""
done
rm -f "$work/aws-refuses"
# Protection applies even to the administrator, before a server is bought.
repo="$work/protected-repo"
make_repo "$repo"
echo unknown > "$work/protected"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json </dev/null) > "$work/hp.jsonl" 2>&1 || rc=$?
[[ $rc == 3 && "$(code "$work/hp.jsonl")" == github-refused && ! -e "$work/creates" ]] \
  && ok "unreadable branch protection stops before a server is bought" || bad "unknown protection (rc $rc, $(code "$work/hp.jsonl"))"
echo true > "$work/protected"
# The review branch would merge a commit the selected server cannot deploy.
for policy in no-merge-trust empty-merge-trust host-policy host-policy-profile; do
  make_repo "$work/$policy" "${policy%-profile}"
  args=(--answers "$work/hz.yaml" --json)
  if [[ "$policy" == host-policy-profile ]]; then args+=(--aws-profile clinic --aws-region eu-north-1); fi
  rc=0
  (cd "$work/$policy" && scripts/new-server run "${args[@]}" </dev/null) \
      > "$work/$policy.jsonl" 2>&1 || rc=$?
  [[ $rc == 3 && "$(code "$work/$policy.jsonl")" == github-refused && ! -e "$work/creates" ]] \
    && grep -qF 'deploy_trust_github_merges is false' "$work/$policy.jsonl" \
    && grep -qF "scripts/new-server run --answers $work/hz.yaml" "$work/$policy.jsonl" \
    && ok "$policy stops an unusable review branch before purchase" || bad "$policy and review branch (rc $rc)"
done
first=$(( $(wc -l < "$log") + 1 ))
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json </dev/null) > "$work/hp2.jsonl" 2>&1 || rc=$?
tail -n "+$first" "$log" > "$work/review.log"
[[ $rc == 3 && "$(code "$work/hp2.jsonl")" == recovery-key-unconfirmed && ! -e "$work/creates" ]] \
  && grep -q '^git push --dry-run .* HEAD:refs/heads/provision/rekey-clinic-example-test$' "$work/review.log" \
  && ! grep -q '^git push .*:refs/heads/main$' "$work/review.log" \
  && ok "protected main checks the review branch before purchase" || bad "protected main preflight (rc $rc, $(code "$work/hp2.jsonl"))"

# A new review branch accepts a dry push even when main has moved.
upstream="$work/protected-upstream"
git clone -q "$repo.origin.git" "$upstream"
echo updated > "$upstream/upstream.txt"
git -C "$upstream" add upstream.txt
git -C "$upstream" -c user.name=Owner -c user.email=owner@example.test -c commit.gpgsign=false commit -qm "Advance main"
git -C "$upstream" push -q origin main
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json --recovery-key-stored </dev/null) \
  > "$work/hp-stale.jsonl" 2>&1 || rc=$?
[[ $rc == 3 && "$(code "$work/hp-stale.jsonl")" == github-refused && ! -e "$work/creates" ]] \
  && grep -qF 'main on GitHub has commits that this clone does not have.' "$work/hp-stale.jsonl" \
  && grep -qF 'Run git pull --rebase origin main.' "$work/hp-stale.jsonl" \
  && ok "stale main stops before purchase with an empty review branch" || bad "stale protected main (rc $rc, $(code "$work/hp-stale.jsonl"))"
rm -f "$work/protected"
repo="$work/hetzner"
make_repo "$repo"
# A name that already leads elsewhere stops the run before anything is made.
echo 198.51.100.7 > "$work/dns-in-use"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json </dev/null) > "$work/dns.jsonl" 2>&1 || rc=$?
[[ $rc == 3 && "$(code "$work/dns.jsonl")" == dns-names-in-use && ! -e "$work/creates" && ! -e "$repo/secrets/apps" ]] \
  && grep -q '198.51.100.7' "$work/dns.jsonl" && tail -1 "$work/dns.jsonl" | grep -q -- '--dns-names-not-in-use' \
  && ok "a name that is already in use stops the run before a purchase" || bad "a name in use (rc $rc, $(code "$work/dns.jsonl"))"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --dry-run --json </dev/null) > "$work/dns.jsonl" 2>&1 || rc=$?
[[ $rc == 0 ]] && grep '"step": "dns", "state": "warn"' "$work/dns.jsonl" | grep -q '198.51.100.7' \
  && ok "a dry run names the DNS records that are in use" || bad "a dry run with a name in use (rc $rc)"
git -C "$repo" checkout -q -- ansible/inventory.yml
rm -f "$work/dns-in-use"
# --recovery-key-stored on the run that makes the key changes nothing: the run
# stops, and the only copy of the key is kept.
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json --recovery-key-stored </dev/null) > "$work/h0.jsonl" 2> "$work/h0.err" || rc=$?
h0rec="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("recovery_file") or "")' "$(git -C "$repo" rev-parse --absolute-git-dir)/backbar-new-server/state.json")"
[[ $rc == 3 && "$(code "$work/h0.jsonl")" == recovery-key-unconfirmed && -n "$h0rec" && -f "$h0rec" && ! -e "$work/creates" ]] \
  && ok "--recovery-key-stored on the run that makes the key stops the run and deletes nothing" || bad "the flag on the first run (rc $rc, $(code "$work/h0.jsonl"))"
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json --recovery-key-stored </dev/null) > "$work/h1.jsonl" 2> "$work/h1.err" || rc=$?
[[ ! -e "$h0rec" ]] && ok "the next run with the flag deletes the stored key file" || bad "the next run deletes the key file"
[[ "$(code "$work/h1.jsonl")" == email-password && ! -e "$work/creates" ]] \
  && ok "a missing mail password stops before a purchase" || bad "a missing mail password before a purchase ($(code "$work/h1.jsonl"))"
(cd "$repo" && python3 "$work/typed.py" "$typed_mail" "$work/h1.tty" \
  scripts/new-server run --answers "$work/hz.yaml") || true
rc=0
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json </dev/null) > "$work/h1.jsonl" 2> "$work/h1.err" || rc=$?
[[ "$(code "$work/h1.jsonl")" == preflight-gates && "$(cat "$work/creates" 2>/dev/null)" == 1 ]] \
  && ok "new-server creates one Hetzner server and carries on to provision.sh" || bad "Hetzner create (rc $rc, $(code "$work/h1.jsonl")): $(tail -3 "$work/h1.err")"
python3 - "$work/create-request.json" <<'PY' && ok "the server is labelled, runs Ubuntu 24.04 and gets the admin key for root" || bad "the create request"
import json, sys
b = json.load(open(sys.argv[1]))
assert b["labels"] == {"backbar-server": "1", "backbar-alias": "clinic-example-test"}
assert b["image"] == "ubuntu-24.04" and b["server_type"] == "cpx12" and b["location"] == "hel1" and b["ssh_keys"] == [7]
PY
grep -qF "192.0.2.42 $(cat "$work/handed-host-key.pub")" "$work/home/.ssh/known_hosts" \
  && ok "the host key handed over in cloud-init is the one pinned" || bad "the handed host key is pinned"
[[ -z "$(find "$(git -C "$repo" rev-parse --absolute-git-dir)/backbar-new-server" -name 'first-host-key*')" ]] \
  && ok "the first host key's private half is not left on this laptop" || bad "the first host key's private half is removed"
(cd "$repo" && scripts/new-server run --answers "$work/hz.yaml" --json </dev/null) > "$work/h2.jsonl" 2>&1 || true
[[ "$(cat "$work/creates")" == 1 ]] && grep -q 'already exists' "$work/h2.jsonl" \
  && ok "a rerun finds the server and creates no second one" || bad "a rerun creates no second server"
grep -qF -- "$token" "$log" "$work"/h*.jsonl "$work"/h?.err && bad "the Hetzner token reached an argument list or the output" \
  || ok "the Hetzner token is in no argument list and no output"
chmod 644 "$work/token"
rc=0
(cd "$work/real" && scripts/new-server run --answers "$work/hz.yaml" --json </dev/null) > "$work/h3.jsonl" 2>&1 || rc=$?
[[ $rc == 3 && "$(code "$work/h3.jsonl")" == hetzner-token ]] \
  && ok "a token file others can read is refused" || bad "a token file others can read is refused ($(code "$work/h3.jsonl"))"

echo
if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all new-server checks passed"
