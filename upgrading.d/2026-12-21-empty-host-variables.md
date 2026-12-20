## 2026-12-21 — Write a valid empty mapping when a server has no host variables

Auto-apply: no — review the host variables change, then run `sudo vps-host-apply --notes-done`.

A server with no secret host variables produced a variables file that
Ansible rejected as invalid extra variables. Both `site-play.sh` and
`vps-secrets-render --host-vars` now write an empty mapping in that case.
Servers with host variables are unaffected.
