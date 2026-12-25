## 2026-12-25 — The checks after a deploy know the present gateway's answers

Auto-apply: yes

The sign-in gateway pinned since 21 December 2026 names its session cookie
`__Host-backbar-session`, and it sends a visitor who is not signed in to
`/_backbar/start` on the site's own address (spec A10.3). The checks after a
deploy still expected the earlier cookie name and the gateway's `/login` page.
On a server with that gateway:

- the engine's smoke test failed after every deploy. The deploy stayed live,
  the server sent the alert "Deploy checks failed", and `vps-deploy` ended with
  exit 6;
- `vps-deploy-probes` failed after every deploy on a server with a site that is
  wholly behind the sign-in. The server rolled the release back and held its
  commit (exit 7), or, when the rollback rule does not allow that, left the
  deploy live with an alert (exit 8 with the engine);
- `docker/check-routes.sh`, when somebody ran it, reported every guarded path
  as served without sign-in.

The three now accept the present gateway's answers and still accept those of an
earlier gateway. `vps-deploy-probes` accepts `/login` only over HTTPS on a site
of the same server that has no gate, as the gateway's own site is. It accepted
any host before. The smoke test now fails when `docker-compose.yml` includes the
gateway and the gateway is not running. It passed over that before.

**Operator actions.** None on a server whose deploys end with success or with
the smoke test's alert alone.

A server that rolls its deploys back cannot take this version in the ordinary
way, because it installs the host layer of the live release and rolls back the
commit that names this version. In that commit, list each site that the alert
names in `deploy-probes.skip` at the root of the server's repository, one
hostname and a reason on each line (docs/05). The deploy then stays live and the
server applies this version. Remove those lines once
`sudo vps-host-apply --plan` prints `current`. The server does not check the
listed sites until you do.

An administrator who keeps a smoke hook of their own has already set
`deploy_engine_smoke: none`, and the play leaves that hook alone.
