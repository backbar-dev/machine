## 2026-12-25 — Restores and retries wait as deploys do

Auto-apply: yes

- A restart of the server now waits for `vps-app-restore` while it restores an
  app, as it does for a deploy, for at most `deploy_restart_delay_sec`. A restore
  does not start while a restart is waiting.
- An interrupted deploy is finished also when the repository does not answer: the
  engine brings the live release up again from what is on the server.
- `vps-deploy-poll` finishes an interrupted deploy with at most two starts of
  `vps-deploy-resume.service` in a day. A start that could not read a repository
  no longer counts, and the unit no longer fails for that reason. The next start
  follows once the repository answers.
- `restore.sh` asks Docker again when `docker ps` fails once, on a busy server.
- Image verification also pins the new host keys where SSH looks for the
  server's alias, when the alias has a known_hosts file or a `HostKeyAlias` of
  its own that already holds a key recorded for the server's address. Keys of other
  servers under the same name stay.
- The alert "Deploy probes failed on N site(s)" counts each site once.
- The check of a release against its manifest also covers special entries, such as
  a pipe, a socket or a device. An empty folder is still no difference.

**Operator actions.** None.
