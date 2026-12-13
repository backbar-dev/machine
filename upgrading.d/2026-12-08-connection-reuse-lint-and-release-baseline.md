## 2026-12-08 — Server CI checks Caddy's connection reuse, and each release gets a performance baseline

Auto-apply: yes

Server CI gains a step, "Verify Caddy's connection reuse is in the supported
shape", which runs `docker/check-caddy-pool.py` over the committed `Caddyfile`,
the rendered routes and the global options in `run-caddy.sh`. It refuses the
settings that make Caddy open a new connection for every request: upstream
keep-alive off or under 30 seconds, an idle upstream pool or connection cap
under 32, `versions 1.0`, a `Connection: close` header, a client idle timeout
under 30 seconds, `servers { protocols }` without `h2`, and `session_tickets`.
Caddy's defaults pass, and no server sets any of these today, so nothing
changes on a server. A server that needs one of them declares it with a
comment directly above the line, for example
`# scaffold-lint: pool-exception pool-idle-per-host -- a single-user tool`, and
`docs/04-server-repo.md` describes the check. The platform's own repository
also gains a performance baseline for each release (`bench/waterfall/baseline.sh`)
and a decision record, `design-docs/decisions/proxy-engine-and-socket-transport.md`,
for keeping Caddy and the Docker bridge. These two are maintainer tooling and
touch no server.

**Operator actions.** None.
