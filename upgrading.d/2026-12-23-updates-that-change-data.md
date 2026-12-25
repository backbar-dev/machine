## 2026-12-23 — The deploy engine checks an update that changes an app's data

Auto-apply: no — read what the engine may now do, then run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

This applies only to a server with `deploy_engine: deployd`. The shell engine
works as before.

No account, key or network gains access. The access to approve is the engine's
own: as root, it may now stop an app, copy the app's volumes to
`backbar-snapshots` in Docker's root directory, and put them back.

An image may now carry the label `run.backbar.data`, which identifies the form
of its data. If the new image's value differs from that of the running image,
the engine tries the new version on a copy, closes the app for the update,
takes a snapshot, and checks the new version with no network before it opens.
If a step before the opening fails, the engine puts the old version and its
data back. An image without the label is deployed as before.

An update that changes the sign-in gateway's data waits for a person. When you
run `sudo vps-deploy`, the engine stops the gateway while it takes a snapshot
of the gateway's two volumes, so nobody can sign in for that time.

An update that gives a service a new name, or moves its data to another volume
or folder, also waits for a person.

The host play installs `vps-data-snapshot-expiry.timer`, which deletes a
snapshot after at most 7 days, or once an update that opened and failed is
finished, if that is later. `deploy_engine_private_check_sec` (300) sets how
long the new version has to bring its data up to date.
docs/deploy-engine.md, section 7, "Updates that change data", explains the
steps and the command that accepts a change to existing data.
