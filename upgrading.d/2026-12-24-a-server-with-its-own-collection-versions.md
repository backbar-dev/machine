## 2026-12-24 — A server that sets its own collection versions

Auto-apply: yes

Since 23 December 2026 a server installs the Ansible collections from the
archives in `scaffold/ansible/roles/host-apply/files/collections`. A server that
sets its own `host_apply_collections` with another version therefore needs that
version's archive in the same folder. Commit the archive there, in the copy of
Machine that the server uses, or remove the setting. Until then the play stops
and says which archive is missing. Other servers have nothing to do.
