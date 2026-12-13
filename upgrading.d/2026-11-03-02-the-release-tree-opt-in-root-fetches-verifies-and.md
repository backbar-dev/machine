## 2026-11-03 — The release tree (opt-in): root fetches, verifies and exports each deploy

Auto-apply: yes

**Nothing changes until you opt in.** With `deploy_release_tree: true` in the
inventory, the next site play installs `vps-release`, copies the read-only
deploy key to `/etc/vps-scaffold/deploy-key`, pins GitHub's host key and
writes `/etc/vps-scaffold/release.env`. The deploy after that exports the
verified commit into `/opt/deploy-releases/<commit>`, renames the old checkout
to `/opt/deploy-legacy` and makes `/opt/deploy` a link to the release. See
`docs/15-release-tree.md`.

**Before opting in:**

1. Every file the running stack reads from `/opt/deploy` must be tracked, and
   no container may write into `/opt/deploy`. The play checks this and lists
   any offending bind mount.
2. In restricted mode, set `deploy_repo_url` and `deploy_verify_signature:
   true` in the inventory; the play refuses the release tree without them,
   because root must not deploy whatever a URL read from the deploy account's
   checkout serves. In default mode, set `deploy_repo_url` if the checkout's
   `origin` is not the server repo's GitHub URL.
3. Move any hand-placed file out of `/opt/deploy` (into SOPS, a volume, or
   elsewhere): a release contains only what git tracks.
4. The read-only deploy key must exist at `/home/deploy/.ssh/github-deploy`
   (`deploy_release_key_source`); the play copies it to
   `/etc/vps-scaffold/deploy-key` for root's fetches.

**After the first release deploy:** `sudo vps-deploy --rollback` as admin
switches back to the previous release; `sudo vps-git log` reads root's
mirror; remove `/opt/deploy-legacy` once the server has deployed cleanly from
releases.
