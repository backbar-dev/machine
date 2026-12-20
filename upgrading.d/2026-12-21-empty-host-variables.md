## 2026-12-21 — Write a valid empty mapping when a server has no host variables

Auto-apply: no — Review first. With no secret host variables, keep a second session open. In the updated server repo on a laptop, run `bash scripts/site-play.sh scaffold/ansible/site-quick.yml --check`. If it passes, repeat without `--check`. Other servers use `sudo vps-host-apply --notes-done`.

A server with no secret host variables produced a variables file that
Ansible rejected as invalid extra variables. Both `site-play.sh` and
`vps-secrets-render --host-vars` now write an empty mapping in that case.
Servers with host variables are unaffected.
