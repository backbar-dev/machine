## 2026-12-08 — The deploy boundary checks every commit, the scaffold's source and each service's privilege

Auto-apply: yes

The stack gate starts in warn mode, which refuses nothing, so nothing here
needs a person before it is applied. A server whose
services the gate would refuse (as in two reviewed setups) keeps
deploying and receives one ntfy alert, which names each service and the exact
`deploy_stack_exceptions` entry that would excuse it, until those exceptions
are committed to the inventory. The gate refuses only once a later signed
release sets `deploy_stack_gate: enforce`.

The release tree and the host apply close five places where the deploy
engine's authority was wider than intended:

- `vps-release` verifies the signature of every commit from the last
  verified commit to the new tip, not only the tip. A server's first deploy
  trusts its tip and records it; a baseline the mirror cannot place stops the
  run until `sudo vps-release trust <commit>` names one.
- `vps-release` takes the scaffold only from Machine's canonical URL, and only
  at a commit that is an ancestor of Machine's `main`. A drill box may use
  any branch of that repository.
- The stack gate looks for `privileged: true`, capabilities outside a short
  allow-list, `devices`, a root `user`, an unconfined seccomp or AppArmor
  profile, and a missing `cap_drop: [ALL]`, from root-owned files. In warn
  mode (`deploy_stack_gate: warn`, the default) it alerts and the deploy goes
  ahead; in enforce mode it refuses the deploy. A service that must do one of
  these is named in the inventory's `deploy_stack_exceptions`, keyed by the
  container name and the image's repository
  (`"deploy-jw_redis-1@redis": [non_root]`), with its reason, so a renamed or
  re-imaged service does not inherit it. Servers with services that lack a
  `user:` and whose image runs as root (the official Postgres and Redis
  images, for example) need `non_root` excepted for them. A volume-owner init
  container is recognised by the shape the renderers write, never by its
  label.
- Server repos must merge by squash. Because every commit in the range is
  verified, an ordinary merge commit that carries an unsigned commit is
  refused. Renovate's automerge workflow already squashes in the five server
  repos.
- Root's Python no longer writes `__pycache__` into releases, so
  `vps-release verify` passes after a deploy.
- `vps-host-apply` decides whether a person is needed with the rules of the
  scaffold last applied, and always asks a person when a trust-enforcing file
  (`vps-release`, the stack gate, `vps-deploy.j2`, the signature and sudoers
  templates, `vps-host-apply` itself) changes.
