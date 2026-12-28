# The gateway after a restore

A backup of the sign-in gateway holds whatever had not yet been revoked when
it was taken. Since vps-scaffold-auth 0fb9a4c (#191), the gateway detects a
restore of its database, signs everyone out, cancels every code and open
invitation, and repeats the removals it has recorded since the backup. This
page sets out what the platform does for it, and what a server needs.

The gateway's README ("Backups and restores") describes the detection itself.
In short, the gateway keeps a generation in its database and in a second
volume, the restore guard, which the backups leave out. A database behind the
guard, or one carrying another guard's lineage, is treated as restored. The
guard also holds the ledger, the gateway's record of removals, each line
sealed with `DATA_ENCRYPTION_KEY`.

## The guard volume

The gateway's service sets `RESTORE_GUARD_DIR=/guard` and mounts a named
volume there, in the same change as `read_only: true`:

```yaml
services:
  auth:
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
    read_only: true

volumes:
  auth_data:
  auth_guard:
```

A second gateway follows the same pattern with its own names, for example
`auth_quizbot_guard:/guard` under the service `auth-quizbot`.

The renderer refuses a gateway whose guard is unsound
(`docker/check-restore-guard.py`). The check reads what Docker Compose makes
of each enabled app (`docker compose config --format json`), so anchors,
`extends`, nested includes, `env_file` and the root include list's override
files are read as on the box, from wherever those files are. With Docker
present, it reads every enabled app this way. Without Docker, it refuses any
app that mentions `RESTORE_GUARD_DIR` in a file it reads, its own directory
or a file named by `extends`, `env_file` or `include`, followed to any
depth. The guard must be a writable named volume whose
key ends in `_guard`, declared in the project with no `name`, `external`,
`driver` or `driver_opts`, and the service must run with `read_only: true`.
A tmpfs, an anonymous volume or a bind mount at the guard is refused, and so
is any other mount inside it, a guard mounted through `volume.subpath`
(the ledger would sit where the log export never looks), another service
that mounts the guard volume writable, `RESTORE_GUARD_DIR` set in the app's
secrets, and a mention of the variable that sets it on no service. Only the
gateway writes its guard. In every enabled app, the check refuses a writable
mount of a Docker volume named `*_guard` other than the gateway's own (an
`external` volume named `deploy_auth_guard`, say), and a writable bind of a
guard's directory or of a directory above the volumes directory. It also
refuses a local volume whose `driver_opts` bind such a directory (`type:
none`, `o: bind`, `device: …`), a `volumes_from` that reaches a gateway's
service, directly or through another service, and any writable
`volumes_from` a container. Each path is judged with `./`, `//`, `..` and
links resolved. The files are read without interpolation, so a writable
mount whose bind source, volume `name` or `driver_opts` device holds a
variable is refused too: on the server the variable could name the guard.
A read-only mount, or a `volumes_from` taken with `:ro`, is allowed. Without these rules, every recreate would empty the guard,
and every deploy would look like a rebuild and sign everyone out. The
gateway's own `-check-config` refuses a guard directory that is not a mount
point, and the pre-deploy check runs it once the server labels the gateway
with `vps-scaffold.deploy.precheck: "-check-config"`.

## Backups

`backup.sh` never backs up a Docker volume named `*_guard`. It leaves it out
whether a service's `BACKUP_PATHS` names the guard, a path inside it, or a
directory above it, and a service whose every path lies inside a guard fails.
`restore.sh` passes the same exclusion to every restore, so an older
snapshot that still holds a guard never writes it back.

A `BACKUP_PATHS` entry that is a symbolic link backs up no data: restic
stores the link itself, not what it points at. Name the real directory.
`check-backup-coverage.py` lists a guard as "never backed up".

The gateway's data volume is backed up as before. On a server where the
database is restored on its own, the restore must also delete `auth.db-wal`
and `auth.db-shm`, and `restore.sh` does this.

## The ledger leaves with the logs

The log export ships `/var/lib/docker/volumes/deploy_auth_guard/_data/ledger`
every hour (`log_export_extra_paths`). Only `ledger/` leaves the box:
`log-export.sh` never ships a guard's `generation` file, or its `lines` file,
which holds the number of the last line in the ledger. That holds even when a
setting names the whole volume or reaches the guard through a link, and
`log-export.sh` never follows a link out of an exported directory. A second gateway's ledger is added to
`log_export_extra_paths` in the server's inventory, with the four default
entries kept.

