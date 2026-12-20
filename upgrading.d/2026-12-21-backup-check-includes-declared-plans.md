## 2026-12-21 — The backup check compares the set the deploy installs

Auto-apply: no — Review the change to vps-secrets-render, apply the site play, then run `sudo vps-host-apply --notes-done`.

The strict post-provision check compared `/etc/restic` with the rendered
`secrets/backup/` files alone. A server with a declared app that has a
backup plan therefore failed the check, although its backup was correct.
The check now asks `vps-secrets-render --restic-compare` for the intended
set: the base backup files, each declared app's plan added to its service
file, and for a held app exactly what the install did. A missing file, an unknown file or
changed content still fails, and the check prints file names only.

The renderer now records each app the deploy held in
`/etc/restic/held-copies`, with whether it kept the installed file,
installed the secrets file alone or installed nothing. A server deployed before
this change has no record, so a held app's file reads as changed until the
next deploy that does not hold the app.
