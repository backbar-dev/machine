## 2026-12-06 — The site plays install the backup scripts and units

Auto-apply: yes

The backup role now runs in `site-quick.yml` and `site-first-run.yml`, so
the nightly `vps-host-apply` keeps `/opt/backup`, the backup units and
`backup-freshness` current with the scaffold. Before this, only the server
repo's own `ansible/backup.yml` installed them, and no host apply delivered
a change to `backup.sh`.

The site plays run the role only where the server repo carries
`secrets/backup/config.env.sops`, and the role then copies no config: the
deploy renders the backup set into `/etc/restic` as before. A server with no
SOPS backup set gets nothing from the site plays, and its `ansible/backup.yml`
still installs from plaintext `backup/` as before. The role also refreshes
the package lists at most hourly, and its restic check runs correctly under
`--check`.

**Operator actions.** None. The first apply after this entry installs the
current `backup.sh`, including the 2026-12-05 staging-directory fix. To
confirm, compare `sudo sha256sum /opt/backup/backup.sh` on the box with
`sha256sum scaffold/ansible/roles/backup/files/backup.sh` in the server repo.
`ansible/backup.yml` still works and is no longer needed after a site play.
