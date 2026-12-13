## 2026-12-05 — The first-server path: setup.sh, a SOPS-aware provision.sh, and secrets kept out of view

`scripts/setup.sh` is a new checklist for a first server, with the steps that
need a person marked as such. `provision.sh` now provisions only servers that
keep their secrets in SOPS: after bootstrap it puts the server's age key into
`.sops.yaml`, re-encrypts `secrets/`, commits and stops until the commit is on
`main`; it makes the box's read-only deploy key before the clone; its
preflight lists every failed gate, `--dry-run` previews every stage, and DNS
for every site host is checked before the run. `--skip-bundle` and
`--force-bundle` are retired. The AWS setup scripts no longer print a secret:
the backup key goes into `secrets/backup/config.env.sops`, the log-export key
into the inventory (then sealed into `secrets/recovery.sops`), and the SES
settings into the gateway's SOPS file; `aws-ses-setup.py --ntfy-token` is
refused in favour of `--ntfy-token-stdin`. `set-app-secret.sh` refuses an app
with no `apps/<app>/` folder and gains `--root`, `--backup-config` and
`--recovery`. The smoke test warns when the dead-man receiver is an IP
address. See `docs/03-provisioning-a-server.md` and `docs/13-secrets.md`.

Auto-apply: no — run `bash scripts/check-server-files.sh --fix` to add the `scripts/setup.sh` shim, and commit it.

**Operator actions.** After bumping the pointer, run
`bash scripts/check-server-files.sh --fix` and commit the new
`scripts/setup.sh` shim. Nothing on the box changes until the next site play,
which only rewrites a comment in the notify defaults. If a script or a habit
of yours runs `set-app-secret.sh root <KEY>` or another name with no app
folder, use `--root <KEY>` instead; a new backup service with no app folder
needs `--create`. If a script passes `--ntfy-token` to `aws-ses-setup.py`,
pipe the token to `--ntfy-token-stdin` instead.
