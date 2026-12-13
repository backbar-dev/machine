## 2026-12-05 — The server applies its own host layer; the inventory moves into the repo

Auto-apply: no — move the inventory into `ansible/inventory.yml` and `secrets/host/vars.env.sops`, then run one site play by hand

A release-tree server now applies the scaffold's host layer itself. Each
night at 13:10 UTC, `vps-host-apply` compares the applied scaffold with the
deployed one; when they differ and no entry in between says
`Auto-apply: no`, it runs `site-quick.yml` against the box from the
deployed release, first with `--check`, under a lock that every site play
now takes. A flagged entry, a failure or a missing inventory sends one
alert instead. `vps-conformance` checks the host against
`ansible/host-expectations.tsv` after each apply and weekly. The scaffold
also tags a dated release when CI passes on `main`. See docs/12.

The site play now carries a new role, `host-apply`, which installs a pinned
ansible-core in a root-owned venv, the lock helper, the apply and the
conformance check. Both site plays take the site-play lock first, so a play
fails to start while another holds it. A laptop checkout whose scaffold
predates this entry does not take the lock: bump the pointer in every
checkout you run plays from.

The apply never runs unattended over a change to SSH, PAM, sudoers, the
accounts, the Docker daemon or the firewall
(`ansible/host-apply-needs-person.tsv`), over a host-layer change with no
new upgrade note, or over a change to the inventory or the host secrets; it
checks SSH, Docker, admin's sudo and Caddy before and after, and keeps the
play's output out of the journal. While a play holds the lock, the
unattended upgrade and the daily AIDE check wait for it. The play records
the server repo commit it applied in `/var/lib/vps-site-applied-repo`, and
`notify.env` now shell-quotes the ntfy and dead-man tokens.

**Operator actions.**

1. Move the inventory into the server repo. Copy the host's variables from
   `ansible/hosts` into `ansible/inventory.yml`
   (`scaffold/ansible/inventory/inventory.example.yml` shows the shape), as
   host variables, with `deploy_user_public_key` and
   `deploy_admin_public_key` as the literal keys and `provision_data_class`
   set.
2. Move every secret variable (`notify_ntfy_token`, `notify_deadman_token`,
   `log_export_aws_access_key_id`, `log_export_aws_secret_access_key` and
   any other token or password) into `secrets/host/vars.env.sops`, one
   `name=value` line each. Add a `.sops.yaml` rule for `secrets/host/` that
   encrypts to the server key as well as the owner and recovery keys, then
   encrypt with `sops --encrypt --input-type dotenv --output-type dotenv`.
3. Run `bash scripts/check-server-files.sh --fix` to add the
   `check-inventory.sh` and `site-play.sh` shims, then
   `bash scripts/check-inventory.sh`, and commit. Push with `[skip ci]` in
   the last commit's message so that no deploy starts yet. The box's
   secrets renderer predates `secrets/host/` and refuses to deploy a commit
   that carries it, so the deploy has to wait for the play in step 4.
4. Run one site play by hand:
   `bash scripts/site-play.sh scaffold/ansible/site-quick.yml`. This installs
   the role and the new secrets renderer, and records the inventory host.
   Then start the deploy (`sudo systemctl start auto-deploy.service` through
   the admin alias, or `~/deploy` on a server in the default access mode)
   and confirm that the box serves the new commit. From the next deployed
   scaffold on, the server applies the host layer itself.
5. To keep the host layer manual on a server, set `host_auto_apply: false`
   in its inventory before step 4.

`secrets/recovery.sops` still carries the old `ansible/hosts` for a rebuild.
Refresh it once `ansible/inventory.yml` is in place, or leave it until
`restore.sh` reads the tracked inventory.
