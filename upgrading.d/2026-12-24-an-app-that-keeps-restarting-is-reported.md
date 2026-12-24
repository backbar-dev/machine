## 2026-12-24 — An app that keeps restarting is reported

`vps-container-watch` now also sends "Container keeps restarting" when Docker
has restarted the same container three times or more in about 15 minutes, even
if the app is up at each check. The alert names the container and gives the
command for its logs. A notice follows when the container has gone about 15
minutes without a restart.

A deploy, a restart by a person and a reboot of the server do not count. A
container that stops itself on a short schedule and relies on its restart
policy to start again does count.

**Operator actions.** Re-run `site-quick.yml` to install the new script.

Auto-apply: yes
