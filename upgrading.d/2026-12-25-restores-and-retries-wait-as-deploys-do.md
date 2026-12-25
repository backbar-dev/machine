## 2026-12-25 — Restores and retries wait as deploys do

Auto-apply: yes

- A restart of the server now waits for `vps-app-restore` while it restores an
  app, as it does for a deploy, for at most `deploy_restart_delay_sec`.
- `vps-deploy-poll` finishes an interrupted deploy with at most two starts of
  `vps-deploy-resume.service` in a day. A start that could not read a repository
  no longer counts, and the unit no longer fails for that reason. The next start
  follows once the repository answers.
- `restore.sh` asks Docker again when `docker ps` fails once, on a busy server.
- Image verification also pins the new host keys where SSH looks for the
  server's alias, when the alias has a known_hosts file or a `HostKeyAlias` of
  its own that already holds a key for the server.
- The alert "Deploy probes failed on N site(s)" counts each site once.
- The manifest of a release now lists folders, and the check covers every kind
  of entry. A release from before this version has no folders in its manifest,
  so its folders are not compared.

**Operator actions.** None. If `vps-release-verify.service` names an added
folder after the next deploy, look for a bind mount in an app's compose file
whose source is not in the repository: Docker creates a folder for it. Add the
source to the repository, or write the mount with `create_host_path: false`.
