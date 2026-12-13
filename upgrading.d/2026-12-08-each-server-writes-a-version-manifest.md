## 2026-12-08 — Each server writes a version manifest after every deploy and site play

Auto-apply: yes

The host-apply role installs `vps-version-manifest` and a path unit that
runs it whenever a deploy records its commit or a site play records the
scaffold it applied. It writes `/var/lib/vps-deploy/version-manifest.json`:
the live server repository commit, the scaffold the release pins and the one
the host layer applied, the host-apply plan, any rollback hold, and every
container's image reference, digests and source labels, with the sign-in
gateways listed apart (docs/12, "The version manifest"). The play writes the
first manifest itself. No operator action is needed.
