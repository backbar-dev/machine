# The Ansible collections

These are six Ansible collections, unmodified: each file is byte for byte the
archive that [Ansible Galaxy](https://galaxy.ansible.com) publishes for that
version. They are kept here so that a server, an operator's computer and CI can
install them without asking Galaxy. `SHA256SUMS` holds their checksums, and
every install checks them first.

| Collection | Source | Licences |
|---|---|---|
| `ansible.posix` | [ansible-collections/ansible.posix](https://github.com/ansible-collections/ansible.posix) | GPL-3.0-or-later; some shared code has another licence, stated in the file |
| `community.crypto` | [ansible-collections/community.crypto](https://github.com/ansible-collections/community.crypto) | GPL-3.0-or-later, Apache-2.0, BSD-2-Clause, BSD-3-Clause, PSF-2.0 |
| `community.general` | [ansible-collections/community.general](https://github.com/ansible-collections/community.general) | GPL-3.0-or-later, BSD-2-Clause, MIT |
| `devsec.hardening` | [dev-sec/ansible-collection-hardening](https://github.com/dev-sec/ansible-collection-hardening) | Apache-2.0 |
| `community.docker` (Molecule only) | [ansible-collections/community.docker](https://github.com/ansible-collections/community.docker) | GPL-3.0-or-later, Apache-2.0 |
| `community.library_inventory_filtering_v1` (Molecule only) | [ansible-collections/community.library_inventory_filtering](https://github.com/ansible-collections/community.library_inventory_filtering) | GPL-3.0-or-later |

Each archive holds its source and the licence texts that its authors include.
Those licences apply to it, not the licence of this repository. A server installs the first four.

To move a pin, see docs/12, "Moving an Ansible collection".
