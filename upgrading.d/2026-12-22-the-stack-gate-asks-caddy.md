## 2026-12-22 — A deploy is refused when Caddy would refuse its configuration

Auto-apply: yes

The stack gate now asks the release's own pinned Caddy whether it accepts the
configuration that the release would load, before any container is recreated.
Until now only server CI asked, and a push straight to `main` deploys without
waiting for CI. If Caddy refuses, the deploy stops with the alert "Deploy
refused: Caddy configuration", the running sites are unchanged and
`/opt/deploy` does not move. Both deploy engines run the same gate, and the
`vps-deployd` binary does not change.

If the check itself cannot be made, the deploy goes on and an alert says that
the configuration was not checked (docs/15, "The Caddy check").

The check uses the settings and the read-only files that an app adds to Caddy,
and it never prints a setting's value. For a rollback that a person runs, a
refusal is an alert and the rollback goes on.

A warning from the gate no longer hides the title of a refusal that follows it.

`check-caddy-adapt.sh` is now installed as root's own copy, so it joins the
files that a server applies by itself only from an official release at least
3 days old.
