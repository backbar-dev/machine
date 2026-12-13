## 2026-12-06 — A fresh Ubuntu 24.04 server keeps SSH through the first site play

Auto-apply: yes

A fresh Ubuntu 24.04 server runs sshd through `ssh.socket`. devsec's SSH
role masks and stops the socket, removes the link that ties `ssh.service`
to it, and then starts `ssh.service` without reloading systemd. systemd
still holds the old dependency on the masked socket, so the start fails and
nothing listens on port 22. The 2026-12-06 rebuild drill lost its server
this way during `site-first-run.yml`.

The `ssh-hardening` role now moves sshd to `ssh.service` before devsec runs,
in one command that reloads systemd, disables the socket and enables the
service. The running sshd keeps its listening socket throughout. A server
whose `ssh.socket` is already masked skips the step, so the running servers
see no change.

**Operator actions.** None. If a box was locked out by an earlier first run,
reboot it from the provider's console: sshd then starts as a plain service,
and the site play can be run again.
