## 2026-12-15 — Ansible plays report how long each task took

Auto-apply: yes

The Ansible configuration now enables the `ansible.posix.profile_tasks`
callback. Each `TASK [...]` header is followed by a timestamp line, and a
`TASKS RECAP` block after the `PLAY RECAP` lists the slowest tasks with their
times, so every play prints more than before. Nothing a play does has
changed; the extra lines are output only, and `ansible.posix` is already a
required collection.
