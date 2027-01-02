# Recovery — Rebuilding the Box

The scaffold's backup story (restic + restore drills) proves the **data**
restores. This runbook covers the other half: the **box** is gone — provider
outage, corrupted host, fat-fingered teardown — and you need a serving
replacement. A set-and-forget host earns that name only if this path is
written down and has been walked at least once.

## What a rebuild needs

Three inputs. If you have all three, the box is cattle; missing any one, it's
a pet with no vet.

1. **The server repo** — everything reproducible: hardening, compose files,
   routes, this scaffold. Lives on GitHub; nothing to do.
2. **The recovery set** — everything deliberately NOT in git in plain form:
   `ansible/hosts` (inventory + tokens), the server `.env`, `apps/*/.env`,
   and the backup credentials (including the **restic repository password** —
   without it the offsite backups are undecryptable). A server that keeps its
   secrets in SOPS ([13-secrets.md](13-secrets.md)) holds all of this in the
   repository as ciphertext: the env files under `secrets/`, the restic
   configuration under `secrets/backup/`, the login the server pulls its
   private images with under `secrets/registry/`, and the inventory in
   `secrets/recovery.sops`, which is encrypted to the owner and recovery keys
   only. The recovery set is then the repository plus either of those two age
   keys, and the **recovery key in the password manager** is the one thing to
   keep safe; there is no bundle to refresh, and the renderer installs the
   restic configuration into `/etc/restic` at every deploy so the box cannot
   drift from the repository. `post-provision-smoke-test.sh` confirms the set
   is in SOPS and that `/etc/restic` matches it.
3. **Out-of-band access** — the DNS registrar login, the VPS provider login,
   and the GitHub account. These live in the password manager, not on the box.

## A lost computer

The server keeps running when the computer that set it up is lost, and it does
not need a rebuild. `secrets/recovery.sops` holds a copy of the administrator,
signing and owner keys. Only the owner key and the recovery key open that
file, and the server holds neither.

1. On the new computer, sign in to GitHub and clone the server's repository, as
   steps 1 to 3 of its `SETTING-UP.md` describe.
2. Run `scripts/new-server recover`, and paste the recovery key from your
   password manager when the command asks for it.
3. Sign in with `ssh <alias>`. The first time, `ssh` shows the server's host key
   and asks whether to go on.

`recover` makes no key. It writes the saved keys back, restores the SSH alias
and the signing settings, and never writes the recovery key to the disk. It
stops before it writes anything if another key is in the way.

If the computer was stolen while it was unlocked, or its disk was not
encrypted, treat the three keys as exposed once you are back in.
Replace them, and every secret that the owner key could open
([13-secrets.md](13-secrets.md)).

`new-server` and `provision.sh` save the keys at set-up. On an older server, or
after you replace one of the keys, run `scripts/new-server save-keys` and push
its commit. The command leaves out a key that has a passphrase, and says so. On
a Mac, earlier releases gave the administrator key a passphrase that only the
login keychain holds. That key cannot be saved, so a lost Mac still means that
administrator key is lost.

`save-keys` saves nothing while a third key can open `secrets/recovery.sops`.
The signing and owner keys also open your other servers, so a colleague's key
on that rule would reach them too.

If `secrets/recovery.sops` holds no keys and the computer is gone, the recovery
key still opens the secrets and rebuilds the server, as the rest of this page
describes.

## Provider snapshots (second lane)

Enable the provider's automated snapshots/backups if the plan offers them —
they're near-free and turn "rebuild from scratch" into "roll back" for whole
classes of failure (bad kernel, botched upgrade). Treat them as a convenience
lane only: snapshots live with the same provider account as the VPS, so the
restic offsite repo remains the real backup.

## The rebuild drill

Do this once for real (a throwaway VPS costs cents/hour), record the time,
then repeat roughly **annually** and after any structural change to
provisioning. The point is not the ceremony — it's discovering the missing
step while it's cheap.

**Fast path — `./restore.sh`:** your server repo ships `scripts/restore.sh`,
which runs every step below except creating the VPS and, for a real
rebuild, cutting DNS. From a fresh `git clone --recurse-submodules`
of the server repo:

```bash
scripts/restore.sh --drill --dry-run <new-ip>   # preview a drill
scripts/restore.sh --drill <new-ip>             # a drill while production serves
scripts/restore.sh --real <new-ip>              # production is gone; this box replaces it
```

`restore.sh` refuses to start until you pass `--drill` or `--real`, because
the two may change different things:

