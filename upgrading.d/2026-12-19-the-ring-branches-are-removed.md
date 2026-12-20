## 2026-12-19 — Every server follows Machine releases, and the ring branches are removed

Auto-apply: yes

Every server now follows Machine releases through one Renovate update: the
release tag on the shared preset, proposed once GitHub published the release
3 days earlier. The update's post-upgrade step moves the scaffold to exactly
that release and writes the callers and shared files in the same pull
request, and CI fails a scaffold that is not at its preset tag's commit.
Renovate no longer moves the submodule to `main` itself. A server sets
nothing (docs/12, "How a server follows Machine").

Machine no longer keeps the `ring-3` and `ring-7` branches or the
`server-ring.json5` preset. A `branch` line under `[submodule "scaffold"]`
in `.gitmodules` is now ignored. A server that extends `server-ring.json5`
must remove it from `extends` in its Renovate config; any other server needs
no change. The Release workflow now tags only the head of `main`.
