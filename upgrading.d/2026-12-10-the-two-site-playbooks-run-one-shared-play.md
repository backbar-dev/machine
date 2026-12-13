## 2026-12-10 — The two site playbooks run one shared play

Auto-apply: yes

`site-quick.yml` and `site-first-run.yml` each carried the same play. The play
now lives in `ansible/site-common.yml`, and each playbook imports it with its
own play name, `common_run_safe_upgrade` and `baseline_initialize_aide_database`.
The tasks, their tags and their order are unchanged. No operator action is
needed.
