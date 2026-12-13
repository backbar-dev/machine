## 2026-12-08 — The compose audit allows Monitor's evidence only read-only into Monitor

Auto-apply: yes

The compose audit (control 5.31, sensitive host mounts) now refuses any bind
of the monitor-collector role's folders (`/var/lib/backbar-monitor`,
`/etc/backbar-monitor`) except one: `/var/lib/backbar-monitor/public`,
read-only, into the service named `monitor`. A container that bound the
collector's state, its configuration, the whole folder, or the public folder
writable or into another service would fail the audit. A bind of a parent folder (`/var/lib`, `/var`), a
path written with a leading `//`, and a named volume whose driver options
give a device are checked the same way. An external volume created with
`docker volume create --opt device=...` cannot be seen by the audit. This
changes the audit only; nothing on a server changes.

**Operator actions.** None for a server whose `apps/monitor` binds
`/var/lib/backbar-monitor/public:/evidence:ro`, as Monitor's bundle does.
