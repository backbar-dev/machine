## 2026-12-07 — Each app can run as a uid of its own

Auto-apply: yes

The kit's apps and the sign-in gateway all run as uid 65532, so a process
that escaped one container would hold the others' files on the host
(containment finding F4). The renderer can now give an app a uid of its own,
from 60578 to 61183, recorded in `.generated/caddy/app-uids.tsv`. An app opts
in with `# scaffold-app-uid -- <why>`, and `app_uids: true` in
`.scaffold-server.yml` moves every app that does not carry
`# scaffold-app-uid-shared -- <why>`. Each service that ran as 65532 runs as
the app's uid, and a one-shot `<app>-uid-init` container gives the uid the
files in the app's named volumes (docs/04, "A uid for each app").

Before each deploy, vps-deploy checks who runs as an app's uid against
the rendered `app-services.tsv`, reading each pulled image's user where a
service leaves it to the image, and checks that every volume-owner init is
exactly as rendered; it refuses the deploy with one alert otherwise. The
compose audit takes `--app-services`. Nothing changes on a server until an
app opts in. Each render lists the
apps that set the same uid in their compose files. The Docker daemon is not
changed.

**Operator actions.** None for the bump: re-render and commit `.generated`
as usual. To move an app, follow "Moving an existing app" in docs/04, one app
at a time. A host directory bind-mounted into a moved app needs its owner
changed by hand.

