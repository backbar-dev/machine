## 2026-12-14 — Teams are removed, and the scaffold-team marker is refused

Auto-apply: yes

The owner removed teams from Backbar on 14 December 2026. `render-app-roles.sh`
no longer writes `@team` lines to the app-roles manifest, and it refuses a
snippet that carries `# scaffold-team`, so a server repository that still
declares the marker fails its render and its CI. `check-app-declarations.py`
no longer reads the marker or the `GATEWAY_SENDS_TEAM` setting. Interlock reads
an app without a `@team` line as an ordinary app, so the change needs no new
gateway release.

**Operator actions.** None on an ordinary server, because no server declares
the marker. A server that does removes the marker from the app's snippet and
`GATEWAY_SENDS_TEAM` from the app's settings, and runs a separate copy of the
app for each group that needs its own records.
