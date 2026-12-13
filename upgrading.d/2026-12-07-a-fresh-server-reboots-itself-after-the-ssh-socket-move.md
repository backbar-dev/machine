## 2026-12-07 — A fresh server reboots itself after the SSH socket move

Auto-apply: yes

On a fresh Ubuntu 24.04 server, the SSH role moves sshd from socket
activation to `ssh.service`. When `ssh.service` was still not active after
the move, the play stopped and asked a person to reboot the server and run
the play again; a fresh Hetzner build on 2026-12-07 stopped there. The play
now does that itself when it reaches the box over SSH: it reboots the server
(`ssh.service` is enabled and the socket disabled, so sshd comes back from
`ssh.service`), checks that `ssh.service` is active, and carries on. A play
that runs on the box itself still stops with the instruction, because it
cannot reboot under itself. A running server, whose socket is already
masked, skips the move entirely, so nothing changes there. Both messages
now carry the marker `SSH-SOCKET-REBOOT-NEEDED`, which the drill build and
the CIS scan look for when their on-box plays take the refusal; those plays
run on the box itself, so they still reboot and retry from the outside.
