## 2026-12-24 — new-server finds its problems before a server is bought, and works from Linux

Auto-apply: yes

Nothing changes on a server that is already running. These points concern the
computer that sets one up:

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
- A hostname that does not exist counts as free. new-server says that it cannot
  tell only when a public resolver gives no valid answer.
- A new server's entry in `ansible/inventory.yml` gets `deploy_engine: deployd`.
  An entry that is already there stays as it is.
