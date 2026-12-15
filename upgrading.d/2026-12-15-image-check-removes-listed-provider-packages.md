## 2026-12-15 — The image check removes listed provider packages

Auto-apply: yes

Full image verification now purges the packages that a provider adds to its
image from outside Ubuntu's archive, when
`ansible/files/image-verify/provider-packages.tsv` lists them, and then
verifies the image again with every check. The list names Hetzner's
`hc-utils` to begin with, so a new Hetzner server no longer stops for a
person at this step. Nothing is accepted: a listed package that cannot be
purged, any finding that the second verification makes, and any package
from outside the archive that the list does not name still stop the run
before bootstrap. The second verification finds what a purge leaves in the
places its checks examine, and docs/08 lists the places they do not. Two
checks are new and run in every mode. A diversion is a finding when it is
local, when its holder is not installed, or when its holder does not ship
the diverted path while a file is there, and a diversion no longer counts as
owning a file. A running program, or an interpreter's script, that has been
deleted and that no package owns at that path is a finding. After a purge, a
process still running from the purged package's files is a finding as
well. The checker reads the list only from the file copied beside it,
so no inventory setting or environment variable can add to it, and adding
an entry is a reviewed change to Machine (docs/08, "Image verification").

The stop for a finding now also tells someone who does not look after the
server's security to send the report to the person who looks after the
Backbar estate.

The image check runs only on a new server, so servers that are already built
are not affected.
