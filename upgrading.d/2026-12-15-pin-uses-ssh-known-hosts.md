## 2026-12-15 — The image check pins new host keys in the file SSH reads

Auto-apply: yes

Image verification now pins a new server's host keys in the `known_hosts`
file that the laptop's SSH reads for that server, which it learns from
`ssh -G` with the same executable and options as the play's own connection.
Until now the keys went to `~/.ssh/known_hosts` unless
`image_verify_known_hosts` was set, so a laptop whose SSH settings named
another file lost the server at the step where it switched keys. If SSH
cannot name the file, or reads none for the server, the play stops before
the switch. Setting `image_verify_known_hosts` still names the file outright.

`restore.sh` likewise clears a stale key for the new address from the file
SSH reads.

The image check runs only on a new server, so servers that are already built
are not affected.
