---
title: Backups and logs
summary: How the scaffold backs up each tool's data, proves each month that the backups restore, ships the server's logs to an archive that cannot be rewritten, and rebuilds a lost server.
weight: 5
lastmod: 2026-12-05
---

## Backups

The scaffold backs up each tool's data with restic, into an object-storage
bucket outside the server. Each tool has its own restic repository and its
own encryption password, so a tool's backups can be read only with that
tool's password. A server's backup settings, passwords included, live
encrypted in its repository and are installed by every deploy, so the
server's backup configuration is always the one that was reviewed.

| What is backed up | How the copy is made |
|---|---|
| A PostgreSQL database | A dump taken inside the database's own container and streamed into the snapshot. |
| Files in a volume | The named paths, with any exclusions the tool's settings give. |
| A SQLite database among those files | A consistent copy made with SQLite's online backup, so that the snapshot never holds a file caught halfway through a write. |

Backups run hourly by default. A tool whose data is large but changes
rarely can be backed up every few hours instead. The backup job runs at the
lowest processor priority and at a capped disk rate, so that it gives way to
the tools while it runs.

Snapshots are kept by a schedule that each server sets. The scaffold's
default keeps seven daily, four weekly and six monthly snapshots. When a
tool stops being backed up, for example because it has been retired, its
snapshots age out by the calendar rather than being kept for ever. The
bucket keeps replaced or deleted objects for a further 90 days, which is
the window for recovering from a deletion made with the server's own
credentials.

## Proving the backups restore

A backup that has never been restored is a hope, not a control. The
scaffold checks the backups at three levels.

| Check | When | What it proves |
|---|---|---|
| Freshness | Continuously | Every tool has been backed up within its expected interval. A timer that stopped firing or a backup that hangs raises an alert. |
| Verification | Weekly | The restic repository is intact. Restic reads a sample of the stored data, then applies the retention schedule and prunes. |
| Restore drill | Monthly | The latest snapshot of every tool restores. A database is restored through the real restore path into a throwaway database, which is then dropped. Files are restored into a scratch directory, after a check that the disk has room. |

The restore drill writes a dated report for each tool: the snapshot, its
age, how long the restore took, and whether it passed. A snapshot older than
26 hours fails the drill. The report is the evidence that backups are
tested, and it records the recovery point and recovery time the server
actually achieved. Live data is never touched by the drill.

## The limit of the backups

The server's own backup credentials can delete and overwrite snapshots,
because restic needs that right to prune. A person who had taken over the
server could therefore damage its backup history. The bucket's 90-day
history of replaced objects is the defence: after a suspected compromise,
the history is recovered with credentials held outside the server, and the
timeline is checked against the log archive, which the server cannot
rewrite.

## The log archive

Every hour, the server packs everything new in its system journal, its raw
audit logs, Caddy's access logs, each app's own log and any kernel crash
records into one compressed archive. Each archive's fingerprint is chained to the previous
archive's, so editing or removing any earlier archive breaks the chain. The
archive is uploaded to a bucket that has Object Lock enabled, using
credentials that may add objects and do nothing else. A person who had
taken over the server could stop future exports, which the silence would
reveal, but could not rewrite the record already sent. An upload that fails
is kept on the server and sent before the next archive, so the chain stays
in order.

Caddy's access log records each request's address, status and, on a guarded
page, the person who made it. Tokens in addresses, such as a sign-in link or
an unsubscribe link, are replaced before the line is written. The server
keeps up to 90 days of access log, and the archive keeps the rest.

Each app writes its log to files of its own, a few megabytes at most, so an
app that writes far too much can push out only its own earlier lines. The
archive carries each app's lines in a folder of its own. Before a deploy
replaces an app's container, the server saves the lines that container has
not yet sent, because its files go with it.

## Rebuilding a lost server

A rebuild needs three things: the server's repository, one of the owner's
age keys, and the logins for the domain registrar, the hosting provider and
GitHub. The repository holds every setting, the backup configuration and
the inventory as ciphertext in SOPS, so
the recovery key in the password manager is the one thing that must be kept
safe.

The scaffold's restore script provisions a fresh server from those inputs,
re-encrypts the settings to the new server's own key, deploys the stack and
restores the data, and stops only for the steps that need a person, such as
merging the re-encryption commit and moving the DNS. The scaffold's recovery
document asks for a rebuild drill on a throwaway server at least once a
year and keeps a log of how long each drill took. A provider's own snapshots
are a convenience for rolling back a bad upgrade, not a backup, because
they sit in the same account as the server.
