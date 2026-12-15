## 2026-12-16 — A backbar.yaml copy's settings never pass through compose's substitution

Auto-apply: no — this change touches the files that enforce the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

Compose substitutes `$NAME` and `${NAME:-x}` in a compose file and in an env
file from the deploy's environment and the server's own `.env`, so a `$`
copied from `backbar.yaml` could have read a platform secret. The compose
file that `render-backbar-compose.py` writes for a copy now carries no value
from `backbar.yaml` apart from commands and health checks, where every `$` is
written as `$$`. A copy's values are in env files that compose reads with
`format: raw`: `settings.defaults` for the settings' defaults, the copy's own
`.env`, and `<service>.environment` for the literal values `backbar.yaml`
gives. A value that names one of the copy's settings as `${NAME}` is listed in
`environment.plan`, and `vps-secrets-render` now fills it from the copy's own
`.env`, or from `settings.defaults` when the `.env` sets none, and writes
`<service>.env` beside the compose file. A name with neither is empty, and
never falls back to the server's `.env`.

`env_file` with `format: raw` needs Docker Compose 2.30 or later. Machine
does not pin Docker: the docker role installs `docker-compose-plugin` from
Docker's own apt repository, and unattended-upgrades keeps it current from
that origin, so every server already runs a later version (the tests ran on
v5.6.0). `docker compose version` on the server confirms it.

`vps-secrets-render` enforces the deploy boundary. Read its diff, then run
`sudo vps-host-apply --notes-done` on the server once the scaffold bump has
deployed. Until then the installed `vps-secrets-render` ignores
`environment.plan`, so a copy's PostgreSQL service has no password. No
server runs a copy declared in `backbar.yaml` yet, so nothing running is
affected.
