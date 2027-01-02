## 2027-01-02 — Move a gateway to guard contract 6 or later

Auto-apply: yes

From guard contract 6 each address has its own session cookie, which the
sign-in gateway hands over at `/_backbar` on that address. This note lists
everything that a server with an older gateway changes, in one commit. It takes
the place of the steps in earlier notes. The first line of
`apps/auth/auth.caddy` names the contract, and a file without that line is older
than contract 6.

**New check.** The Caddy renderer refuses a route file on which nobody could
sign in, and names the file, the line and what to write. It refuses a line that
looks for the cookie `vps_auth_session`, and a site with a guard that does not pass
`/_backbar` to the gateway. Until now every check and every probe after a deploy
passed on such a server. A server whose contract is older than 6 is not checked.

**Operator actions.** First take this release of Machine and let its host layer
apply. Then, on a server with an older gateway, make one commit:

1. In **every** gateway folder, `apps/auth` and each `apps/auth-<name>`, change
   the image in `docker-compose.yml` to the same new Interlock image. The
   gateways share one `auth.caddy`, so they move together.
2. Replace `apps/auth/auth.caddy` with `deploy/auth.caddy` of that Interlock
   commit. Keep this server's own sign-in site, its `scaffold-lint` comments and
   any snippets under its own names.
3. In `.scaffold-server.yml`, set `gateway_repo: backbar-dev/interlock` and
   `gateway_ref` to that commit, and name `backbar-dev` in `first_party_owners`
   beside the owners already there.
4. In the apps' own route files, `apps/<app>/<app>.caddy`:
   - where a line looks for `vps_auth_session` in a `Cookie` header, write
     `*backbar-session=*`. Where it looks in a `Set-Cookie` header, write two
     lines, for `backbar-session=*` and `__Host-backbar-session=*`;
   - in a guarded site, a block that serves everyone else needs
     `import public_route` in its `route`, before the `reverse_proxy` or
     `file_server`;
   - a guard written out with `import auth_gate_role` needs
     `import backbar_paths` after `import strip_client_identity`, in the block
     that takes the remaining paths.
5. Look for `/logout` in every app's settings, in `docker-compose.yml`, in
   `.env.example` and in the settings under `secrets/`. Opening that address no
   longer signs anyone out. From Interlock commit `ffda3f8` it leads to
   `/account/session` on the gateway's address, which asks and then signs the
   person out. With an earlier image, the person sees "404 page not found" and
   **stays signed in**. Point each setting to `/account/session` directly. Where
   the value is in `secrets/`, a line under `environment:` in the Compose file
   takes precedence over it, so no secret has to be opened.
6. Run `bash scaffold/docker/render-caddy-routes.sh`, and commit the result with
   the rest.

**Everyone is signed out** of the sites that the gateway guards, because the
older cookie is no longer read. An app that keeps a session of its own may keep
it. Tell people beforehand. After the deploy, sign in to and out of each app in a
private window.

To go back, revert that commit and deploy it, before you go back to an older
Machine. Sessions from before the change then work again, and people who signed
in after it sign in again. What people saved stays. The newer gateway deletes the
tables of teams, which no longer exist, and an older gateway creates them empty.
