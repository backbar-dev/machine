## 2026-12-24 — The deploy checks accept only the Compose settings that they know

Auto-apply: yes

The deploy checks accept only the Compose settings that they know. A deploy with
another setting is refused, also on a server whose stack gate only warns, and
the version that is running stays. The alert names the service and the setting.
On such a server, `privileged`, `devices` and other settings that reach the host
are now refused too, unless `deploy_stack_exceptions` names the service.

To see before an update whether an app is affected, run
`python3 scripts/server-push check` with this version of Machine. If a setting
is refused, remove it from the app's `docker-compose.yml` and push again. If the
app cannot run without the setting, open an issue in Machine's repository that
names the setting and the app. `docs/04-server-repo.md`, "The Compose settings a
deploy accepts", lists the settings and what to use instead of some others.
