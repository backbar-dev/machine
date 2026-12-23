## 2026-12-20 — Install the pinned Ansible wheel from a local copy

Auto-apply: no — review the host update and run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

The server still downloads the core wheel from PyPI by default. You can now
supply it from a local copy, and the server checks it against the same checksum.
Machine carries the four collection archives itself (see the note of 23 December
2026).

**Operator actions.** To use a local copy, place the wheel on the server and set
`host_apply_ansible_core_artifacts` to its directory as a file URL such as
`file:///media/ansible`. The Python packages still come from Ubuntu.
