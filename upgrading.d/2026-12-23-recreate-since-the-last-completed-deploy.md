## 2026-12-23 — A deploy recreates everything since the last completed one

Auto-apply: yes

A deploy after a stopped one recreates everything that changed since the last
completed deploy. Both deploy engines now compare the new release with the last
one whose bring-up completed, and with the files that each running container
has mounted (docs/15, "What a deploy recreates").

`auto-deploy` compares the running containers with the live release once a day
and after each deploy. If their files differ, it brings the live release up
again. An app may therefore restart once after this update.

The Caddy check now also covers official Caddy images that need
`NET_BIND_SERVICE` to start, such as 2.10.2.

`vps-deployd` is version 0.1.15.

The image provenance check in server CI now always covers images owned by
`backbar-dev`, as well as the owners that the server lists. A server that pins
one needs no new setting.
