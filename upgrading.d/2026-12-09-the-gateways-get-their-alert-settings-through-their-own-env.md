## 2026-12-09 — The gateways get their alert settings through their own .env

Auto-apply: yes

The gateway alert settings of the 2026-12-08 note are no longer read from a
compose `env_file` that names `/etc/vps-scaffold/gateway-alerts.env`. The
stack gate refuses an `env_file` outside the app's own folder, so a server
repo that had added that line failed its deploy with `env_file
/etc/vps-scaffold/gateway-alerts.env lies outside apps/auth/`. At each deploy
`vps-secrets-render` now appends `NTFY_URL` and `NTFY_TOKEN` from that file to
the end of every gateway's rendered `apps/<gateway>/.env` (root, mode 0600, not
in the repository or in any log), and adds neither when the gateway's own
secrets file sets either one.

**Operator actions.** None. A server repo that added the `env_file` line to
`apps/auth/docker-compose.yml` (or `apps/auth-<name>/`) deletes it, and the
scaffold bump supplies the rest; the gateway's existing `./.env` entry is the
only one it needs. A server repo made from a template that still carries the
line takes the template's current `apps/auth/docker-compose.yml`.
