---
title: "The scaffold bump carries its own pins"
summary: "The decision of 9 December 2026 that Renovate moves the scaffold commit in the two workflow callers, and the preset tag, in the same pull request as the submodule, so that a scaffold bump passes without a repair command."
weight: 70
date: 2026-12-09
status: superseded
supersedes: []
superseded_by: "2026-12-19-servers-follow-machine-releases"
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

A Renovate pull request that moves the scaffold submodule also moves the three values in an instance that name the scaffold: the commit in the `uses:` line of `ci.yml`, the same commit in `secret-scan.yml`, and the release tag on the shared preset in `renovate.json5`. Two custom managers in the shared preset (`renovate/server.json5`) do it, and a rule gives the submodule and both managers the group name `scaffold`, so that they travel in one pull request. The two callers are no longer listed in the preset's `ignorePaths`. The commit stays written in the file as a full commit hash, so the CI supply chain stays pinned by commit.

`check-server-files.sh` still requires the commit to equal the submodule's. It now also refuses an instance whose Renovate config ignores a caller or has no manager for the commit, and it prints its verdict last, with the one command that repairs it.

## Alternatives considered

Deriving the ref at run time was the first choice, since it would remove the need to rewrite anything. GitHub does not allow it. The ref after `@` in a reusable workflow's `uses:` must be a literal, and a local `uses: ./scaffold/…` cannot read a submodule that has not been checked out when the workflow is parsed. Calling a floating branch instead of a commit would also have worked, and it was refused because it leaves the CI supply chain unpinned.

The repair command run as a Renovate post-upgrade task was the existing arrangement. The hosted Renovate app does not allow-list the command, so the pull request could never go green on its own, and an instance cannot change the app's allow-list.

Loosening the check to accept an older commit in a caller would make every bump pass, and it would leave the workflow definition and the scripts it runs at different versions with nothing to move the older one. It was refused.

## The reason

The preference order puts removing the decision first, and a literal commit makes that impossible, so the next best thing is to make the change that the bump needs part of the bump. Renovate reads the submodule and the callers from the same run, both follow the scaffold's main branch, and so they agree. The preset is the one place every instance already takes its Renovate rules from, so the fix reaches every instance by its own scaffold bump and none needs a rule of its own. If the two ever disagree, for instance because a commit lands between two lookups, the drift check fails the pull request, and Renovate's next rebase brings them together.

The decision does not cover the other files the check compares, the `scripts/` shims, which are thin and change only when the scaffold changes them. The scaffold's own pull request says so in an upgrade note when it does, and the repair for those is still `check-server-files.sh --fix`.