## Going back after an update

A person's deploy that changes the form of the gateway's data keeps a snapshot
of both volumes first. docs/deploy-engine.md, section 7, "Updates that change
data", gives the steps to go back to it.

## Restoring on the same host

`sudo /opt/backup/restore.sh --service auth` handles the gateway by itself.
It takes a service's paths from the latest snapshot as well as from
`BACKUP_PATHS`, so a setting changed since the backup cannot let the
gateway's database past. It compares each path in its canonical form, with
`./`, `//`, `..` and links resolved. When a path lies in or above the data
volume of a compose service that sets `RESTORE_GUARD_DIR` (`/` included),
`restore.sh` holds the deploy lock and then works through the steps below.

Before the first service is restored, `restore.sh` checks that the server has
the record of removals that each gateway needs. It reads the gateway's lineage
from the database in the backup, and looks for lines of that lineage in the
guard's ledger, the first of them no later than the backup. When there are
none, or when the backup holds no lineage or more than one, or cannot be read,
it restores nothing, gives the reason, and asks for `--gateway-ledger-dir DIR`
or `--no-gateway-ledger`. A copy given with `--gateway-ledger-dir` must hold
lines of the same lineage. `restore.sh` refuses a copy that belongs to another
gateway before it stops anything, and the server's own record is left as it is.

1. It reads the snapshot into a private folder, and then stops the gateway.
2. It moves the files into place, and deletes the `-wal`, `-shm` and
   `-journal` files of the database that it replaces. If a file cannot be
   placed, its side files stay, the gateway is left stopped, and the command
   that repeats the restore is printed. A repeat uses the same snapshot and the
   same `--gateway-ledger-dir`, which has to be there still. If the restore
   is given up before the ledger copy is in place, `--give-up` says so. Do
   not start the gateway then, and restore it again before the next deploy.
3. It runs `cd -P /opt/deploy && COMPOSE_PROJECT_NAME=deploy docker compose run --rm --no-deps -T auth -after-restore`.
4. It starts the gateway with `cd -P /opt/deploy && COMPOSE_PROJECT_NAME=deploy docker compose up -d auth`.
5. Once the gateway is healthy, it runs `-check-revocations`, which must pass.

If `-check-revocations` fails, the gateway keeps serving with everyone
signed out, the restore exits non-zero, and `restore.sh` sends an urgent
alert. The alert names the failure and gives the commands that finish the
job.
Stopping the gateway would close every app's sign-in, while a removed
passkey or authenticator that works again can be removed by an
administrator from the admin pages. The same alert is sent when the
gateway is not healthy after the restore.

The record itself can have a gap: a line that is missing or cannot be read, or
a removal that the gateway made and could not write to it. When a gap is the
only thing that keeps `-check-revocations` from passing, the check exits 3.
`restore.sh` then sends its alert, finishes, and exits 93, because the data is
restored and restoring again would not fill the gap. A rebuild with
`scripts/restore.sh` prints a warning and carries on. First remove again, from
the admin pages, any access whose removal the record may have lost. Then accept
the gap on the server, as root:

```bash
cd -P /opt/deploy && COMPOSE_PROJECT_NAME=deploy docker compose run --rm --no-deps -T auth -accept-record-gap
```

The gateway adds a sealed line to its record that names the gap and the time,
and the check passes from then on. A gap that appears later fails it again. So
does a restore of a backup from before the gap was accepted, because that
backup lacks what you removed by hand. A restore without the gateway's record
leaves a gap to accept as well. If
the lines cannot be read because `DATA_ENCRYPTION_KEY` was rotated, set the
earlier key first (see "Rebuilding a host" below) instead of accepting the gap.

A restore of every service reports each service that failed, the gateway
included, and exits non-zero.

The gateway then signs everyone out, repeats the removals made since the
backup from the ledger in its guard, and emails the administrators.

The scratch restore never does any of this. `restore-drill.sh` restores into
a scratch directory, or into a database of another name with `--no-files`,
and `restore.sh` runs the gateway's steps only when it restores the live
files.

If `-after-restore` fails, the gateway is left stopped, and `restore.sh`
prints the command that repeats the restore. A gateway image older than
0fb9a4c cannot run `-after-restore`. For one, `restore.sh` says so and starts
it, and an administrator signs everyone out from the admin pages.

