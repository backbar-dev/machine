## 2026-12-29 — A server can apply the latest release without a wait

Auto-apply: no — approve, once for each server, the changed rules that decide when the server asks a person: a server's own inventory can now shorten the wait of 3 days for an official release

- `host_apply_release_wait_days` in `ansible/inventory.yml` says how many whole
  days old an official Machine release must be before the server applies a change
  to the files that guard it. It is 3 when it is absent, so a server that does
  not set it waits as before. All other conditions stay as they are.
- The server uses the value that its last site play applied. A lower value needs
  a person once, and a missing or malformed value means 3 days.
- The defaults of the `host-apply` role are now among the files that guard the
  server, because they hold this setting's default.

**Operator actions.** Read `docs/12-applying-scaffold-updates.md`, "Changes to
the deploy boundary", then run `sudo vps-host-apply --notes-done` on the server.
If the server's inventory already sets `host_apply_release_wait_days`, this
approval covers that value too.
