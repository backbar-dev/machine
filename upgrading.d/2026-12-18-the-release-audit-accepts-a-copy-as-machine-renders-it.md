## 2026-12-18 — The release audit accepts a copy as Machine renders it

Auto-apply: no — this change touches the stack gate, which enforces the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

The release audit, `check-compose-hardening.py --release`, refused three
things that `render-backbar-compose.py` and `render-caddy-routes.sh` write
for a `backbar.yaml` copy. A release holding any of them could not deploy.
The audit now accepts each one only in the form Machine writes and only
where the copy's own files ask for it:

- `init: true`, on the web service when `backbar.yaml` sets `run.init:
  true`, and on `<copy>--<service>` when that service sets `init: true`
  (A5). Any other value, and an `init` that `backbar.yaml` does not ask for,
  is refused.
- `cgroup_parent: vps-data.slice`, on `<copy>--<service>` when
  `backbar-decisions.yaml` sets `deploy.tiers.<service>: data` for a service
  that `backbar.yaml` declares (A7). The web service stays in
  `vps-noswap.slice`. `vps-batch.slice`, which Machine no longer writes for
  a copy, is now refused.
- The `<copy>_members` network, on the web service alone and with no
  settings, when the decisions file grants the directory and the copy's
  snippet carries its `scaffold-members` marker (A10.5). The network must be
  internal and named for the project, and exactly one gateway may share it,
  as `auth-members`. Any other service, alias, address pool or member is
  refused.

The audit also judges each network a container joins by the name Docker
gives it, its `name:` or `<project>_<key>`, where before it compared only
compose keys. A network that is `external`, one whose `name:` is another
key's name in the project or one of Docker's own, and two keys that share a
name, are refused for every container. No renderer writes `name:` or
`external:` for a network, so a rendered stack is unaffected. A hand-written
app may still give a network a name outside the project.

A copy rendered before the data tier replaced the batch tier must be
rendered again with
`python3 scaffold/scripts/server/render-backbar-compose.py <copy>` before it
deploys.
