## 2026-12-22 — A copy's Caddy site no longer clashes with the sign-in gateway

Auto-apply: yes

With Interlock 7e29c60's catalogue, the Caddy site written for a `backbar.yaml`
copy defined `@backbar_no_upgrade`, a name the catalogue also defines. Caddy
then refused the whole bundle, so no site on the server could load. Every
matcher name in a copy's site now begins `bbcopy_`, and nothing else in the
site changes. No host play is needed.

A server with no copy has nothing to do. Nor has a server that moves past this
release to one that contains the note of 23 December 2026, "A scaffold update
renders the app copies and Caddy files", because that update writes the site
itself. On any other server with a copy, a person has to write the copy's site
again, because `check-server-files.sh --fix` runs no renderer in this release.
Until the new files are committed, the server's CI fails on the old
`apps/<copy>/<copy>.caddy`. In the
server repository, on the branch that moves the scaffold, run these commands
and commit the result:

```
python3 scaffold/scripts/server/render-backbar-compose.py
bash scaffold/docker/render-caddy-routes.sh
git add apps .generated
```

Write the copies again before the server takes the catalogue from Interlock
7e29c60 (`apps/auth/auth.caddy`), or in the same commit. With the new catalogue
and an old copy, Caddy refuses to start and every site on the server goes down.
The deploy holds back the copy's containers, but Caddy still loads the copy's
old site, so the hold does not prevent this. Do not push either change to
`main` until CI has passed, because a direct push deploys without waiting for
CI.
