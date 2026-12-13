## 2026-12-08 — Monitor's evidence collector is a role, off by default

Auto-apply: yes

The new `monitor-collector` role installs Monitor's host collector
(backbar-dev/monitor-collector v0.2.0, pinned by checksum), its configuration
and a timer that runs it every 30 seconds. It is off unless the inventory
sets `monitor_collector_enabled: true`, and then it also needs
`monitor_collector_apps`, the server's apps with their Compose services and
public host names. The collector writes `/var/lib/backbar-monitor/public`,
which the server repo's `apps/monitor` binds read-only into Monitor at
`/evidence`. The play only stops a timer that the role installed earlier and
that the inventory has since turned off.

**Operator actions.** None for a server that does not run Monitor. To turn
it on: deploy `apps/monitor` first (an older Monitor refuses the collector's
new files), then set `monitor_collector_enabled: true` and
`monitor_collector_apps` in the inventory, with
`monitor_collector_publish_release_ids` and
`monitor_collector_publish_backup_age` if the server publishes them.
