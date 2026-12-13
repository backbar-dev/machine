## 2026-11-04 — Documentation brought into line with restricted mode, SOPS and the release tree

Auto-apply: no — bring the compliance pack up to date with the templates

No code lands with this entry. The docs now describe the platform as it runs:
the rebuild and LTS runbooks say that `restore.sh` and `provision.sh` assume
default mode and a checkout, docs/04 and docs/07 say where a secret is changed
on a SOPS server (`sops` on the laptop, never `.env` on the box), docs/12
says that Renovate bumps the pointer, docs/11 freezes `deploy-trigger.service`
as well as the timer, and the compliance templates cite SOPS, TOTP-on and
restricted mode as the controls.

**Operator actions:**

1. `restore.sh` now stops when the recovered inventory sets
   `deploy_restricted_mode` or `deploy_release_tree`. For a rebuild, set both
   to `false` with `ansible_user=deploy`, complete the drill, then restore
   the settings and run `site-quick.yml` as `admin` (docs/09).
2. In each server repo's `compliance/` pack, re-read control-matrix rows 5,
   16, 24 to 27 and the incident-response recovery section against the
   updated templates, and bring the filled copies up to date.
