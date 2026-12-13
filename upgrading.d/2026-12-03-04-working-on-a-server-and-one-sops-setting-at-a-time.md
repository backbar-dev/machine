## 2026-12-03 — Working on a server, and one SOPS setting at a time

Auto-apply: yes

`docs/16-working-on-a-server.md` gathers what a person or an agent needs to
change an app's settings or run a one-off command on a server: where the
settings live, how to tell a deploy has finished, the admin alias and
`docker exec`, and keeping secrets out of command lines. The new
`scripts/set-app-secret.sh` sets one value in an app's SOPS file from stdin
without printing it.

**Operator actions.** After bumping the pointer, run
`bash scripts/check-server-files.sh --fix` to add the `scripts/set-app-secret.sh`
shim, and commit it.
