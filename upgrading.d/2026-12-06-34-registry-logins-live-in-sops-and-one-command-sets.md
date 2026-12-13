## 2026-12-06 — Registry logins live in SOPS, and one command sets a secret on every server

Auto-apply: yes

Rebuild drill 2 stopped at its first deploy because the recovery set held no
registry login, so the new box could not pull the private images. Root's
registry logins now come from the repo: `secrets/registry/<host>.env.sops`
holds `USERNAME` and `TOKEN`, and every deploy writes them into
`/root/.docker/config.json` (docs/13, "Registry logins"). The site play no
longer copies logins from the deploy account's `~/.docker/config.json`.
Nothing changes on a server until its repo holds a login, so a server keeps
the root configuration it has today until then.

`provision.sh` and `restore.sh` now check at preflight that every image the
stack names can be pulled, and stop with the command to run when a private
image has no working login. `scripts/fleet-set-secret.sh` is new: it reads a
value once and writes it, signed and marked `[skip ci]`, into every server
repo in `~/.config/backbar/fleet`. `set-app-secret.sh` gains `--registry`
and now hands values to sops on stdin only, which needs sops 3.10 or later.

**Operator actions.** After this pointer is on every server repo
(`check-server-files.sh --fix` adds the `scripts/fleet-set-secret.sh` shim),
make a classic token with the `read:packages` scope only, then run once on
the laptop:

```bash
printf '%s' <account> | bash scripts/fleet-set-secret.sh --registry ghcr.io USERNAME
pbpaste | bash scripts/fleet-set-secret.sh --deploy --registry ghcr.io TOKEN
```

Once each server has deployed, delete the deploy account's old copy as
admin: `sudo rm /home/deploy/.docker/config.json`.
