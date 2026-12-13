## 2026-12-05 — The drift check reads the server's Renovate config

`check-server-files.sh` now fails when the server's Renovate config lets
Renovate edit a scaffold-managed workflow (each managed workflow with an
action reference must be listed in `ignorePaths`, or covered by a glob), or
when a rule matching digest updates sets `minimumReleaseAge` without
`"minimumReleaseAgeBehaviour": "timestamp-optional"`. The failure names the
file, the rule or path, and the line to add.

**Operator actions.** None for a server whose Renovate config already lists
the managed workflows. If the check fails after the bump, add the paths it
names to `ignorePaths` in `renovate.json5` and commit.

Auto-apply: yes
