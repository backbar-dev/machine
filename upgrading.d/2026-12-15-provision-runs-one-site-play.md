## 2026-12-15 — Provisioning runs the site play once, and the ntfy alert token is made first

Auto-apply: yes

`provision.sh` stage 9 no longer mints the alert token inside the ntfy
container and no longer runs `site-quick.yml` a second time. `bash
scripts/setup.sh ntfy-password` now also generates the token on the laptop and
stores it encrypted as `NTFY_AUTH_TOKENS` (`admin:tk_...`) in
`secrets/apps/ntfy/.env.sops`, beside `NTFY_AUTH_USERS` (the admin user with a
bcrypt hash, which ntfy v2.38.3 requires before it accepts a declared token),
and as `notify_ntfy_token` in
`secrets/host/vars.env.sops`. `provision.sh` copies it onto the host line
before the first site play, and stage 9 confirms that the box's `notify.env`
carries it and that ntfy accepts it, or runs the `notify` role alone when
`notify.env` lacks it.

Action for a server repo with the ntfy app that has not been provisioned yet:
run `bash scripts/setup.sh ntfy-password`, then commit
`secrets/apps/ntfy/.env.sops` and `secrets/host/vars.env.sops` signed and
push. The ntfy app passes both through its `env_file`; its `.env.example`
lists them. A server whose inventory already holds a token
is not affected.

`provision.sh` takes the alert token for the inventory from
`secrets/host/vars.env.sops`, so a host line that holds a different token (one
made with the ntfy command line on an older server) is replaced by the SOPS
one. `setup.sh ntfy-password` replaces `NTFY_AUTH_USERS` whenever it makes a
new admin password. Removing the declaration later deletes the admin user and
its tokens in ntfy, which the ntfy README describes.
