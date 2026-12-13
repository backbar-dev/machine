## 2026-12-06 — Each image's declaration is compared with what the server allows

Auto-apply: yes

Apps built with vps-app-kit now carry a declaration in their image, as the
label `org.vps-app-kit.declaration` (kit PR uppertoe/vps-app-kit#28). Before
each deploy, vps-deploy reads every image's declaration by digest and
compares it with what the server allows, with
`scaffold/scripts/server/check-app-declarations.py` from the release being
deployed (docs/04, "What an app may declare"). An image that declares a data
class above the server's or above its app's new `scaffold-data` marker, that
lacks card roles or card pages the app's snippet grants, or whose
declaration cannot be read, is held back: the services that run it keep the
containers they had, the app's `deploy.sh` is skipped, the rest of the
deploy goes ahead, and one alert names each app and the reason. If the check
cannot run at all, the deploy is refused with one alert and the running
release does not change. A server in the default access mode runs the same
check from `~/deploy`, which holds back an image in the same way; there the
checkout has already moved when a check that cannot run stops the deploy,
but no container changes.

A host that the app's `scaffold-egress` marker (docs/04, "Outbound access")
does not list is a warning while `.scaffold-server.yml` sets
`declarations_enforced: false` or leaves it out, and a first-party image
without a declaration is a warning while `image_signing_enforced` is false.
`declarations_enforced` decides only whether such a declaration holds an
image back; `egress_enforced` still decides what an app can reach, and this
change leaves it as it is. No image carries a declaration until its
app adopts the kit release that writes one, so until then every first-party
image is reported as a warning in the deploy log and in CI, and nothing is
held back.

The server CI gains a step that makes the same comparison against the
registry and fails the pull request on anything the box would hold back, so
Renovate does not merge such a digest. check-server-files fails on a
`scaffold-data` or `scaffold-egress` marker it cannot read, and accepts the
two new settings as `true` or `false` only.

**Operator actions.** None are required. The site play installs the new
vps-deploy. Before an app adopts the declaration, make sure its
`# scaffold-egress: <hosts> -- <why>` marker lists every host it sends
information to, its mail server included, so that the warnings name only
new hosts. Add `# scaffold-data: <class> -- <why>` to any
app that should stay below the server's class.
