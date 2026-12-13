## 2026-12-06 — The pinned Ansible installs even where the system has the same version

Auto-apply: yes

The `host-apply` role installs the pinned ansible-core into a venv that can
see the system's Python packages. Where the system already had the same
ansible-core version, pip treated the wheel as installed and wrote no
`ansible-playbook` or `ansible-galaxy` into the venv, so the role failed at
the collection install. CI's Molecule test image gained ansible-core 2.21.7
on 2026-12-06 and failed this way. The role now passes `--ignore-installed`,
so the venv always gets its own copy. A server whose pin set is already
installed skips the step and sees no change.

**Operator actions.** None.
