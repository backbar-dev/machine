## 2026-12-08 — Fewer watchdogs, one command for the heartbeat, and an on-box ownership watch

Auto-apply: yes

This change consolidates the watchdogs, so that each failure is reported by
one check that runs on the server and needs no person to install it.

**The CloudWatch heartbeat is part of commissioning.** `provision.sh` makes
the heartbeat in its AWS stage, in the same `aws login` session as the
backups, and no longer stops at a gate until a person has run
`heartbeat-setup.py` by hand. `restore.sh` re-checks it on a real rebuild when
an `aws login` session is open, and says so when none is. A server that
already runs without the heartbeat is brought onto it with one command, run
once from the server repository after `aws login`:

    python3 scripts/heartbeat-setup.py enable

`enable` makes the stack, the topic and the key when they are missing, proves
the path with a test alarm that must reach ntfy, sets
`notify_heartbeat_cloudwatch: true` in `ansible/inventory.yml`, and makes one
commit. It changes nothing on a second run. Pushing that commit is the only
step left, and the server applies the setting by itself.

**`backup-freshness` is folded into `vps-job-freshness`.** The hourly job
check now also reads each required backup service's success stamp and alerts
when one is older than `BACKUP_STALE_HOURS` (default 3), or N + 2 hours for a
service backed up every N hours. That is the whole of what `backup-freshness`
did, so no coverage is lost. The backup role removes `backup-freshness`, its
units and its job record from each server.

**Three server workflows are retired.** `container-security.yml`,
`digest-freshness.yml` and `maintenance-day.yml` are now `retired` in
`server-files/MANIFEST`, so `check-server-files.sh --fix` deletes them from a
server repository on its next scaffold bump, and the reusable
`server-container-security.yml` is gone with its only caller. The on-box
`vuln-scan` scans every running image daily, and `vps-image-age` and
Renovate's own pull requests show a stale pin, so none of the three checked
anything that was not checked elsewhere. A quarterly issue that a person must
close is not an alert. Renovate Automerge no longer requires the app image
scan before it merges a pull request that changes an app's compose file; its
other required checks are unchanged. The shim `scripts/check-digest-freshness.sh`
is retired too, and the scaffold's own copy remains for use by hand.

**`compliance-audits` is repaired.** Its last 30 runs failed on the same
line, because the 7 December check that a host name is a plain DNS label
refused the CI inventory's `ci_runner`. The inventory now names the host
`ci-runner`.

**An ownership and domain-expiry timer runs on each server.**
`vps-ownership-watch.timer` runs weekly, reads the deployed release's
`vault.yaml`, and sends an ntfy alert for a domain within 60 days of expiry,
a date that has passed or falls due, and any new finding in the ownership
register. It runs the scaffold's `domain-expiry-watch.py` and
`check-ownership.py`. A release with no `vault.yaml` is skipped without an
alert. The public `domain-expiry-watch.yml` stays for the platform's own
`docs/external-dependencies.yaml`, which now lists `backbar.run`.

**earlyoom now sends an alert.** `vps-earlyoom-watch.timer` reads the journal
every five minutes and sends one ntfy alert naming each process earlyoom
stopped. Until now the kill was recorded only in the journal.

**The gateways receive the server's ntfy settings.** The notify role writes
`/etc/vps-scaffold/gateway-alerts.env` (root only, mode 0600, never in the
repository or a log) with `NTFY_URL`, which is `https://ntfy.<DOMAIN>/alerts`
built from `DOMAIN` in the deployed release's `.env`, and `NTFY_TOKEN`, which is
a token of its own. The notify role makes, on the box and without a person, an
ntfy user `gateway-bot` with write-only access to the `alerts` topic
(`vps-gateway-alerts`), and keeps its token in that file; it is not the admin
token, and it can neither read nor subscribe to the topic. Each run also
checks that `gateway-bot` is a plain user with that one grant and corrects it
otherwise, keeps the token while ntfy still lists it, and removes every other
token for the user (a token can mint more through ntfy's account API, and those
outlive it). When ntfy cannot be read, the file is left as it is and the run
fails. ntfy has no setting to keep write-only users off the account API;
`ntfy.caddy` could refuse `/v1/account*` to non-admin tokens, which this change
does not build. No compose file names that path (the stack gate refuses an
`env_file` outside the app's own folder): each deploy appends the two settings
to every gateway's rendered `apps/<gateway>/.env`, which the compose file
already reads (see the note of 2026-12-09 on this).

Nothing is set by hand per server. `notify_gateway_ntfy_url` overrides the
address when ntfy is served elsewhere, and `notify_gateway_alerts_enabled: false`
removes the file. The file is written after the first deploy has a `DOMAIN` and
removed when the server has no ntfy.

**Operator actions.** None are needed for the host layer, which the server
applies by itself. A server that has no CloudWatch heartbeat yet runs the one
command above, once. A server that sets `notify_deadman_url` keeps it. A server
repository whose `renovate.json5` lists the three retired workflows under
`ignorePaths` may leave the entries in place.
