## 2026-12-26 — The checklist names the signing key, and an outage is still alerted

Auto-apply: yes

- The checklist of `bash scripts/setup.sh` names a missing `AUTH_SIGNING_KEY`,
  and an `apps/auth/signing-keys.pub` that is missing or lists no key, with what
  to do about each. A server whose gateway has no signing key therefore shows
  the step for the gateway's keys as not done. Nothing else on it changes.
- `vps-deploy-poll` still sends its alert that the server cannot reach its
  repository when no start of a deploy is left. The alert then says that the
  next daily automatic deploy tries again.
- Once an interrupted deploy has been finished without contact, the commit that
  waits is started again without waiting for the daily deploy. A deploy that
  ended at its own fetch no longer counts as a start.
- A deploy that renames an app with a fixed subnet is refused before anything
  changes, by `server-push check` and by the server's stack gate. The text names
  both apps, the subnet and the line to change. Until now Docker refused the new
  network in the middle of the deploy.
- The stack gate removes a network that an app left behind when a new network
  needs its subnet, no container has it, and the release that a rollback returns
  to does not define it.
- The alert "Auto-reboot disarmed" begins by saying that you need do nothing if
  you forced the restart or the power failed. The guard itself has not changed.
- The host play stops and masks `cloud-init-hotplugd.socket`, and clears the
  failed state of its service, on a server that has them. The hook failed for
  Docker's network interfaces, and systemd then called the server "degraded". A
  network card that you add at the provider later needs a restart, or
  configuration by hand.
- `restore.sh` handles a backup that holds only a copy that an app makes of its
  own SQLite database, such as `/data/snapshot/app.db` for `/data/app.db`. Until
  now the copy went back to its own place alone, the app started with an empty
  or unchanged database, and the restore reported success. The copy now also
  replaces the database that the app opens, and the database that was there is
  kept beside it. When it is not certain which file the app opens, the restore
  is refused before anything is stopped, and the text names the new setting
  `SQLITE_LIVE`. Older snapshots are covered too.
- The restore drill puts each SQLite database where a restore would put it, and
  compares its tables and numbers of rows with the backup's. A drill can
  therefore fail for a service whose restore would be refused. The report says
  when the app made its copy, and warns when the copy holds no rows.
- When the backup holds several copies of the database that `SQLITE_LIVE` names,
  such as one for each day, the restore puts them in their own places, leaves
  the database as it is and exits with code 94. It names the newest copy, and
  docs/09-recovery.md says how to use it. A rebuild goes on, and ends in the
  same way.
- The server sends one alert for each service that backs up only such a copy,
  and the check of the server repository warns about it. Nothing fails.
- A rebuild with `scripts/restore.sh --real` asks for the sign-in gateway's
  record of removals before it bootstraps the server, not after the site play.
  It prints one complete command that fetches the record, and complete commands
  to re-run with. Until now the host name in it could be empty. The command
  needs `zstd` and `boto3` on your computer, and the text names each one that is
  missing. On a repeated run the new server unpacks the archives instead.
- A rebuild with `scripts/restore.sh --real` opens the sites as soon as the DNS
  records are right, and runs the full site play afterwards. Until now visitors
  got a certificate error until that play had ended, which can take most of an
  hour. Backups, automatic updates and alerts start again with the play, and the
  screen says so. The server also sends an alert when the sites are open, and
  another when the backups run again. If the play fails, a repeated run goes on
  with it.
- A deploy or a site play that waits for the server's lock for heavy jobs says
  at once which job holds the lock and how long it waits at most, and prints a
  line every 5 minutes.
- The setup guide and the help of `scripts/new-server` say what the dry run
  checks for a server that you have already rented.

**Operator actions.** None is needed for the update. If the alert names a
service, set its `BACKUP_PATHS` to the whole data folder, or set `SQLITE_LIVE`
if the database is left out on purpose (docs/09-recovery.md, "A backup of the
app's own copy").
