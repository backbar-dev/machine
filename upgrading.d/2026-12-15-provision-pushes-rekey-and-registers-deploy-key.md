## 2026-12-15 — Provision pushes the re-key and registers the deploy key itself

Auto-apply: yes

Bootstrap now makes the server's read-only deploy key in the deploy account,
so `provision.sh` and `restore.sh` no longer make it over SSH. Bootstrap runs
only on a new server, so a running server is not changed.

`provision.sh` no longer stops for a person to push the re-key commit or to
register the deploy key. It pushes the re-key to `main` only as a
fast-forward of commits the run made, and opens a pull request when `main`
is protected. It registers the deploy key with the operator's `gh` sign-in
and refuses to go on unless GitHub reports the key as read-only. Without
`gh` signed in as a repository administrator, the run stops at the deploy
key as it did before (docs/03, "Fast path").
