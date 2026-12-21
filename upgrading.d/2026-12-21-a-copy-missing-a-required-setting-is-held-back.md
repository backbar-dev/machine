## 2026-12-21 — A copy missing a required setting is held back before it starts

Auto-apply: yes

A copy's `backbar.yaml` can mark a setting as required with no default. Until
now a copy deployed without that setting started anyway: in a test on
19 December a print worker crash-looped six times while Compose reported
success, because nothing compared the declared settings with the settings
the copy received.

`vps-deploy-precheck` now reads each copy's `backbar.yaml` and holds the copy
back when a required setting with no default is not among the settings
Compose resolves for it. The running containers of that copy stay as they
are, the rest of the deploy goes ahead, and the alert names the copy and the
missing settings, for example:

> The deploy has held back press, because its required setting REPORT_FOOTER
> is not set in secrets/apps/press/.env.sops and has no default.

The check compares names only, and no value reaches the log, the alert or
`/var/lib/vps-deploy/prechecks.jsonl`. A setting set to an empty value
counts as set. Both deploy engines run it, through the same helper, on a
deploy and on a rollback.

The host change applies by itself. If a copy is held back after this
update, set the named setting with
`printf '%s' "$VALUE" | bash scripts/set-app-secret.sh <copy> <NAME>` and
push a new commit.
