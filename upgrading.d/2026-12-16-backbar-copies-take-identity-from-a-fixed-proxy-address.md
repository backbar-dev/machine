## 2026-12-16 — A backbar.yaml copy takes identity from the proxy's fixed address

Auto-apply: no — this change touches the stack gate, which enforces the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

`render-backbar-compose.py` gives each copy a proxy subnet of its own,
10.231.N.0/24, which it writes as a `# scaffold-proxy-subnet:` line at the
top of the copy's compose file, and supplies `BACKBAR_PROXY_ADDRESS`
(10.231.N.2) in the copy's environment. `render-caddy-routes.sh` then writes
that network into `networks.yml` with IPv6 off and a dynamic range of .128
to .255, and joins Caddy to it at .2, an address Docker never gives another
container. The copy accepts the identity headers only from that address.
`render-caddy-routes.sh` refuses a malformed marker and two apps on one
subnet.

A service may now keep, by the owner's grant, root, a writable root, any of
the seven capabilities A5 lists, or no health check; the compose file writes
only what the grant allows, and never `init: true`.

Apps without the marker are written as before, so no `networks.yml` changes
until a copy declared in `backbar.yaml` is rendered. No server runs one yet.
The stack gate now accepts a copy's granted relax. `vps-deploy-stack-gate`
passes the release directory to `check-compose-hardening.py` as `--release`.
For a service named `<copy>--<service>`, the checker counts root, a writable
root, no health check, and `cap_add` from the seven (`CHOWN`, `DAC_OVERRIDE`,
`FOWNER`, `FSETID`, `KILL`, `SETUID`, `SETGID`) only when three things agree:
the service's `vps-scaffold.relax` label, the `grants.relax` entry in the
release's `apps/<copy>/backbar-decisions.yaml`, and the image pinned there.
Anything else is refused as before, and no `deploy_stack_exceptions` entry is
needed for a granted relax. Privileged mode, devices, unconfined profiles and
every other capability cannot be granted this way. The audit of running
containers passes no `--release`, so it still reports a relaxed service.

Read the diffs of `vps-deploy-stack-gate` and `check-compose-hardening.py`,
then run `sudo vps-host-apply --notes-done` on the server once the scaffold
bump has deployed. Until then the installed gate refuses a relaxed copy, or
warns in warn mode.
