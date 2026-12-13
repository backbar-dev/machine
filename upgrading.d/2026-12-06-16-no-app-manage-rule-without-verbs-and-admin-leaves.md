## 2026-12-06 — No app-manage rule without verbs, and admin leaves the docker group

Auto-apply: yes

Two root paths that no server uses are closed.

- In restricted mode, the deploy account's sudoers no longer grants
  `vps-app-manage` while `deploy_allowed_app_manage_commands` is empty (the
  default, and the value on every current server). The play removes
  `/usr/local/sbin/vps-app-manage` and `/etc/vps-scaffold/app-manage.allow`
  as well. Setting at least one verb restores all three on the next play.
- `deploy_allow_direct_docker_for_admin` now defaults to `false`, and the
  play removes `admin` from the `docker` group. Group membership gave
  `admin` nothing that `sudo` does not, and it ran Docker without a sudo
  record. The docker-bench audit no longer lists `admin` as a trusted Docker
  user.

**What an operator loses.** `admin` can no longer run `docker` without
`sudo`. Use `sudo docker ps`, `sudo docker exec …` and so on, as docs/16
already does; an SSH session opened before the play keeps the group until
it ends. To keep the old behaviour on a server, set
`deploy_allow_direct_docker_for_admin: true` in its inventory before the
play.

**Operator actions.** The scaffold changes the deploy-user role, so
`vps-host-apply` waits for a person. With a second admin session open, run
`bash scripts/site-play.sh scaffold/ansible/site-quick.yml`, then check that
`ssh <admin-alias> 'sudo -n true && sudo docker ps'` still works. The smoke
test now reports `admin`'s group membership and checks that
`vps-app-manage` is installed only with an allowlist.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
