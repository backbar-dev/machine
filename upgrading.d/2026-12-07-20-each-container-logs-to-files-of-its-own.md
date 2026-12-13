## 2026-12-07 — Each container logs to files of its own

Auto-apply: yes

Docker's default log driver changes from journald to `local`: each container
writes at most three files of 5 MB, compressed when rotated, so one app's
flood can rotate out only its own lines (docs/08, "Container logs"). The log
export ships each container's lines in a folder of its own, saved by the new
`vps-container-logs`, which the deploy wrapper also runs before it recreates
containers. The site play restarts dockerd; live-restore keeps the containers
running through it.

A container keeps the driver it was created with, so each container moves to
the new driver the next time it is recreated, by an image update or a deploy
that changes it. Until then its lines reach the export through the journal,
as before. To move every container at once, arrange a quiet moment with the
person responsible for the server, because it restarts every app. Afterwards,
`sudo docker inspect -f '{{.HostConfig.LogConfig.Type}}' <container>` shows
`local`, `sudo docker logs <container>` shows the app's lines, and
`journalctl` no longer shows container output; read container logs with
`docker logs` from then on.

The files take at most about 15 MB for each container before compression,
so the worst case on disk is about 15 MB times the number of containers on
the server, beside the journal's own cap. Check the disk has that room
before the containers move (`df -h /var/lib/docker`).

A server with the log export turned off (`log_export_enabled: false`) keeps
each container's lines only in those files: once a container has moved, its
last 15 MB or so are all the server holds, they go when the container is
recreated, and nothing reaches the journal or leaves the box. Such a server
should either turn the log export on (docs/08, "Container logs"), or accept
that retention and record the choice in the server repo's compliance pack.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
