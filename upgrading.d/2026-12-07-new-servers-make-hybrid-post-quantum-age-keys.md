## 2026-12-07 — New servers make hybrid post-quantum age keys

Auto-apply: yes

The deploy-user role installs age 1.3.2 from its release (checksum-pinned, in
`/usr/local/lib/vps-age/` and linked from `/usr/local/bin`), because Ubuntu
24.04's age 1.1.1 cannot make hybrid post-quantum keys. A server that has no
age key yet gets a hybrid key (ML-KEM-768 with X25519, `age1pq1…`). A server
that already has a key keeps it unchanged. Nothing uses the Ubuntu age
package any more, so the trim now lists it as unneeded, and removes it on a
server with `trim_apply: true`.
`deploy_secrets_age_pq: false` makes a classical key on a new server instead.

On the laptop, `bash scripts/setup.sh age-keys` creates a hybrid owner key
when there is none (and, with `--recovery`, a hybrid recovery key), and
`setup.sh` now asks for age 1.3.0 and sops 3.12.0 or later. Moving an
existing server to hybrid keys is a re-key and a rotation, described in
docs/post-quantum-plan.md; nothing does it automatically.

A hybrid secret key starts `AGE-SECRET-KEY-PQ-1`, which gitleaks' built-in
rule does not match. The scaffold's `.gitleaks.toml` now has a rule for it;
copy the `age-secret-key-pq` rule into the server repo's `.gitleaks.toml`.
