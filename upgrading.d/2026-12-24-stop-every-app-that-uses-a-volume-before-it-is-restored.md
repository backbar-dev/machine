## 2026-12-24 — Stop every app that uses a volume before it is restored

Auto-apply: yes

`restore.sh` now stops every running container that uses a volume or folder
before it restores it, and names each one. It starts them again once the
restore has finished. If a container cannot be stopped, the restore is refused
and nothing is written. If a restore fails or is killed, the containers stay
stopped, and the next restore says that the last one did not finish.

A restore is also refused when a folder above the restored files is a link, for
example `/var/lib/docker` on another disk. Use a bind mount in `/etc/fstab` in
place of the link. Nothing else needs doing on the server.
