## 2026-12-15 — Auto-deploy skips a tick quietly while the release lock is busy

Auto-apply: no — run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

When another run held the `vps-release` lock, such as a deploy started by
hand, `auto-deploy` waited 30 minutes to read the live commit, then exited 75.
That failed `auto-deploy.service` and sent a high "Unit failed:
auto-deploy.service" alert, although nothing had changed. `auto-deploy` now
waits at most a minute for each read it makes before the deploy, and when the
lock is still held it logs one line and exits 0 without an alert. The next
tick deploys as usual. `auto-deploy.service` also counts exit 75 as success.

After a health wait or probe failure that is rolled back, the deploy engine's
last log line now reads "the new release B failed its health wait (…), so
vps-deploy rolled it back and the previous release A is live again", so the
line no longer reads as though the rollback had failed. The exit codes and
alerts are unchanged. The engine is now version 0.1.7.

**Operator actions.**

1. `auto-deploy` is a trust file, so the server waits for a person before it
   applies this change. Once the scaffold bump has deployed, sign in as the
   administrator (on a restricted-mode server, the `-admin` SSH alias) and run
   `sudo vps-host-apply --notes-done`. `--notes-done` stands for every note in
   the range, so first deal with any other note that says `Auto-apply: no`;
   `sudo vps-host-apply --status` names what the server is waiting for.
