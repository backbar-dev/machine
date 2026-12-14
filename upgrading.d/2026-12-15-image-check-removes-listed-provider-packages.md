## 2026-12-15 — The image check removes listed provider packages

Auto-apply: yes

Full image verification now purges the packages that a provider adds to its
image from outside Ubuntu's archive, when
`ansible/files/image-verify/provider-packages.tsv` lists them, and then
verifies the image again with every check. The list names Hetzner's
`hc-utils` to begin with, so a new Hetzner server no longer stops for a
person at this step. Nothing is accepted: a listed package that cannot be
purged, a file or service that a purge leaves behind, and any package from
outside the archive that the list does not name still stop the run before
bootstrap. The checker reads the list only from the file copied beside it,
so no inventory setting or environment variable can add to it, and adding
an entry is a reviewed change to Machine (docs/08, "Image verification").

The stop for a finding now also tells someone who does not look after the
server's security to send the report to the person who looks after the
Backbar estate.

The image check runs only on a new server, so servers that are already built
are not affected.
