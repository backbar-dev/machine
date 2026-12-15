## 2026-12-16 — A backbar.yaml copy takes identity from the proxy's fixed address

Auto-apply: yes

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
The stack gate still holds its own allow-list: a service that keeps root, or
`FSETID` or `KILL`, needs an entry in `deploy_stack_exceptions` until the gate
reads the owner's grants.
