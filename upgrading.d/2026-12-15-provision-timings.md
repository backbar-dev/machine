## 2026-12-15 — Ansible plays report how long each task took

Auto-apply: yes

The Ansible configuration now enables the `ansible.posix.profile_tasks`
callback, so every play ends with a list of its slowest tasks and their
times. Nothing a play does has changed; the list is extra output only, and
`ansible.posix` is already a required collection.
