## 2026-12-30 — Each setting is written as one value

Auto-apply: no — approve, once for each server, the changed rules that decide when the server asks a person: a new image for the vulnerability scanner in `ansible/inventory.yml` now needs a person

- Inventory values are single lines, and each now reaches the file or the command
  that uses it as one value. A setting may hold spaces, quotes and other signs.
  Ordinary settings keep their meaning in every file, and the text changes only in
  its quotes.
- A play stops when a file has no way to hold a value as one value, such as a
  space in the name of a network interface. The message does not show the value.
- A new value for `vuln_scan_trivy_image` or `audit_vuln_trivy_image` in
  `ansible/inventory.yml` needs a person once.
- `host_apply_release_wait_days` can be lowered from any value only by a play that
  succeeds. A lower value from a play that failed does not count.
- A host that is in no group now has the values of the group `ungrouped` when the
  server judges a change to its inventory, as it has in Ansible.

**Operator actions.** Read `docs/12-applying-scaffold-updates.md`, "Changes to the
deploy boundary", and run `sudo vps-host-apply --notes-done` on the server.
