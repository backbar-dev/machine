## 2026-12-22 — Report the decisions in the selected release

Auto-apply: no — review the decision report change, then run `sudo vps-host-apply --notes-done`

The host writes `/var/lib/vps-deploy/decision-report.json` when it records
the running containers. Administrators can compare each app’s requested
image and grants with that observation. A held app may still run its
earlier image. The existing version manifest stays separate.
