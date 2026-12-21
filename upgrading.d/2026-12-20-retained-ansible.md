## 2026-12-20 — Install the pinned Ansible wheel from a local copy

Auto-apply: no — review the host update and run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

The server still downloads Ansible from the same locations by default.
You can now supply the core wheel alongside the four collection archives.
The server checks each file against the same checksum.

**Operator actions.** To use local copies, place
the five files on the server and set both `host_apply_ansible_core_artifacts`
and `host_apply_galaxy_artifacts` to their directory as a file URL such as
`file:///media/ansible`. The Python packages still come from Ubuntu.
