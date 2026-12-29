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
- So does any change to `deploy_user`, `deploy_admin_user`,
  `baseline_host_sysctls`, `baseline_aide_rule_overrides` or
  `firewall_ufw_drop_default_lines`, and `deploy_auto_update` turned off.
- So does a change to one of the other settings listed in
  `docs/12-applying-scaffold-updates.md`, such as those of sshd, unless it
  tightens the setting.
- `notify_panic_guard_reboot_secs` is a whole number of at least 1.
- An entry of a list is a single line too. An entry that is written over several
  lines, such as two signers in one entry of `deploy_allowed_signers`, stops the
  play. Write each as an entry of its own.
- The name of an account begins with a small letter. An entry of
  `baseline_aide_rule_overrides` begins with a path, with `!` or `=` before it
  where needed. An entry of `baseline_aide_exclude_paths` begins with a path too.
  An entry of
  `firewall_ufw_drop_default_lines` names one of the two rules files of ufw.
- `oshardening_tmp_tmpfs_size` and `oshardening_var_tmp_tmpfs_size` are a whole
  number above 0 with `k`, `m` or `g`, or a percentage, such as `512m` or `25%`.
- `host_apply_release_wait_days` can be lowered from any value only by a play that
  succeeds. A lower value from a play that failed does not count.
- A host that is in no group now has the values of the group `ungrouped` when the
  server judges a change to its inventory, as it has in Ansible.

**Operator actions.** Look for entries written over several lines in
`ansible/inventory.yml`, and write each as an entry of its own. Read
`docs/12-applying-scaffold-updates.md`, "Changes to the deploy boundary", and run
`sudo vps-host-apply --notes-done` on the server.
