## 2026-12-15 — Tasks run on the laptop use an absolute temporary directory

Auto-apply: yes

The backup role's two tasks that read the server repo on the laptop, and the
audit playbooks' report-directory tasks, now set `ansible_remote_tmp` to an
absolute path in the operator's home. On a Mac the tasks had expanded
`~/.ansible/tmp` for root and failed with "Failed to create temporary
directory". `setup.sh signing` and docs/03 now show `deploy_allowed_signers`
as a list without outer quotes, which an INI inventory had read as a string.
Nothing on the server changes.
