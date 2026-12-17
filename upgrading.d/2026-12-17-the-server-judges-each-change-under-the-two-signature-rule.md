## 2026-12-17 — The server judges each change under the two-signature rule

Auto-apply: no — this change touches the deploy-user role, which holds root's release chain, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

`vps-release` now compares the tree of the commit the server last accepted
with the tree of the tip after the signature check, using a classifier that
the deploy-user role installs at `/usr/local/lib/vps-scaffold/vps-change-class`.
The classifier answers routine, platform update or widening, as the definition
of `backbar-decisions.yaml` (A7.1) sets out. A change to a server repository
is routine when it only changes digests in existing decisions files, and a
platform update when it only moves the scaffold pin with the values that travel
with it. Every other change is widening.

The rule is off by default, through the new inventory variable
`deploy_two_signature: false`, which the role writes to `release.env` as
`DEPLOY_TWO_SIGNATURE`. While it is off, each deploy writes one line to the
deploy log that says what the rule would have decided, and nothing else changes.
Setting `deploy_two_signature: true` and applying the deploy-user role turns the
rule on. A widening change is then deployed only when a commit at or after it
carries an SSH signature from a key in `/etc/ssh/allowed_signers`, and only
routine changes or a platform update follow that commit. A signature from
GitHub's web-flow key never accepts a widening change, and an empty
`allowed_signers` accepts none. A change that waits is not deployed, the
running release stays, and the administrator receives one ntfy alert for it.
`vps-release prepare` and `check-commit` exit 3 for a change that waits, which
`auto-deploy` and the deploy engine read as handled. The deploy engine,
`vps-deployd` 0.1.11, now reads that exit as a held change, where before it
read any failed `prepare` as a failure.

The classifier that judges a change is always root's installed copy, never one
carried by the change. Apply the deploy-user role before turning the rule on,
and read the logged lines for a while first.
