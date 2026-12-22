## 2026-12-22 — A copy's Caddy site no longer clashes with the sign-in gateway

Auto-apply: yes

With Interlock 7e29c60's catalogue, the Caddy site written for a `backbar.yaml`
copy defined `@backbar_no_upgrade`, a name the catalogue also defines. Caddy
then refused the whole bundle, so no site on the server could load. Every
matcher name in a copy's site now begins `bbcopy_`, and nothing else in the
site changes. No host play is needed.

A server with no copy has nothing to do. A server with a copy has to write the
copy's site again, because the scaffold update does not do it:
`check-server-files.sh --fix` runs no renderer. Until the new files are
committed, the server's CI fails on the old `apps/<copy>/<copy>.caddy`, and the
deploy holds the copy back. In the server repository, on the branch that moves
the scaffold, run these commands and commit the result:

```
python3 scaffold/scripts/server/render-backbar-compose.py
bash scaffold/docker/render-caddy-routes.sh
git add apps .generated
```
