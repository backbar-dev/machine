## 2026-12-15 — new-server provisions a new server from one answers file

Auto-apply: yes

`scripts/new-server` is the one command for a new server. `init` asks every
question at a terminal and writes `new-server.answers.yaml`; `run` does
everything else unattended and then runs `provision.sh`. An assistant writes
the answers file from `new-server example` and runs
`new-server run --answers FILE --json`. docs/03, "The one command", describes
it, and Theatre's `RUNBOOK.md` is the one-page guide.

A server repository gains the shim `scripts/new-server`, which
`bash scripts/check-server-files.sh --fix` adds after the scaffold bump.
Provision's commit guard (`lib/orchestrate.sh`) also accepts new-server's
commit, `new-server: settings for <alias>`, when it changes only the files
new-server writes. `provision.sh` now offers the inventory's SSH key when it tries root's key
before bootstrap, so a server whose root already accepts the administrator
key is not asked for a password. Nothing on a running server changes, and a
server that is already provisioned needs no action.
