## 2026-12-06 — Backup alerts are sent by ntfy only

Auto-apply: yes

`backup.sh` no longer sends email. A failed backup or verify run writes its
summary to the journal and exits non-zero, and the `OnFailure=notify@` hook on
`backup.service` and `backup-verify.service` sends the ntfy alert, as it
already did. The script ignores `ALERT_EMAIL`, every `SMTP_*` setting and
`NOTIFY_ON_SUCCESS`, so a server whose `/etc/restic/config.env` still sets
them backs up as before and sends no mail.

The backup role no longer installs msmtp. On its next run it removes the
msmtp package and any `/tmp/msmtprc.*` file that an interrupted backup run
left behind; on a box without them, both steps change nothing. Mail from the
apps (the sign-in gateway, Planka) is sent from their own containers and is
unaffected, as is `scripts/aws-ses-setup.py`.

`check-server-files.sh` warns, without failing, when
`secrets/backup/config.env.sops` still names `ALERT_EMAIL` or an `SMTP_` key.
It reads only the key names, which SOPS keeps in the clear, and never
decrypts the file. The post-provision smoke test gives the same warning for
`/etc/restic/config.env` on the box, again by key name only.

**Operator actions.** None are needed before the apply. At your convenience,
open the backup set with `sops secrets/backup/config.env.sops`, delete the
`ALERT_EMAIL` and `SMTP_*` lines, then commit signed and push; the next deploy
installs `/etc/restic/config.env` without them. If the SMTP user existed only
for backup alerts, you can then delete its access key in AWS.
