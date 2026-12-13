## 2026-12-07 — An app's files stay in its own folder

Auto-apply: yes

The deploy's check of the resolved stack (`render-egress.py --verify`, run by
vps-deploy before each switch and by the server's CI) now refuses an app
whose files reach outside `apps/<app>/`. An `env_file`, a bind-mount source,
a `configs` or `secrets` file, or an `extends` file of the app's services
must lie under its own folder; a bind mount may also read the rendered
`.generated/caddy`, read-only. None of these paths, and no `include:` path,
may carry a `${VARIABLE}`, and the filled-in stack is checked too. No service
may take another app's volumes with `volumes_from`, or any container's. What
an app adds to Caddy must be read-only
mounts of its own named volumes or of paths under its own folder, and
environment. Before this, one app's file could name another app's `.env`,
and an app could mount any host path into Caddy, which faces the internet.

The four production server repos pass as they are, and the scaffold's CI
checks their shapes on every change (docker/tests/test-server-shapes.sh).

**Operator actions.** None. A server whose app reads a file from outside its
folder is refused at deploy with one alert naming the path; move the file
into the app's folder.
