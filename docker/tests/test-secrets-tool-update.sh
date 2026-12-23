#!/usr/bin/env bash
# test-secrets-tool-update.sh -- files encrypted by the sops and age pinned
# before the current ones still decrypt with the current ones.
#
#   bash docker/tests/test-secrets-tool-update.sh
#
# The older age-keygen makes a classical and a hybrid post-quantum key, as
# servers hold (docs/13), and the older sops encrypts an env file and a YAML
# file to both. The pinned tools must read the keys and every value, and must
# be able to change a value without disturbing the rest. Renovate's SOPS and
# age updates merge by themselves when this passes.
#
# Linux, with git history (the older versions come from the history of
# pins/host-tools.yml) and the network.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

python3 "$REPO/scripts/host-tools.py" install --previous "$work/old" sops age
python3 "$REPO/scripts/host-tools.py" install "$work/new" sops age
for tool in sops age; do
  cmp -s "$work/old/$tool" "$work/new/$tool" && fail "the two versions of $tool are the same"
done
cd "$work"

old/age-keygen -o classical.key 2>/dev/null
old/age-keygen -pq -o hybrid.key 2>/dev/null
for key in classical hybrid; do
  [[ "$(old/age-keygen -y $key.key)" == "$(new/age-keygen -y $key.key)" ]] \
    || fail "the new age-keygen reads the $key key differently"
done
to="$(old/age-keygen -y classical.key),$(old/age-keygen -y hybrid.key)"

# Values a server has: quoting, an equals sign, a hash, spaces and none.
printf 'API_TOKEN=abc=def#ghi\nGREETING=two words\nEMPTY=\n' > plain.env
printf 'db:\n    password: "p: #1"\n    port: 5432\nlist:\n    - a\n    - b\n' > plain.yaml
printf '{"db": {"password": "p: #1", "port": 5432}, "list": ["a", "b"]}' > plain.json
as_json() { python3 -c 'import json, sys; print(json.dumps(json.load(sys.stdin), sort_keys=True))'; }
printf 'a file encrypted by age itself\n' > plain.txt
old/sops encrypt --age "$to" --input-type dotenv --output-type dotenv plain.env > secret.env
old/sops encrypt --age "$to" plain.yaml > secret.yaml
grep -q 'abc=def' secret.env && fail "the env file was not encrypted"

dotenv=(--input-type dotenv --output-type dotenv)
for key in classical hybrid; do
  export SOPS_AGE_KEY_FILE="$work/$key.key"
  diff plain.env <(new/sops decrypt "${dotenv[@]}" secret.env) || fail "the env file differs with the $key key"
  # Values are compared, not the text: a sops may quote a string another way.
  diff <(as_json < plain.json) <(new/sops decrypt --output-type json secret.yaml | as_json) || fail "the YAML file differs with the $key key"
  old/age -r "$(old/age-keygen -y "$key.key")" plain.txt > "$key.age"
  diff plain.txt <(new/age -d -i "$key.key" "$key.age") || fail "the age file differs with the $key key"
done
ok "the new sops and age decrypt what the old ones encrypted, with both kinds of key"

cp secret.env changed.env
new/sops set "${dotenv[@]}" changed.env '["GREETING"]' '"changed"'
diff <(sed 's/^GREETING=.*/GREETING=changed/' plain.env) <(new/sops decrypt "${dotenv[@]}" changed.env) \
  || fail "a value changed by the new sops disturbed the others"
ok "the new sops changes one value in an old file and leaves the rest"

# The checks above can fail: one changed character of ciphertext.
sed 's/^\(API_TOKEN=ENC\[AES256_GCM,data:\)\(.\)/\1\2A/' secret.env > damaged.env
cmp -s secret.env damaged.env && fail "the damaged copy is the same as the original"
if new/sops decrypt "${dotenv[@]}" damaged.env >/dev/null 2>&1; then fail "a damaged file decrypted"; fi
ok "a damaged file is refused"
