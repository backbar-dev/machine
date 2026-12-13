## 2026-12-06 — One heavy operation at a time: deploys wait for host plays

Auto-apply: yes

Deploys, site plays, the backups, the restore drill and AIDE now take one
shared lock, so a deploy no longer runs while a host play is part-way
through (docs/12, "The heavy-operation lock"). A deploy waits up to 45
minutes, and if the lock is still held it changes nothing and sends one ntfy
alert, "A deploy did not run". The hourly backup skips its run after 25
minutes of waiting, the backup verify and the restore drill fail after two
hours, and AIDE runs without the lock after four. The site-play lock's file
moves from `/run/vps-site-play.lock` to `/run/vps-heavy.lock`; the play that
installs this change runs under the old file, so a deploy during that one
play is not held back.

**Operator actions.** None beyond the site play. The change touches the
AIDE units in `baseline-hardening`, which `ansible/host-apply-needs-person.tsv`
lists, so `vps-host-apply` will ask a person to run that play rather than run
it itself. To give deploys a longer or shorter wait, set
`deploy_heavy_lock_wait_sec` for the server in the inventory.
