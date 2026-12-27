## 2026-12-27 — Machine is tested with Interlock acd19f1

Auto-apply: yes

Machine is now tested with the sign-in gateway that was built from Interlock
`acd19f1c`. The image check in a server's CI no longer warns about that image.
It warns about the earlier one, from `993cf0a1`. The gateway's guard contract
stays 6, and its `auth.caddy`, settings and database have not changed.

**Operator actions.** None is needed for this update. If your server still pins
the gateway from `993cf0a1`, change these two values in one commit:

- in `apps/auth/docker-compose.yml`, the image's digest to
  `sha256:63ed1e84d9d541caa7cdb7b0c896fdaa09f0985fc3289608991c8987cb72f1be`;
- in `.scaffold-server.yml`, `gateway_ref` to
  `acd19f1c4980ea2650f8328094eaeec40bcf920c`.

A server on a gateway older than `993cf0a1` must also take the new gateway's
`deploy/auth.caddy` as its `apps/auth/auth.caddy`. Compare the two files first,
because the copy replaces everything that you added to yours. The gateway's own
snippets, and the lines of its sign-in site that protect it, must stay as the
gateway has them, and the server's CI checks both
(`scaffold/scripts/server/check-guard-contract.sh`). Carry your own snippets
over under names that the gateway does not use. Then run
`bash scaffold/docker/render-caddy-routes.sh` and commit the result with the two
values.

A check on `993cf0a1` failed after that image was published. Before this
release, the image provenance check refused the earlier image.
