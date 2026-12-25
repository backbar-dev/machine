## 2026-12-18 — Review changes to the classifier’s inputs and match presets to the scaffold pin

Auto-apply: no — this changes the two-signature classifier and the files that always need a person. Review the scaffold bump and run `sudo vps-host-apply --notes-done` after it deploys.

A change to `scripts/server/backbarlib.py` or `server-files/MANIFEST`
now needs the same operator review as a change to the classifier itself.

When a scaffold bump also updates the shared Renovate preset, root fetches
the release tags from the scaffold repository with the pin. The preset
must advance, its tag must resolve to the new pin and that pin must
descend from the old one. If the server cannot establish all three,
the two-signature rule requires an administrator’s signature.
