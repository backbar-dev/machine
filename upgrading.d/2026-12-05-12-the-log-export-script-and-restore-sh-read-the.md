## 2026-12-05 — The log-export script and restore.sh read the tracked inventory

Auto-apply: yes

On a server whose inventory is tracked (`ansible/inventory.yml`, with the
secret variables in `secrets/host/vars.env.sops`):

- `scripts/server/aws-logs-setup.py` writes the new log-export key id and
  secret into `secrets/host/vars.env.sops` and sets `log_export_s3_uri` and
  `log_export_aws_region` as host variables in `ansible/inventory.yml`,
  keeping its comments. Commit both. A server still on `ansible/hosts` is
  handled as before.
- `set-app-secret.sh --host <variable>` sets one site-play variable in
  `secrets/host/vars.env.sops`, unseen. Names are lower case, and `ansible_*`
  and `vps_*` are refused.
- `restore.sh --from-sops` builds a temporary 0600 `ansible/hosts` from the
  tracked inventory and the host secrets, with the rebuild's access settings
  (docs/09), so it no longer needs `ANSIBLE_HOSTS_B64` in
  `secrets/recovery.sops`. Delete that `ansible/hosts` once the box serves.

Nothing changes on a server. `provision.sh` still reads `ansible/hosts`; a
first server writes it from `ansible/hosts.example` as before, then moves to
the tracked inventory with the docs/05 steps.
