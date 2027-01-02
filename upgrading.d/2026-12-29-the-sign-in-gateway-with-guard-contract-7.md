## 2026-12-29 — The sign-in gateway with guard contract 7

Auto-apply: yes

- Machine is now tested with the sign-in gateway that was built from Interlock
  `44c0fea732de338d0e0b6ae6b53567ff437f5d35`. Its `auth.caddy` has
  guard contract 7. A server that keeps its gateway and its `auth.caddy` for now
  keeps working.
- That gateway sends a visitor on to an app by a short page, where it sent a
  redirect before.
- With contract 7, every browser receives `unsafe-none` as the
  `Cross-Origin-Opener-Policy` of a public route that imports `strip_public`. A
  guarded page keeps its app's value in a browser built on Chromium, as before.
- The renderer accepts the `auth.caddy` of contract 7, which an earlier release
  refuses.
- When two apps have the same proxy subnet, the renderer names the line to
  change and a subnet that no app has.

**Operator actions.** First take this release, in the order that the entry "A
server can apply the latest release without a wait" gives. Then change the
sign-in gateway in one commit of its own. A server whose `auth.caddy` has a contract
older than 6 follows the note of 2 January 2027, "Move a gateway to guard contract 6
or later", which has every step. From contract 6 these are enough:

- in `apps/auth/docker-compose.yml`, change the image line to
  `image: ghcr.io/backbar-dev/interlock:sha-44c0fea732de338d0e0b6ae6b53567ff437f5d35@sha256:94e721b8500e5fbba60f6489d617cfc67ac97e04aa1b3239ae59d0d5c647f103`;
- replace `apps/auth/auth.caddy` with that version's `deploy/auth.caddy`, and
  keep the server's own lines and snippets, such as the `scaffold-lint` comment;
- in `.scaffold-server.yml`, change `gateway_ref` to `44c0fea732de338d0e0b6ae6b53567ff437f5d35`;
- on a server with a demonstration gateway, take its image line from
  `scaffold/docs/templates/auth-demo/docker-compose.yml`;
- run `bash scaffold/docker/render-caddy-routes.sh` and commit `.generated`,
  which holds the gateway's manifest.

The new image also works with an `auth.caddy` of contract 6. An `auth.caddy` of
contract 7 needs both the new image and this release of Machine.

To go back, revert that commit first, and Machine only after that.
