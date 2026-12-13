## 2026-12-09 — One shared Renovate preset for every server

Auto-apply: yes

`renovate/server.json5` holds the Renovate settings that every server
repository had copied by hand: no Postgres major updates, grouped image
digests, the verified command after a scaffold bump, staged GitHub Actions
updates, the gateway held for a reviewed pin, and the `ignorePaths` for the
managed workflow copies. A server extends it with
`"github>backbar-dev/machine//renovate/server.json5#vYYYY.MM.DD"`, where
the tag is the newest release the server's scaffold contains, and keeps only its
first-party image rule. `check-server-files.sh --fix` writes that tag on each
scaffold bump and the check fails when it is missing or differs, so a change to
the preset reaches a server only when its scaffold moves to a release that holds
it. `check-renovate-config.py` now reads the scaffold's presets, fails on one
the scaffold does not hold, and judges the config as Renovate assembles it.
Nothing changes on a server until its `renovate.json5` is edited; docs/12 ("The
shared Renovate preset") lists the steps, to be taken with the server's next
scaffold bump.