- **`--drill`** leaves `main` alone, so the production server can still
  decrypt its own secrets. `restore.sh` creates a branch named
  `drill/<date>` from `main`, and puts the re-key and the drill settings in
  one signed commit on that branch, which it pushes. The drill settings go
  into the tracked inventory: the new address, `deploy_branch` set to the
  drill branch, `vps_drill_box: true`, `backup_timers_enabled: false`,
  `docker_firewall_block_egress: true`, an empty `notify_deadman_url`
  with `notify_deadman_accept_none: true`, `notify_heartbeat_cloudwatch:
  false`, `deploy_push_trigger: false`, and
  an empty `log_export_s3_uri` with `log_export_accept_none: true`. The drill box deploys that branch
  through the release tree as production deploys `main`, and its nightly host
  play reads the same settings from its own release. A drill needs the
  tracked inventory (`ansible/inventory.yml`, docs/05 "Where the inventory
  lives") and a scaffold that knows `vps_drill_box`; `restore.sh` refuses
  without either. If `secrets/host/vars.env.sops` sets one of the drill
  settings, move it to the tracked inventory first, because a host secret
  outranks the inventory on the box.
- **`--real`** is for a production server that is gone. `restore.sh` writes
  the new address into the tracked inventory, sets `vps_drill_box=false`
  explicitly in `ansible/hosts`, and commits the re-key with the new address
  for `main`. It then stops until that commit is on `main`, which you push,
  or merge through a pull request if `main` is protected.

On a server whose sign-in gateway has a restore guard, a real rebuild also
needs the newest copy of the gateway's record of removals from the log
bucket. Pass it with `--gateway-ledger <archive>`, or pass
`--no-gateway-ledger` to go on without it. Without either, the run stops
before it bootstraps the server and gives the command that fetches the copy,
which needs the Python module `boto3` and the package `zstd` on your computer,
and AWS credentials that can read the log bucket.
[gateway-restores.md](gateway-restores.md) describes the whole procedure.

`restore.sh` needs `sops`, the owner or recovery age key in
`SOPS_AGE_KEY_FILE` (default `~/.config/sops/age/keys.txt`), and commit
signing (`bash scripts/setup.sh signing`) with a key in
`deploy_allowed_signers`, because the box deploys only commits signed by
one of those keys. It builds `ansible/hosts` from the
tracked inventory as it stands, so the box is rebuilt in the access model the
inventory names, restricted mode included, and straight onto the release tree
([15-release-tree.md](15-release-tree.md)); it refuses an inventory without
`deploy_release_tree: true` and an SSH `deploy_repo_url`. It asks for the new
box's root password; if the provider gave a root key instead, pass
`--root-key <file>`. Every connection uses the inventory's
`ansible_ssh_private_key_file`, so that key must be on the laptop. The run
stops for a person until the re-key is on the deployed branch (for a drill,
`restore.sh` pushes it itself). It registers the new box's read-only deploy
key on GitHub with your `gh` sign-in and confirms through GitHub's API that
the key is read-only; without `gh` signed in as a repository administrator,
it stops there too, with the command that registers the key. A dry run works on a fresh clone,
because it previews from `ansible/inventory.yml` without decrypting
anything, and it does not sign in to the box before bootstrap, so it spends
none of fail2ban's five failed sign-ins (docs/03, Step 4). `restore.sh`
records in `.restore-decrypted` that it has bootstrapped the box, and only
then asks the box whether the `deploy` account answers. Resume with the
same clone and mode. Remove `--force-data` after a successful restore, even
when DNS or verification still needs work. The box records the branch and
restore phase in `/var/lib/vps-deploy/restore-data-done`. Leave that file in
place. If a forced replacement stopped partway through, inspect the data
before repeating `--force-data`. Once activation starts the script refuses
to replace data. Delete `ansible/hosts` after verification because it holds
the host secrets in plain text.

In either mode `--stop-before-deploy` stops after the site play and the
backup units. The script checks that the box is isolated before preparing
the release and reports whether a release is already in place. Omit the
option to continue.

`--scaffold <commit>` drills a scaffold commit that `main` does not
pin yet, such as an unmerged pull request's: `restore.sh` checks the commit
out in the submodule, runs that commit's own `restore.sh`, and carries the
submodule pointer in the drill commit, so the box exports the scaffold under
test. The commit must be on a branch of the scaffold's origin, because the
box fetches it from there, and the option is refused for `--real`.

The re-key commit is marked `[skip ci]`: it changes only recipients, and
`restore.sh` deploys it itself. The deploy key follows
`deploy_release_key_source` when the inventory sets it (one production
server's is `gh-deploy`), and must be a file in the deploy account's home.

After a drill, destroy the drill box at the provider, delete the drill branch
(`git push origin --delete drill/<date>`), and remove the drill box's deploy
key from the repository's deploy keys. `restore.sh` prints these steps at the
end.

An organisation that wants its drill box made and deleted for it can use the
maintainers' disposable drill boxes if it wishes (docs/maintainers/drill-boxes.md).

The annotated manual steps below are the reference, and exactly what
`restore.sh` executes in order (the "order matters" note is why the
orchestrator enforces it).

1. Create a fresh VPS at the provider (same Ubuntu LTS). Note the IP. If you
   have reinstalled a server, or the provider has given you an address that an
   earlier server had, remove that server's SSH host key from this computer:
   `ssh-keygen -R <ip>`. `restore.sh` does not remove it for you: it records the
   host key of an address that this computer does not know, shows the
   fingerprint, and stops when the server presents another key than the
   recorded one.
2. Recover the inventory and the restic configuration into a fresh clone of
   the server repo. For a drill, first create the drill branch from `main`
   and write the drill settings above into `ansible/inventory.yml`. With the
   owner or recovery key in `SOPS_AGE_KEY_FILE`, build `ansible/hosts` from
   the tracked inventory and the host secrets:

   ```bash
   git clone --recurse-submodules <server-repo> && cd <server-repo>
   sops -d --input-type dotenv --output-type dotenv secrets/host/vars.env.sops > /tmp/host-vars
   python3 scaffold/scripts/server/inventory-to-ini.py ansible/inventory.yml /tmp/host-vars ansible/hosts
   rm /tmp/host-vars
   ```

   On an older repo without a tracked inventory, `ansible/hosts` is the
   `ANSIBLE_HOSTS_B64` value in `secrets/recovery.sops`.
3. Point `ansible/hosts` and the tracked inventory at the new IP. Bootstrap
   as root: from a provider root password, that is `bootstrap.yml
   --ask-pass`, which creates the deploy and admin accounts with their keys
   and the server's age key. If the provider gave a root key instead,
   `restore.sh --root-key <file>` bootstraps with that key. Run Ansible from
   the server repo root, where its `ansible.cfg` applies the transport
   settings for a slow or lossy link.
4. **Re-key the secrets and get the commit onto the deployed branch.** Read
   `/etc/vps-scaffold/age/key.pub` from the box (as admin in restricted
   mode), put it in place of the old server key on every rule in `.sops.yaml`
   except the recovery rule, run `sops updatekeys -y --input-type <dotenv or
   binary>` on every file under `secrets/` except `recovery.sops` (the loop
   in docs/03 Step 8 names the type), and commit it signed together with the
   inventory change. For a real rebuild the commit goes to `main`; for a
   drill it goes to the drill branch only. The box deploys nothing but the
   signed tip of its branch, so this comes before the first deploy.
5. **Make the read-only deploy key** on the new box at
   `/home/deploy/.ssh/github-deploy` (in restricted mode, as admin with
   `sudo -u deploy ssh-keygen …`), and register its public half on the
   repository as a read-only deploy key, because the old box's key died with
   it. The first site play copies the key to `/etc/vps-scaffold/deploy-key`,
   so the key must exist before that play.
6. Run `site-first-run.yml` (full hardening, docs/03). With the release tree
   on, it installs `vps-release` and copies the deploy key.
7. **Check the backup units.** The site play installs restic, the scripts
   and the units for a SOPS backup set. For an older setup `restore.sh`
   also runs `ansible/backup.yml`. Keep both modes isolated as described
   below. Confirm that the timers are off before starting any app.
8. **Prepare the signed release.** The rebuild verifies and exports the
   release with `vps-deploy --prepare-restore`. The command renders the
   settings in `/etc/restic` and creates volumes and stopped containers.
   Check that Restic sees the snapshots.
9. **Restore the data.** The rebuild starts the PostgreSQL containers needed
   for the dumps, with their volume initialisers. The recovery script records
   the restore and applies the gateway restore guard where configured. The
   rebuild then runs `vps-deploy` to start the stack with temporary local
   certificates. If startup fails after the data was restored, the box keeps
   the phase at `loaded`. Resume without `--force-data` to retry startup using
   the restored data. If `main` has a newer commit by then, the rebuild stops
   and names both commits. Run it again with `--force-data`.

   The rebuild selects the latest snapshot for each PostgreSQL dump and for
   the files separately. The snapshots can come from different backup runs.
   Check that the restored records agree with the files before moving DNS.

   For a standalone restore with `/opt/backup/restore.sh`, keep the
   PostgreSQL containers running. The script reads the snapshot into a
   private folder while the apps still run. It then stops every running
   container that uses the files, names each one, moves the files into place
   and starts the containers again. A file that the snapshot does not hold
   stays as it is. The disk needs free space for the whole snapshot, and the
   script says how much is missing before it stops anything. `--dry-run`
   reports what a restore would refuse. If a restore fails or is killed, see
   [below](#a-restore-that-did-not-finish). For a declared app, [match the
   dump and file
   snapshots](04-server-repo.md#an-app-declared-in-backbaryaml) by host and
   UTC timestamp tag. A restore into a different database with
   `/opt/backup/restore.sh --target` leaves live files alone. Alert history
   outside the backup starts empty.
10. **Check access before moving DNS.** Leave DNS alone for a drill. For a
    real rebuild wait for the access check, then point the apex and all the
    deployed site names at the replacement. Both public resolvers must see
    only its IPv4 address and either its IPv6 address or no IPv6 record.
    If port 53 is unreachable, the script checks the same resolver over
    HTTPS. A stale or invalid answer still stops cutover. If either resolver
    cannot confirm the move, the script stops with exit code 2. Resume
    without `--force-data`. After that, `rebuild-open.yml`
    lets the containers call outside services again, and the signed deploy
    replaces Caddy, which obtains public certificates. `restore.sh` says that
    the sites are open. The site play follows, and starts the backups, the
    automatic updates and the alerts again. If that play fails, the sites
    stay open and the script says so. Re-run the same command, which goes on
    with the site play.
11. **Verify.** Both modes run the smoke test with `--require-backup
    --strict`. Check `audit-all.yml` and, for a real rebuild, confirm the
    heartbeat and ntfy alerts point at the new host. A failed final check
    can be repeated without restoring the data again.

> **Order matters.** The re-key (step 4) must be on the deployed branch and
> the deploy key (step 5) must exist before the first site play and deploy,
> because a release-tree box deploys only a signed commit it fetches itself.

### Drills and rebuilds before cutover

A box rebuilt from production's repository holds production's restic
configuration and production's env files. Until DNS is cut over to it, the
box must not back up to production's restic repository or prune it, and its
apps must not send production's mail, webhooks or alerts. A drill box is in
the same position for its whole life.

Use `restore.sh` for the whole rebuild. It passes the isolation settings
to bootstrap and the site and backup plays. For a drill, it also saves
them on the drill branch with `vps_drill_box=true`. A drill keeps
`/etc/vps-scaffold/drill-box` until you destroy the box. A real rebuild
uses `main` with `vps_drill_box=false` and keeps the temporary overrides
out of the production inventory.

- `backup_timers_enabled=false` stops scheduled writes and pruning. The
  host can still read restic snapshots. Avoid manual backups here.
- `docker_firewall_block_egress=true` keeps containers from calling
  outside services. The script checks the live Docker firewall rules.
- `deploy_auto_update=false`, `deploy_push_trigger=false` and
  `host_auto_apply=false` keep other deploys and plays from starting.
  `deploy_engine_verify_external=false` defers public checks.
- Empty `notify_deadman_url` and `log_export_s3_uri` with the corresponding
  `notify_deadman_accept_none` and `log_export_accept_none` set to true,
  and `notify_heartbeat_cloudwatch=false`, keep the host from reporting
  to production. The container firewall alone cannot do that.

While `/etc/vps-scaffold/restore-isolated` exists, Caddy uses local
certificates and stores their data under `/tmp` in the container. For a
drill check the site with `curl -k --resolve <host>:443:<new-ip>
https://<host>/`. A real rebuild replaces this container at cutover,
before the full site play.
Check public TLS without `-k` after that deploy.

### Restoring one app's data

On a server with `deploy_engine: deployd`, `sudo vps-app-restore` lists the apps
whose data it can restore, `sudo vps-app-restore APP` lists the copies of one
app's data, and `sudo vps-app-restore APP COPY` restores one of them. The server
keeps the present data in a snapshot first, and the output gives the command
that goes back to it ([deploy-engine.md](deploy-engine.md#restoring-an-apps-data)).

For an app that `vps-app-restore` cannot restore, and on a server without the
engine, use the backup's own script:

1. Run `sudo /opt/backup/restore.sh --service NAME --list` to see the backups.
2. Run `sudo /opt/backup/restore.sh --service NAME`. It restores the latest
   backup, stops the apps that use the files and starts them again. For an app
   with its own PostgreSQL, stop the app first and leave its database running.
   To choose an older backup, add `--snapshot ID`, and for a declared app also
   `--component`. The top of the script describes these options.

The script replaces the live files and keeps no copy of them.

### A restore that did not finish

`/opt/backup/restore.sh` keeps a record while it restores a service, in
`/var/lib/vps-backup/restore-unfinished/`. A restore that fails or is killed
leaves the record there, and its apps stopped. While the record is there:

- the service is not backed up, and each backup run fails and says why;
- the server deploys nothing, urgent updates included, and sends an alert at
  once and then once a day.

There are two ways on:

- `sudo /opt/backup/restore.sh --service NAME` repeats the same restore and
  starts the apps. It can be repeated as often as needed. When the first run
  had already put all of its data in place, the repeat moves nothing, and only
  starts the containers and checks the gateway. The part, the snapshots, the
  host and the folder of the gateway's ledger come from the record, and the
  script refuses other options. If a snapshot is no longer in
  the repository, the script says so and says how to restore another one.
- `sudo /opt/backup/restore.sh --service NAME --give-up` leaves the folders
  and databases as they are. It puts back the `-wal`, `-shm` and `-journal`
  files of each database that was not replaced, and a PostgreSQL database
  that has no live one in its place gets its name back. It says what state
  the data is in, and prints the command that starts the apps. It does not
  start them. A different restore can be started afterwards.

A restore of a PostgreSQL database alone keeps such a record only while it
renames the databases. When the ledger copy of a sign-in gateway had still to
be put in place, `--give-up` says so and prints the command that restores the
gateway again, because access that was removed since the backup can otherwise
come back. A path whose links cannot be resolved is neither backed up nor
restored.

A restored PostgreSQL database takes the place of the live one, which is kept
as `NAME_pre_restore_` and the time. When a restore is repeated, every copy is
kept, and the script says that the oldest is the database as it was before the
restore. A restore that is killed can also leave
a half-filled database named `restore_` and the time, which can be dropped.

A container with `restart: always` that the restore had stopped starts again
when Docker or the server restarts, on data that is only partly restored. A
repeat names each such container and says that what it has saved since then is
replaced. The repeat goes on only when a person types the service's name, or
`RESTORE_NO_CONFIRM=true` is set.

A restore writes only to the folders that the service backs up now
(`BACKUP_PATHS`), whichever snapshot is chosen. When the snapshot also holds
other folders, for example those of another app, the script names them and
does not restore them. When the snapshot does not hold a folder that the
service backs up now, the script names it and says that it keeps its present
data. The restore goes on once a person has typed the service's name, or with
`--keep-missing-folders`. A repeated restore does not ask. Neither does a
rebuild, which names these folders again at its end.
`--dry-run` names the folders of both kinds.

When a service with one database has no snapshot of its files at all, the
script treats all its folders as missing ones and restores the database. A
service with several dumps is refused then: add `--no-files` to restore the
databases alone.

If one of an app's volumes was renamed after the backup, a rebuild restores the
others, starts the app with the renamed volume empty, and names it at its end
as a folder that the snapshot does not hold. Before anyone uses the app, stop it
and move the data by hand, as in "A snapshot of other folders" below. The old
data can replace whatever is saved in the app before that.

If an update of the app's data did not finish, the next deploy can put the
data back as it was before the update (docs/deploy-engine.md, section 7,
"Updates that change data"). `restore.sh` then refuses to restore the app's
folders until `sudo vps-deploy` has finished the update or put the old data
back. If the deploy can do neither, for example because its snapshot is gone,
add `--replace-unfinished-update` to the restore. The present data is then
copied first, into a folder of `backbar-snapshots` in Docker's root directory
whose name ends in `.before-restore`. The folder is kept for up to 7 days.
Once the restored files are in place, the engine's own snapshot is moved into
the same folder, and `sudo vps-deploy` starts the app on the restored data. A
repeat does not need the option again. If such a restore is given up before
that, the next deploy tries to put the data back as it was before the update.

If the update also changed a volume that the restore does not replace, the
script names the volume and asks, as it does for a missing folder. A new
server has no such update.

A restore has these limits:

- The script does not follow links in the folders that it restores or that a
  container can write to. A link above them is followed when only root can
  change it.
- Files that are hard links to each other become separate files when the
  private folder is on another file system than the files.
- The space for a file with holes is counted as if it had none, because
  restic does not report them. The restored file has its holes again.
- Folders more than 1000 deep are refused before anything stops.

### A backup of the app's own copy

Some apps write a copy of their SQLite database into a folder of its own, such
as `/data/snapshot/app.db` beside `/data/app.db`, and a service can back up
that folder alone. The app never opens the copy. `restore.sh` therefore puts
the copy in the place of the database too, before it starts the app. It says
which file that is and when the app made the copy, which can be earlier than
the backup. The database that was there is kept beside it as
`app.db.before-restore-` and the time, with its `-wal` or `-journal` file.
Delete these files once you do not need them.

The script finds the database in the settings and arguments of the containers
that can write to the folder: a path with the same file name outside a folder
for copies. If no setting names a database, a database of the same name in the
folder above counts. When neither gives exactly one file, the restore is
refused before anything is stopped. Then set `SQLITE_LIVE` in the service's
[settings](13-secrets.md) to the path of the database on the server, and
restore again:

```bash
printf '%s' /var/lib/docker/volumes/deploy_myapp_data/_data/app.db |
  bash scripts/set-app-secret.sh --backup myapp SQLITE_LIVE
```

Commit and push the change, and wait until the server has deployed it.

A rebuild is not refused for this reason. It puts the files of the app in their
own places, changes no database, names the file and carries on. At the end it
says so again and exits with code 94. If the app opens another file, set
`SQLITE_LIVE` to that file and restore the app again. If the file is only an
old one, set `SQLITE_LIVE` to the file itself.

The file has to be in a volume or folder that the app's containers can write
to, and no part of its path may be a link. If the app does open the file in
that folder, set `SQLITE_LIVE` to that file.

#### Several copies of one database

An app can also keep a copy for each day, such as `backups/app-2026-12-26.db`.
With `SQLITE_LIVE` set, `restore.sh` puts these copies in their own places and
leaves the database itself as it is, because nothing says which copy to use.
It names the newest copy at the end, and exits with code 94 instead of 0. A
rebuild carries on, and ends with the same list and the same code. The app has
started without its records then, so put a copy in place before people use the
app. As root on the server, with the paths and the container of your app:

```bash
live=/var/lib/docker/volumes/deploy_myapp_data/_data/app.db
copy=/var/lib/docker/volumes/deploy_myapp_data/_data/backups/app-2026-12-26.db
docker stop deploy-myapp-1
for side in "" -wal -shm -journal; do
  [ ! -e "$live$side" ] || mv "$live$side" "$live.before$side"
done
for side in "" -wal -journal; do
  [ ! -e "$copy$side" ] || cp -p "$copy$side" "$live$side"
done
docker start deploy-myapp-1
```

Check the app, and then delete the files whose names begin with
`app.db.before`.

For new backups, set `BACKUP_PATHS` to the whole data folder, such as
`/var/lib/docker/volumes/deploy_myapp_data/_data`. The backup makes its own
consistent copy of each SQLite database there, so the app's copy is not needed.
Older snapshots can still be restored. Add `--keep-missing-folders` then, since
they do not hold the rest of the folder. The server sends one alert for a
service that backs up only such a copy. If the database is left out on purpose,
set `SQLITE_LIVE`, and the alert is not sent, unless the service backs up
several copies.

A copy that was backed up as it stood (`SQLITE_SNAPSHOT=false`) can have a
`-wal` or `-journal` file of its own. The restore writes the rows of that file
into the copy before it uses the copy. If the script cannot read the file, or
the `-journal` file names another file of the server, the database stays as it
is, the other files are restored, and the restore ends with code 94 too. Do not
open such a copy as root yourself. SQLite would delete the file that it names.

### A snapshot of other folders

`restore.sh` refuses a snapshot that holds none of the folders that the
service backs up now, for example after its volume was renamed. The data can
be moved by hand:

1. Restore the snapshot into a folder of its own. `ID` is its ID in
   `sudo /opt/backup/restore.sh --service NAME --list`:

   ```bash
   sudo bash -c 'set -a; . /etc/restic/config.env; . /etc/restic/services/NAME.env; restic restore ID --target /root/NAME-snapshot'
   ```

2. Stop every container that uses the folder (`sudo docker stop`), and copy
   the files into it with `sudo cp -a`.
3. The copies of the SQLite databases are under
   `/root/NAME-snapshot/var/lib/vps-backup/sqlite/NAME/`, each with the path
   that it had. Copy each one to its place, with the owner and mode of the
   other files, and remove the `-wal`, `-shm` and `-journal` files beside it.
4. Start the containers again, check the data, and then remove
   `/root/NAME-snapshot`.

Do not move the data of a sign-in gateway in this way, because access that was
removed since the backup would come back
([gateway-restores.md](gateway-restores.md)).

During a rebuild the other services are still restored. The rebuild then stops
before it starts the apps, and names each service that was not restored. Set
the volume or folder back to its old name in the server repository, push the
signed commit, and run the rebuild again. The script says when it stops
whether `--force-data` is needed. The second run restores every service again
from its snapshot. Rename the folder once the server is live.

### RTO log

Keep the honest numbers here — they are the answer to "how long would an
outage last", and the trend tells you when the runbook has rotted.

| Date | Operator | Scenario | Time to serving | Notes |
|------|----------|----------|-----------------|-------|
| 2026-07-06 | repo owner | Full wipe + rebuild of the live staging box (budget provider) from recovery bundle + backups | **~63 min** | Dominated by site-first-run (43 min, CIS L1+L2 over a trans-Pacific link); bootstrap 11, reinstall+ssh 2.5, restore+backup+deploy 7.5. 0 failed tasks. Backup repo reachable from the rebuilt box (restic timer fired mid-drill). |

## When the kernel stops rather than the disk

Not every outage needs a rebuild. A panicked or lockup-wedged kernel sits
there indefinitely by default, so a fault lasting seconds becomes an outage
lasting as long as it takes someone to reach the provider panel.

`vps-panic-guard` gives the box exactly one chance to fix itself. While the
host is believed healthy the kernel is set to reboot on a panic, an oops or a
soft lockup. As soon as that reboot is actually used, the guard disarms: a
second crash before the host has proved itself leaves the machine down and
intact, because a box that reboots on every boot destroys the evidence of why
on each cycle. Thirty minutes of uptime redeems the strike and re-arms it, and
an orderly shutdown (a patch reboot, your own `reboot`) is never counted as a
crash. Both transitions announce themselves over ntfy.

The guard sees only that the last stop was not orderly. If you forced the
restart, or the power failed, an "Auto-reboot disarmed" alert therefore needs
nothing from you. If nobody forced a restart and the power did not fail, the
kernel may have crashed and restarted the host, so look for the cause. If the
box is still down, **read the console in the provider panel before
rebooting**: while the machine sits at the panic, the console is where the
panic text is. If the box has come back, the crash record below is where the
same text has been kept.

    systemctl status vps-panic-guard           # armed this boot?
    sysctl kernel.panic kernel.panic_on_oops   # 0 means disarmed
    cat /var/lib/vps-notify/panic-guard/strikes

Hung-task panics are on (`notify_panic_guard_on_hung_task`), because a server
whose disk writes block can keep serving cached pages for hours while nothing
panics and nothing is logged.
Tasks stuck in D state past `hung_task_timeout_secs` is precisely that
condition, and it raises a real panic, which the crash record captures and
the guard reboots out of, once. Turn it off only if legitimate I/O on the host
regularly blocks that long.

### The crash record

The panic guard's reboot has a cost: the panic text goes to the console, and
nothing records the console, so ten seconds later the cause is gone.
The notify role therefore keeps the record on the box itself. `ramoops` is the
pstore backend that writes the kernel's last messages into a region of RAM
reserved from the kernel's own use (`memmap=` on the command line). A guest's
own reboot does not normally clear its RAM, so the region is still there when
the next kernel starts; `systemd-pstore` copies the records to
`/var/lib/systemd/pstore` early in that boot, the hourly log export ships that
directory to the log bucket, and `vps-crash-record-check` sends "Crash record
captured" over ntfy with the file names and the lines that name the fault.
`kernel.panic_print=31` makes the kernel append the task list and the memory
state to the panic text, so the record is enough to act on.

The region is chosen on the target from `/proc/iomem` (the top 1 MiB of the
highest System RAM range below 4 GiB, aligned to 1 MiB and clear of the kernel
image), written to `/etc/vps-scaffold/crash-record.env`, and kept on later
runs. The reservation only takes effect when the kernel boots with it, and the
play never reboots: it writes the GRUB fragment, runs `update-grub`, reads
the exact `memmap=1M\$0x...` token back from `grub.cfg` (and, if that or the
module options fail to verify, removes both files, regenerates `grub.cfg`,
confirms `memmap=` is gone and fails the play, so a malformed command line
never reaches a reboot), records the pending reboot under `/var/lib/vps-notify/crash-record/` and alerts once
("Reboot required for crash record"). The weekly digest repeats the reminder
until the next patch-window or operator reboot applies it.

**Confirming it after the next reboot.** Three things to check on the box:

    cat /proc/cmdline | tr ' ' '\n' | grep -E 'memmap|pstore|log_buf'
    cat /sys/module/ramoops/parameters/mem_address      # decimal; matches crash-record.env
    cat /sys/module/pstore/parameters/backend           # ramoops, or another store such as efi_pstore
    journalctl -b -k -g 'ramoops|pstore'                # "Registered ramoops as persistent store backend" plus the header verdict
    sudo ls -la /sys/fs/pstore /var/lib/systemd/pstore  # empty until a panic

The kernel registers one store only. On a server with UEFI firmware,
`efi_pstore` can be registered before `ramoops` loads, and the kernel log then
says `ramoops: registering with pstore failed`. The record goes to the
firmware's variables instead, `systemd-pstore` archives it in the same way,
and "Crash record active" names that store. If the kernel registered no store,
the check sends "Crash record not active after boot" at every boot.

With `ramoops`, the first boot with the reservation can only report that the region is live
(`vps-crash-record-check` sends "Crash record active" and clears the pending
marker). Whether the region survives a reboot on this hypervisor is proven at
the second boot: the module says `found existing empty buffer` when it finds
the header it wrote last time, and `no valid data in buffer` when the region
came up blank. The check sends one message either way ("Crash record survives
a reboot", or "No crash record was kept over the last restart"). After a
power-off the second is normal. After an ordinary reboot it is the signal to
stop relying on the record and reconsider a network console.

**Testing a real panic.** Not on the production box. `kernel.sysrq` is 0
here, and even a controlled panic takes the services down for the reboot and
spends the panic guard's one strike. Test on a throwaway VM instead: a noble
guest under QEMU/KVM or libvirt on a laptop, with the notify role applied (or
the GRUB fragment and `/etc/modprobe.d/vps-scaffold-ramoops.conf` copied in by
hand), rebooted twice so the second boot reports `found existing empty buffer`,
then

    sudo sysctl -w kernel.sysrq=1
    echo c | sudo tee /proc/sysrq-trigger

After the guest comes back, `/var/lib/systemd/pstore/<timestamp>/dmesg.txt`
holds the panic, its backtrace and the task list, and the ntfy message (if the
VM has a token) reads as it would from production. That proves the mechanism;
it does not prove the provider's hypervisor preserves the region, which only
the second-boot verdict above can.

**Reading a captured record.** The alert names the files. On the box:

    sudo ls -R /var/lib/systemd/pstore
    sudo less /var/lib/systemd/pstore/*/dmesg.txt     # or the dmesg-ramoops-N parts

The same files are in the log bucket within the hour under
`<host>/<year>/logs-<host>-<stamp>.tar.zst` (`files/var/lib/systemd/pstore/`),
so the record is readable even if the box is rebuilt. Copy the record off the
box before analysing it at length. Parsing on the box has wedged a production server
with 2 GB of memory, and another production server has only 955 MB.
The record is the newest part of the kernel log, so the panic banner and the
`Call Trace` sit before the task list that `panic_print` appends, and a
hung-task panic shows the blocked task twice: once in the watchdog's own report
and again, in D state, in the task list.

**What it cannot do.** A power cycle, a provider-side reset or a host failure
never preserves guest RAM, so those stops still leave only the console. A
hypervisor may also clear guest memory on every reboot; the second-boot
verdict tells you whether this one does. The kernel log buffer is raised to
1 MiB (`log_buf_len=1M`) so the task list does not push the panic message out
of the buffer before it is dumped, and the whole 1 MiB region is dump space
(`pstore.kmsg_bytes` matches it); a panic that needs more than one 256 KiB
record takes several slots, newest first.

## Failure modes this covers

- **Provider/region loss** — rebuild at another provider; nothing in the
  repo is provider-specific beyond the inventory IP.
- **Laptop loss** — the recovery key is in the password manager and the
  repository is on GitHub, so a new laptop needs only those two.
- **Compromise** — same rebuild, but rotate every credential in the recovery set
  first and restore data from a snapshot predating the incident. Caveat: the
  backup bucket is **versioned, not Object-Locked** (restic prune needs delete
  rights, so the on-box key can delete/overwrite snapshots). If the box's
  credential is suspected compromised, do not trust on-box restic history —
  recover an overwritten/deleted snapshot from the 90-day noncurrent-version
  window using **account-level** (not on-box) credentials, and corroborate the
  timeline against the Object-Locked log bucket. See docs/11 §3.
