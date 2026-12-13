## 2026-12-06 — The SSH socket switch no longer leaves sshd untracked on a new server

Auto-apply: yes

On fresh Ubuntu 24.04 VMs, the switch from socket activation to a plain
`ssh.service` (2026-12-06, #249) failed in three builds out of four. The
daemon-reload inside `systemctl enable`, coming after the socket had stopped,
made systemd drop the sshd the socket had started, so `ssh.service` read
inactive while that sshd kept port 22, and starting the service failed. The
switch now enables the service first, while the socket still runs it, so no
reload follows the socket's stop. If the service is still not active, the play
fails with that sshd still answering on port 22 and says to reboot; nothing in
the switch ever stops an sshd.

**Operator actions.** Run the site play when convenient. A running server's
socket is already masked, so the switch does not run there; the change
matters when a new server is provisioned.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
