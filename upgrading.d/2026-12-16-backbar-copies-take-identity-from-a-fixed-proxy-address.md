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

A service of a copy may keep, by the owner's grant, root, a writable root,
any of the seven capabilities A5 lists, or no health check. The compose file
writes only what the grant allows, and never `init: true`.

Apps without the marker are written as before, so `networks.yml` does not
change until a copy declared in `backbar.yaml` is rendered. No server runs a
copy yet.

The stack gate changes in five ways.

- `check-compose-hardening.py` now judges, for every service at the gate,
  what a container shares with the host: no-new-privileges, sensitive binds,
  host and container network modes, host PID, IPC, UTS, user and cgroup
  namespaces, `group_add`, `volumes_from`, and any `sysctls` other than
  `net.ipv4.ip_forward: 0`. Every bind source must resolve, links followed,
  inside the release directory, apart from Monitor's read-only evidence
  folder. Before this change the gate left these controls to the release's
  own scaffold.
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
  may have no bind and no `group_add` at all. `writable_root` and
  `no_health` change nothing at the gate, which does not judge a read-only
  root or a health check; only the audit of running containers reads them.
- `vps-release recheck`, which every rollback runs before it brings a kept
  release up, now also compares the release with its manifest.
- `restore.sh` runs `vps-release verify` on the deployed release before it
  starts any service.

Privileged mode, devices, unconfined profiles and every other capability
cannot be granted. The audit of running containers passes no `--release`,
so it still reports a relaxed service.

Read the diffs of `vps-deploy-stack-gate`, `check-compose-hardening.py` and
`vps-release`, then run `sudo vps-host-apply --notes-done` on the server
once the scaffold bump has deployed. Until then the installed gate refuses a
relaxed copy, or warns in warn mode.
