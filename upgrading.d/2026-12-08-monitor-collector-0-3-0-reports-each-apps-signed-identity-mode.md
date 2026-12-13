## 2026-12-08 — monitor-collector 0.3.0 reports each app's signed-identity mode

Auto-apply: yes

The `monitor-collector` role now installs backbar-dev/monitor-collector
v0.3.0, pinned by checksum. On a server where the collector is on, Monitor
can then show each app's signed-identity mode (off, warn or enforce), read
from the app's own healthcheck once the app is built on Circuit v0.22.0 or
later; until then the app reads "Not reported". The role is still off unless
`monitor_collector_enabled` is true.

**Operator actions.** None.
