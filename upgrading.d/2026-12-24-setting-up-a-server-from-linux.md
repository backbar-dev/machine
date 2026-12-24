## 2026-12-24 — new-server finds its problems before a server is bought, and works from Linux

Auto-apply: yes

On a server, one thing changes. When the DNS records of a new server arrived
after its first deploy, the server tried to start a second Caddy under the
name of the release's commit and never requested its TLS certificates. The
server now starts its own Caddy, and sends an alert when that check has failed
for an hour. The earlier attempts can leave containers, networks and volumes
that are named after a commit. They hold no ports and do no harm.

The other points concern the computer that sets up or changes a server:

- The check of the new server read its Ubuntu release wrongly and refused every
  server. The check now reads a real Ubuntu 24.04 server in the tests as well.
- On Linux, the SSH settings that an earlier release wrote to
  `~/.ssh/backbar/ALIAS.conf` made every `ssh` command fail with "Bad
  configuration option: usekeychain". The next `scripts/new-server run` corrects
  each file there that new-server wrote. To correct one by hand, delete its
  `IgnoreUnknown UseKeychain` and `UseKeychain yes` lines.
- A run that ended while it was writing settings no longer makes the next run
  refuse the files. If an earlier release advised `git restore` for files under
  `secrets/` or for `ansible/inventory.yml`, do not follow that advice, because
  the files may hold the only copy of the server's keys. Commit and push them.
- `scripts/new-server setup-laptop` also provides or names `curl`, `htpasswd`,
  `qrencode` and Compose, which works without Docker. A dry run now stops when a
  tool is missing, as a real run does.
- `scripts/server-push check` refused every change with "scaffold is not a
  checked-out submodule of this repository", and needed Docker to run on the
  computer. It now needs only Compose 5.0.0 or later, and names the version that
  it finds when that is older.
- The smoke test reports the test of the post-quantum key exchange as
  "[NOT TESTED]", and names it in its summary, when the computer has neither
  OpenSSL 3.5 or later nor Go 1.25 or later. It no longer fails for that reason.
- Two runs of new-server in one clone can no longer write at the same time.
- A hostname that does not exist counts as free. new-server says that it cannot
  tell only when a public resolver gives no valid answer.
- A new server's entry in `ansible/inventory.yml` gets `deploy_engine: deployd`.
  An entry that is already there stays as it is.
- The entry of a new server also gets `notify_phone_titles: true`, so the
  hostname and title of every alert go to the ntfy.sh topic in
  `notify_fallback_url`. An existing server keeps its behaviour. To change it,
  add the setting to the server's entry in `ansible/inventory.yml`.
