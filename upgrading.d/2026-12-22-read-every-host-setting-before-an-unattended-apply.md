## 2026-12-22 — Read every host setting before an unattended apply

Auto-apply: no — look in the server repository's `ansible/` folder, move any setting in `host_vars/` or `group_vars/` into `ansible/inventory.yml`, then run `sudo vps-host-apply --notes-done`

Urgent: yes

This upgrade matters for security, so take it promptly. The server judges the
settings in `ansible/inventory.yml` before it applies its own host layer.
Ansible can also load settings from other files beside the inventory, and the
server did not read those. The server now refuses to apply while the server
repository holds such a file, names it in the "Host play needs you" alert, and
gives the play a copy of the inventory with nothing beside it.
`--notes-done` does not waive the refusal.

`scripts/check-inventory.sh` reports the same file in CI, so the pull request
that brings this upgrade fails on a server that has one. Move each setting
into `ansible/inventory.yml`, and move a playbook or inventory of your own out
of `ansible/`. docs/05, "Where the inventory lives", lists the files that may
stay. `secrets/host/vars.env.sops` may no longer set a login key, a trusted
signer or a gate exception; those belong in the inventory as well.

The protection starts on an existing server once a site play has applied this
version. Until then the server uses the rules of the version it last applied,
so look in `ansible/` yourself before you run this play.
