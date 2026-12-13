## 2026-12-06 — restore.sh can drill an unmerged scaffold and stop before the first deploy

Auto-apply: yes

Four smaller fixes from rebuild drill 2, all on the laptop:

- `restore.sh --drill --scaffold <commit>` drills a scaffold commit that
  `main` does not pin yet, carrying the submodule pointer in the drill
  commit. The commit must be on a branch of the scaffold's origin.
- `restore.sh --stop-before-deploy` stops before the first deploy and
  reports the drill box's isolation.
- The re-key commit that `provision.sh` and `restore.sh` make is marked
  `[skip ci]`.
- The deploy key is made at the inventory's `deploy_release_key_source`
  rather than always at `~deploy/.ssh/github-deploy`, so a server such as
  a reference instance, whose key is `gh-deploy`, is rebuilt with the key its site play
  copies.

**Operator actions.** None.
