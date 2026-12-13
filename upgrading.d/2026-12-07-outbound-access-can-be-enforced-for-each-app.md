## 2026-12-07 — Outbound access can be enforced for each app

Auto-apply: yes

An app can open connections to any host on ports 443 and 587, because the
host firewall allows outbound traffic by port (containment finding F1). The
renderer can now enforce outbound access for each app: an enforced app joins
only internal networks, and reaches only the hosts its
`# scaffold-egress: <hosts> -- <why>` marker grants, through a new egress
proxy (nginx's stream module, which routes HTTPS by the name the app asks for
and decrypts nothing). An app opts in with
`# scaffold-egress-enforce -- <why>`, and `egress_enforced: true` in
`.scaffold-server.yml` enforces every app that does not carry
`# scaffold-egress-open -- <why>` (docs/04, "Outbound access").

A new server starts with `egress_enforced: true`: the scaffold's seed
`.scaffold-server.yml` and the server template carry it, so every app on a
new server is enforced unless it carries a recorded exception, and an image
that declares a host its marker does not grant is held back rather than
warned about. An existing server keeps its own `.scaffold-server.yml`, and
nothing changes on it until an app opts in or the file gains the line. Each render lists the apps
that are not yet enforced. Each enforced app with grants gets an egress proxy
of its own (`egress-<app>`, about 2.5 MiB).

vps-deploy now checks every release before the switch, whether or not any
app is enforced, and refuses the deploy with one alert when a check fails.
The committed `.generated/caddy` must match a fresh render of the release's
sources. Each service must come from exactly one app's file, and an app's
file may add only `volumes` and `environment` to Caddy. No service may join
another app's network or borrow another app's network, PID or IPC namespace,
and the rendered egress proxies must be exactly as rendered. An enforced app
must also join internal networks alone. The server's CI makes the same
checks, and the scaffold's CI runs them against the shapes of the
production server repos. The compose audit gains a control that an enforced
app's containers join internal networks alone, and the evidence bundle
records each app's outbound access. Caddy now runs with
`net.ipv4.ip_forward=0`, so the first deploy after the bump recreates it,
which drops its connections for a second or two. The host firewall and the
Docker daemon are not changed.

**Operator actions.** None for the bump: re-render and commit `.generated`
as usual; a release whose `.generated` was not re-rendered is now refused at
deploy as well as in CI. To enforce an existing server once its apps are
moved (docs/04, "Moving an existing app"), add `egress_enforced: true` to its
`.scaffold-server.yml`. To move an app, follow "Moving an existing app" in
docs/04. A kit app that calls outside hosts needs vps-app-kit v0.15.0 or
later, whose egress client dials the proxy's address (`VPS_EGRESS_PROXY`).
Mark ntfy `scaffold-egress-open` before setting `egress_enforced: true`.

