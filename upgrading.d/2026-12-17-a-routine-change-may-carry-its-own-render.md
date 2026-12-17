## 2026-12-17 — A routine change may carry its own render

Auto-apply: no — this change touches the deploy-user role, which holds root's release chain, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

Under the two-signature rule, a digest bump in `backbar-decisions.yaml` was
classed routine only when the copy's committed `docker-compose.yml` did not
change, yet the deploy and CI hold any copy whose committed render no longer
matches. A routine bump therefore could never reach a running copy.

`vps-change-class` now also accepts the copy's re-rendered folder in a routine
change, when three things hold. The decisions file changes by digests only, and
nothing else differs. The tip's copy folder is byte for byte what root's
renderer, taken from the scaffold mirror at the base commit's pin, produces from
the tip's files. The base's copy folder is likewise byte for byte that
renderer's output from the base's own files, so a renderer change cannot reach a
copy across two merges. Anything else stays widening, including a hand edit, a
link, a missing mirror or a copy added or removed. `vps-release` passes the
mirror to the classifier only after the scaffold pin has passed its usual check.

Nothing changes while `deploy_two_signature` is off, beyond the line each
deploy logs about what the rule would have decided.
