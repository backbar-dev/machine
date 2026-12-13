## 2026-12-07 — The deploy engine (opt-in, off by default)

Auto-apply: yes

`vps-deployd` (docs/deploy-engine.md) can now take over the deploy from the shell wrapper
on a release-tree server. It keeps a journal that it reconciles after a
crash, prints and stores a plan of each deploy and refuses one whose
inputs changed after planning, checks disk and inodes before the pull,
moves blue/green apps through a candidate container without dropping a
request, and verifies each deploy in five layers. `vps-deploy` stays the
entry point; on an opted-in server it takes the heavy-operation lock and
waits for apt as before, then hands the run to the engine.

Nothing changes until a server sets `deploy_engine: deployd`. Such a
server also gains `vps-deploy-resume.service`, which finishes an
interrupted deploy at boot; `auto-deploy` does the same at its next run.
An administrator can send every deploy back through the shell wrapper by
creating `/etc/vps-scaffold/deploy-engine-off`, and the engine a play
replaces is kept as `/usr/local/sbin/vps-deployd.prev`. The play then
downloads the engine and installs it only if it matches
`deployd/SHA256SUMS` in this scaffold commit. The release-tree settings
gain five `DEPLOY_*` lines in `/etc/vps-scaffold/release.env`, which the
shell wrapper ignores.

**On every server, engine or not:** `auto-deploy` now also runs a deploy
when the live release is not the commit last brought up
(`/var/lib/vps-deploy/last-deployed`), which happens only when a deploy
stopped between its switch and its bring-up. `auto-deploy` makes that
retry once for each pair of live and last-deployed commits and records the
pair in `/var/lib/vps-deploy/auto-retry`, so a fault that recurs sends one
alert rather than one at every timer run. A shell deploy also removes the
engine's bring-up marker once it has recorded its commit, and `auto-deploy`
ignores the engine's journal files unless the engine deploys and is not
switched off. On a server that stays on the shell nothing else changes.

**Operator actions.** None for a server that stays on the shell. The change
touches `deploy-user/tasks`, `deploy-user/defaults` and
`baseline-hardening/defaults`, which `ansible/host-apply-needs-person.tsv`
lists, so `vps-host-apply` will still ask a person to run the play; the play
itself needs nothing more. To switch a server over to the engine: run
it on the staging server first, then set `deploy_engine: deployd` in that
server's inventory, run the site play, and watch the first deploy (`sudo
journalctl -u auto-deploy.service`, then `sudo vps-deployd status`). Caddy
must already run with the admin socket (the note "Caddy's admin API listens
only on a unix socket"). Zero-downtime switching and automatic rollback
both follow each service's `vps-scaffold.deploy.migration` declaration
(docs/04, docs/deploy-engine.md). To go back, set `deploy_engine: shell` and run the play.
