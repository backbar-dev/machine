## 2026-12-15 — Tasks run on the laptop use an absolute temporary directory

Auto-apply: no — run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

The backup role's two tasks that read the server repo on the laptop, and the
audit playbooks' report-directory tasks, now set `ansible_remote_tmp` to an
absolute path in the operator's home. On a Mac the tasks had expanded
`~/.ansible/tmp` for root and failed with "Failed to create temporary
directory". The deploy-user role's refusal of a string-valued
`deploy_allowed_signers` now shows a correct example line. Nothing on the
server changes.
