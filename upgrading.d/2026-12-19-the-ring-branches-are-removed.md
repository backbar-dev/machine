## 2026-12-19 — The ring branches are removed, and releases are cut at the head of main

Auto-apply: yes

Machine no longer keeps the `ring-3` and `ring-7` branches or the
`server-ring.json5` Renovate preset. A server whose `.gitmodules` names
`ring-3` or `ring-7` under `[submodule "scaffold"]` must remove that
`branch` line to follow `main` again, and remove `server-ring.json5` from
`extends` in its Renovate config in the same commit. A server that should
still wait adds Renovate's waiting period on the Machine release tag
(docs/12, "Waiting before taking a release"). The shared preset now looks
that tag up through GitHub releases, which carry a publication time. A
server that names neither a ring nor the ring preset needs no change.

The Release workflow now tags only the head of `main`, once CI has passed
on it. A CI run that finishes for an older commit releases nothing, and the
head's own run releases everything since the last tag.
