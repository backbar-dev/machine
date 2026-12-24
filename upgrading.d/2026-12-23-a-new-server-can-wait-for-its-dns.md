## 2026-12-23 — A new server can wait for its DNS records

Auto-apply: yes

The host play installs `vps-dns-arrival`, and `vps-container-watch.service`
runs it every five minutes. The play also installs `dns-route53.py`, whose
lookups it uses, in `/usr/local/lib/vps-scaffold`. It does nothing unless
`/etc/vps-scaffold/dns-waiting` exists, and it refuses to make that file on a
server that has already deployed. An existing server has nothing to do.
`provision.sh` makes that file on every new server, before its first site play.

The final check, `post-provision-smoke-test.sh`, now also looks for the
sign-in data in the backup settings. With `--require-backup` it fails while no
backup service names that data, and it gives the command that sets this up. It
also needs a recent backup of every service in storage, and starts
`backup.service` once when there is none.
