## 2026-12-08 — The dry run no longer fails on a directory, file or unit the same play creates

Auto-apply: yes

The on-box apply runs the site play with `--check` before the real run, and
a dry run creates nothing. Several tasks needed a directory, file, account or
package that an earlier task of the same role creates, so the dry run failed
the first time a role gained one (the age download on one production
server). Those tasks now skip, or forgive the one missing-path message, only
in a dry run, and they behave as before in the real run. CI now runs the site
play with `--check` against a freshly built server, and
`scripts/check-dry-run-traps.py` refuses a task that needs what an earlier
task of its role creates. No operator action is needed.
