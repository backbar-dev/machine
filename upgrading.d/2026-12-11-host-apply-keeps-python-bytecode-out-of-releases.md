## 2026-12-11 — Host apply keeps Python bytecode out of releases

Auto-apply: no — review the wrapper change, then run `sudo vps-host-apply --notes-done`.

`vps-host-apply` now passes `PYTHONDONTWRITEBYTECODE=1` explicitly to the
transient systemd units that run its check and real Ansible plays. Exporting
it in the parent wrapper did not pass it to those units, so loading a role's
Python filter plugin could add `__pycache__` files to the deployed release
and make a later source manifest check report a changed tree.

The host play installs the updated wrapper. Subsequent host applies prevent
these bytecode writes; this change does not remove files already written to
an existing release. After reviewing the wrapper change, run
`sudo vps-host-apply --notes-done` to install it under the existing access guard.
