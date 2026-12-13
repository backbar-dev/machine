## 2026-12-08 — A declaration refusal names the Circuit release it needs

Auto-apply: yes

When `check-app-declarations.py` holds an image back because its declaration
lacks a field, the message now names the field and says which Circuit (the
vps-app-kit) release to rebuild the app with: "missing the field
hard_unconfirmed; rebuild the app with Circuit (the vps-app-kit) v0.17.0 or
later". A declaration with a field this check does not know says to update
the scaffold instead.

The same minimum, and the fields a declaration must carry, are published in
`scripts/server/declaration-requirements.json`, which the app's CI reads, so
an app on an older Circuit now fails its own checks before it is deployed.
Nothing changes on a server that already deploys.
