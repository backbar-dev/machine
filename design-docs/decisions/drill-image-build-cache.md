---
title: "Drill images are cached by their build inputs"
summary: "The owner approved a drill image build cache, and implementation is pending. Stack drills will reuse a recent image when all build inputs match. Setup drills will keep testing the full build."
weight: 44
date: 2026-12-10
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-10
---

## The decision

On 10 December 2026 the owner approved an image-build cache for disposable
stack drills. `drillbox build --from-image` will reuse a prepared Hetzner
snapshot when its build inputs match. On a cache miss, it will run the full
build and take a new snapshot. This decision records approved work; the
option has not been implemented.

The cache key will combine the git tree hashes of every input to the image
build, including Ansible roles, playbooks and group variables, the drillbox
build scripts and drill host variables, together with the base Ubuntu image
ID. The input list should come from the build script's copy-in step where
possible. It should include uncertain inputs rather than risk reusing a
stale image. Changes elsewhere in Machine will not invalidate the cache.
Dirty input paths must either stop the cached build or have their working
tree changes included in the key.

The snapshot will carry the key in a Hetzner label. A matching snapshot must
also be within a maximum age of about seven days, so that an unchanged key
does not leave package updates unapplied indefinitely. The full build
already applies upgrades. The cache will retain the last few snapshots and
delete older cache snapshots.

Every new box must regenerate its SSH host keys, machine identity and
release key through the existing identity-reset step. The cache remains
subject to the [drill-box rules](drill-boxes.md), including their limits on
production authority and spending.

The prepared image is for stack drills, including benchmarks, graceful
failure and hostile-app containment. Rebuild drills, first-run provisioning
and checks of host changes will continue to build from scratch. A full
build must also run weekly and whenever the host roles change, so that the
setup path remains exercised.

## Alternatives considered

Building every stack drill from scratch repeats provisioning even when its
inputs have not changed. Keying the cache by the Machine commit would also
rebuild it for unrelated changes. Reusing an image without checking all its
inputs or limiting its age could silently test an older host configuration.

## The reason

The working measurement behind this decision put a complete drill-box build
at about nineteen minutes, including about ten minutes for first-run host
provisioning. Reusing a matching image should leave more of a stack drill's
time for the behaviour it measures. That saving has not yet been measured.
Keeping full setup drills and recurring builds preserves evidence that a
fresh installation still works.
