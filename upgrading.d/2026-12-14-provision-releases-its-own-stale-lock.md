## 2026-12-14 — provision.sh releases the site-play lock its own killed run left

Auto-apply: yes

A site play started by `provision.sh` adds the run's id to the site-play
lock's owner text. When a run is killed during a site play, the next run
releases the lock that run left behind, once no process on the laptop and no
Ansible task on the server still belongs to it. A lock held by anyone else is
left alone. The alert stage now counts as done only when the server's
`notify.env` carries the inventory's ntfy token.

A site play run any other way writes the same owner text as before.