## Rebuilding a host

On a rebuilt host the guard starts empty, and the ledger in it is gone. The
newest copy is in the log bucket, which the box's own credentials can only
write to. `restore.sh --real` stops before it bootstraps the server and prints
the complete command that fetches the copy. Run it on your computer, with
credentials that can read the bucket, the Python module `boto3` and the package
`zstd`:

```bash
python3 scaffold/scripts/server/fetch-gateway-ledger.py \
  --s3-uri s3://myorg-vps-logs/prod-host1 --host prod-host1 \
  --volume deploy_auth_guard --out ledger.tar
scripts/restore.sh --real --gateway-ledger ledger.tar <new-ip>
```

When a run is repeated after the site play has installed `zstd` on the new
server, the printed command names that server with `--unpack-on`, and your
computer needs no `zstd`. If the old server was still running when you fetched
the copy, fetch it again before the data restore, because removals made since
then are not in it.

`fetch-gateway-ledger.py` keeps the newest copy of each guard's ledger, and
prints how far each copy reaches. A second gateway's guard is named with
`--volume deploy_auth_<name>_guard`, beside `--volume deploy_auth_guard`.
`restore.sh` reads only regular-file ledger members, needs a copy for every
guard the server declares, copies them to the box, and passes them to the
data restore. The on-box restore refuses a gateway with no copy before it
stops anything, unless `--no-gateway-ledger` is given. It prints the
backup's time beside each copy's newest line, so that a stale copy is seen.
Once the backup is restored, and before `-after-restore`, the copy replaces
`ledger/revocations.jsonl` in the guard. The copy is written inside a
throwaway container running as uid 65532, with no network and only the guard
volume mounted. That container runs the Caddy image the scaffold pins, so no
root process resolves a path in a directory the gateway can write. The file
is installed with mode 0600, in a directory with mode 0700. It is never
merged with the ledger the fresh gateway wrote, and the guard's `generation`
file is never restored. The gateway then repeats the
removals the copy holds and tells the administrators how far the copy
reached.

A real rebuild of a server whose gateway has a guard stops at the start
until `--gateway-ledger` or `--no-gateway-ledger` is given. Without
the ledger, the gateway asks its administrators to repeat every removal made
since the backup.

If `DATA_ENCRYPTION_KEY` was rotated after the copy was sealed, the gateway
cannot open its lines, and `-check-revocations` reports lines that cannot be
read. In that case, set `DATA_ENCRYPTION_KEY_PREVIOUS` to the earlier key in
the gateway's settings, deploy, and run the restore again. The gateway seals
its ledger again under the new key at the first start after a rotation, so
only a copy taken within the hour before a rotation is affected.

## The drill

Stage 9 of the drill programme (`scripts/drillbox/drill-rebuild.sh --stages
provision,revoked-credentials --gateway-image IMAGE`) runs the whole cycle on
a disposable drill box with the real gateway image and the scaffold's own
scripts. It sets up an administrator's authenticator, backs up, and then
removes the authenticator. It runs the scratch restore, which must leave the
gateway alone, then the same-host restore, then the log export, and then a
rebuild with the exported ledger. After each restore, `-check-revocations`
must pass, and the stage's report gives how far the ledger reaches.

## The guard contract

The gateway's catalogue, `deploy/auth.caddy`, declares on its first line the
version of its guard snippets (`# guard-contract: N`). A server's
`apps/auth/auth.caddy` is a copy of it. The renderer writes `@contract N` into
each gateway's app-roles manifest, and server CI runs the pinned image's
`-check-guards` on the catalogue (`check-guard-contract.sh`).

An image checks the snippets of the versions it knows, and refuses a catalogue
with a newer one in CI. So change the image and `auth.caddy` in one
commit, and never copy `auth.caddy` before the image. Deploy the Machine
version that was tested with the image first, in a push of its own. On the
server, a gateway starts with an older or a newer version in its manifest,
so neither an update nor a rollback of the image stops the sign-in.

| Version | What it adds |
|---|---|
| 6 | Each address holds a session of its own. |
| 7 | The guards and `public_route` settle which `Cross-Origin-Opener-Policy` a page keeps, as the route renderer does for every site. |
