## 2026-12-23 — A scaffold update renders the app copies and Caddy files

Auto-apply: yes

A scaffold update now renders a server's app copies and Caddy files as well.
`check-server-files.sh --fix` ends by running the new release's
`render-backbar-compose.py` and then `render-caddy-routes.sh`, and the changed
files are part of the same pull request. Without `--fix`, the same script
reports a rendered file that is out of date.

This takes effect in the update to the first release that contains this note,
and a server has nothing to set. A server on a release older than
v2026.12.23 needs one update by hand (docs/12, "What the
scaffold bump runs").

If a renderer refuses, the pull request still opens with the scaffold move and
the shared files, and no rendered file changes. A comment on it gives the
reason, and it does not merge until a person has corrected the fault.

If the render changes the access summary (`route-access.tsv` or an
`app-roles.tsv`), the pull request carries the whole change but does not merge
itself. A comment names the files to review, and a person merges it. The merge
gate now holds any Renovate pull request that changes one of these files, and
every bot's pull requests follow its rules for Renovate.

Both renderers now refuse a symbolic link at any path that they read or write:
`docker-compose.yml`, `Caddyfile`, `.scaffold-server.yml`,
`ansible/inventory.yml`, `apps`, each app's folder and the files in it that a
renderer uses, and everything under `.generated`. If a server has such a link,
replace it with the file itself.

If a server sets `deploy_two_signature: true`, an update that changes a
rendered file still waits on the server for a commit with the owner's
signature, because the rule does not count rendered files as part of a
platform update.
