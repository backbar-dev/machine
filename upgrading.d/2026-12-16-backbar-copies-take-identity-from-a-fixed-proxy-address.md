## 2026-12-16 — A backbar.yaml copy takes identity from the proxy's fixed address

Auto-apply: no — this change touches the stack gate, which enforces the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

`render-backbar-compose.py` gives each copy a proxy subnet of its own,
10.232.N.0/24, which it writes as a `# scaffold-proxy-subnet:` line at the
top of the copy's compose file, and supplies `BACKBAR_PROXY_ADDRESS`
(10.232.N.2) in the copy's environment. `render-caddy-routes.sh` then writes
that network into `networks.yml` with IPv6 off and a dynamic range of .128
to .255, and joins Caddy to it at .2, an address Docker never gives another
container. The copy accepts the identity headers only from that address.
`render-caddy-routes.sh` refuses a malformed marker and two apps on one
subnet. The proxy subnets come from 10.232.0.0/16, apart from the egress
pool (10.231.0.0/16 by default) and Docker's pool (10.200.0.0/16), and
`render-egress.py` refuses an `egress_subnet_pool` or a Docker pool that
overlaps 10.232.0.0/16.

A copy's web service, and each of its services, may keep, by the owner's
grant, root, a writable root, or any of the seven capabilities A5 lists. A
container whose `backbar.yaml` declares no health check has none, and that
needs no grant. A service with `image: app` shares the web service's grant. The
compose file writes only what the grant allows, with `cap_add` exactly the
granted capabilities, and never `init: true`.

Apps without the marker are written as before, so `networks.yml` does not
change until a copy declared in `backbar.yaml` is rendered. No server runs a
copy yet.

The stack gate changes in seven ways.

- `check-compose-hardening.py` now judges, for every service at the gate,
  what a container shares with the host: no-new-privileges, sensitive binds,
  host and container network modes, host PID, IPC, UTS, user and cgroup
  namespaces, `group_add`, `volumes_from`, and any `sysctls` other than
  `net.ipv4.ip_forward: 0`. A namespace mode that joins another container,
  such as `pid: service:caddy`, is refused as `host` is. Any seccomp,
  AppArmor, SELinux label or systempaths setting is refused, not only
  `unconfined`. `oom_score_adj` below -800, and `oom_kill_disable`, are
  refused; only Caddy and the gateway (`auth` or `auth-<name>`) may go below
  -799. A `cgroup_parent` must be absent or one of the memory tiers the
  docker role installs: `vps-noswap.slice`, `vps-noswap-front.slice`,
  `vps-batch.slice` or `vps-data.slice`.
  A copy's volumes (`<copy>_...`) may be mounted only by that copy's
  containers and its `<copy>-uid-init`, and Caddy's (`caddy_...`) only by
  `caddy` and `caddy-init`, judged by the volume's name and the name its
  top-level entry gives it. Every bind source, including a
  named volume whose `driver_opts` bind a host folder, must resolve, links
  followed, inside the release directory, apart from Monitor's read-only
  evidence folder. Before this change the gate left these controls to the
  release's own scaffold.
- With `--release`, a copy's containers (`<copy>` and `<copy>--<service>`
  where `apps/<copy>/backbar.yaml` exists) may hold only the keys and values
  that `render-backbar-compose.py` and the scaffold's overlays write; every
  other key is refused. A copy's volumes must be plain named volumes of its
  own, `<copy>_...`, with no driver, options, `external` or `name` of their
  own; its networks are its own, with aliases only; `cgroup_parent` is
  `vps-noswap.slice` or `vps-batch.slice`; an `env_file` lies inside
  `apps/<copy>/`; and `ports` are refused. The copy's own
  `docker-compose.yml` may define only the copy's containers, volumes and
  networks. Other apps' services keep the controls above, because their
  compose files are written by hand.
- A container labelled `vps-scaffold.audit=init-volume-owner` that carries
  `vps-scaffold.app`, or that mounts a copy's volume, must be
  `<app>-uid-init` in exactly the shape `render-app-uids.py` writes: busybox,
  the scaffold's change-of-owner command, and only volumes that the app's
  own services mount as the uid it names. Every other such init, such as
  Caddy's, now also passes the bind, `group_add`, `sysctls`,
  `volumes_from` and OOM controls.
- `vps-deploy-stack-gate` refuses a release whose scaffold has no
  `scaffold/docker/render-egress.py`, where before it ran only the privilege
  check and passed. A server must bump its scaffold to this release
  before it deploys with this gate, or every deploy is refused.
- A copy's granted relax is accepted for a service named
  `<copy>--<service>` only when the service's `vps-scaffold.relax` label,
  the `grants.relax` entry in the release's
  `apps/<copy>/backbar-decisions.yaml` and the image pinned there agree, when
  `apps/<copy>/` holds a `backbar.yaml` and a `docker-compose.yml` that
  defines the service, and when root is among the grants. The decisions file
  is read with backbarlib's strict loader, which the deploy-user role now
  installs at `/usr/local/lib/vps-scaffold/backbarlib.py`. Under a grant,
  `cap_add` must lie within the granted capabilities, and a granted service
  may have no bind and no `group_add` at all. `writable_root` changes
  nothing at the gate, which does not judge a read-only root or a health
  check; only the audit of running containers reads it.
- Revision 17 of `backbar.yaml` drops the `no_health` grant. A copy's
  container whose `backbar.yaml` declares no health command now has none,
  with no grant, apart from a `postgres` image, which keeps `pg_isready`.
  The checker accepts the missing check only with `--release`, so the
  audit of running containers still reports it. A copy with no health
  command carries `vps-scaffold.deploy.answers` (its `site.health.path`,
  default `/`) and `vps-scaffold.deploy.port` (its `site.port`, default
  8080), and the deploy engine waits after `compose up` until a `GET` of
  that path from Caddy's container answers below 500. The deploy fails
  first when Caddy dials the copy on another port than `site.port`, and its
  alert names both ports.
- `vps-release recheck`, which every rollback runs before it brings a kept
  release up, now also compares the release with its manifest.
- `restore.sh` runs `vps-release verify` on the deployed release before it
  starts any service.

`vps-release` also refuses a scaffold commit older than the stack gate it
expects. Each scaffold commit records its gate level in
`ansible/roles/deploy-user/files/scaffold-gate-level`, which this release
sets to 1, and a commit without the file is level 0. The floor applies
under both scaffold repositories, so a server cannot go back to a scaffold
whose host apply would install an older gate. A commit from the old
scaffold repository must also be an ancestor of that repository's main as
it stood when Machine moved, a fixed commit in `vps-release`. No such commit
carries the gate level, so the old repository admits no commit at all. A
server must move its scaffold to `backbar-dev/machine` before it takes this
release, or every deploy is refused.

Privileged mode, devices, unconfined profiles and every other capability
cannot be granted. The audit of running containers passes no `--release`,
so it still reports a relaxed service.

Read the diffs of `vps-deploy-stack-gate`, `check-compose-hardening.py` and
`vps-release`. Check that no app's compose file uses a seccomp or AppArmor
profile of its own, an `oom_score_adj` below -799 outside Caddy and the
gateway, a `cgroup_parent` other than the four memory tiers, a mount of Caddy's
volumes, or a namespace mode that names another container, because the gate
now refuses each of them. Then run `sudo vps-host-apply --notes-done` on the server
once the scaffold bump has deployed. Until then the installed gate refuses a
relaxed copy, or warns in warn mode.
