## 2026-12-07 — The platform mounts the gateway's key set into apps that verify signed identity

Auto-apply: yes

An app that checks the gateway's signed `Remote-Assertion` now declares it
with a marker line in its snippet, `# scaffold-signed-identity -- <why>`, and
the route renderer mounts the gateway's `signing-keys.pub` into the app,
read-only at `/etc/vps-auth/signing-keys.pub`. The mount is written into
`.generated/caddy/networks.yml` in the long form with `create_host_path:
false`, so a missing key set fails the compose up instead of Docker creating
an empty directory in its place. Each app is given the key set of the gateway
that guards its sites, so on a server with a second gateway an app on that
gateway's domain is given `apps/auth-<name>/signing-keys.pub`. The renderer,
`check-server-files.sh` in CI and `vps-release prepare` on the server each
refuse an app with the marker whose gateway has no key set, naming the
gateway and the fix (docs/07, "Signed identity").

The host part of this change is a new check in `vps-release prepare`, which
the deploy-user role installs. A server may apply it by itself.

**Operator actions.** None at the pointer bump, because no app carries the
marker yet and the rendered files do not change. Before an app on a server
adopts signed identity, the server's gateway must sign: its pin must be at
gateway commit `f4da800` or later, `AUTH_SIGNING_KEY` must be in its SOPS
secrets, and its public line must be committed in
`apps/<gateway>/signing-keys.pub`. A gateway without a key must
gain one before any app there adopts signed identity. An app whose compose
file already mounts `/etc/vps-auth/signing-keys.pub` itself, as the kit's
README described for v0.13, is warned about by the renderer; replace that
mount with the marker.
