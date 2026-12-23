## 2026-12-23 — Servers install the Ansible collections without Galaxy

Auto-apply: yes

Machine now carries the archives of the four Ansible collections that a server
runs, so a new server, a rebuild and the nightly host apply no longer wait for
Ansible Galaxy. The versions and checksums are the same, and an installed set
stays in use, so nothing is installed again. `provision.sh` and `restore.sh` also
install missing collections from these archives. An archive that is missing or
does not match its checksum stops the install, and nothing is downloaded in its
place.

The setting `host_apply_galaxy_artifacts` is gone. A server that sets it can
remove the line. The wheel of `ansible-core` still comes from PyPI, or from the
address in `host_apply_ansible_core_artifacts`.
