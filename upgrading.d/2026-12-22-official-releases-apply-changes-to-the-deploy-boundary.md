## 2026-12-22 — Official releases apply changes to the deploy boundary

Auto-apply: no — approve, once for each server, that official Machine releases may change the server's own deploy boundary without a person. To approve, run `sudo vps-host-apply --notes-done` after this release deploys. To decline, set `host_auto_apply: false` in the inventory.

A server now applies a change to the files that enforce its deploy boundary by
itself, once it has confirmed that the change comes from an official Machine
release that GitHub published at least 3 days earlier. A change that adds
access still waits for a person, and so does a note that says `Auto-apply: no`.
docs/12, "Changes to the deploy boundary", gives the conditions.

The server judges each update with the rules its last play installed, so this
release needs the same approval as earlier ones. The one command also settles
every older note that the server has not yet applied. Read those notes first,
because some of them name a real action, such as checking a mail relay or a
webhook. A server that has applied this release does not ask about older notes
again.

The host needs outbound HTTPS to `github.com` and `api.github.com`. The server
already uses the first to fetch Machine.

When a release changes the pinned Ansible or one of its collections, the server
now installs every collection into the new set. An unattended apply used to
skip the unchanged ones, and the applies after it would have failed. No release
since 14 December has changed those pins.
