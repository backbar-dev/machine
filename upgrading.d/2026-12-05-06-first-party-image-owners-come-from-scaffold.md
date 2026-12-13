## 2026-12-05 — First-party image owners come from `.scaffold-server.yml`

The image provenance check and the server's image-age alert no longer carry
a built-in list of GitHub owners. Both read `first_party_owners` from the
server repo's `.scaffold-server.yml` (owner names separated by spaces). If
the setting is absent, the provenance check uses the repository's own owner
and prints a note, and the image-age alert sends one notice that it has
nothing to watch. `notify_image_age_namespaces` now defaults to empty; an
inventory value still takes precedence.

**Operator actions.** Add `first_party_owners:` to `.scaffold-server.yml`,
listing every GitHub owner whose `ghcr.io` images this server runs as its
own, and commit it with the pointer bump. A server whose images all live
under the repository's own owner may leave it out. Then re-run
`site-quick.yml`, so that the image-age unit stops passing the old list.

Auto-apply: no — set `first_party_owners` in `.scaffold-server.yml`, then re-run `site-quick.yml`
