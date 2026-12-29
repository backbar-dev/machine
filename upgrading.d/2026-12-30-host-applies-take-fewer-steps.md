## 2026-12-30 — A server applies its host layer with fewer steps

Auto-apply: yes

- When a server applies its own host layer, Ansible now sends each task to
  Python directly instead of writing it to a file first. The tasks and their
  results stay the same.

**Operator actions.** None.
