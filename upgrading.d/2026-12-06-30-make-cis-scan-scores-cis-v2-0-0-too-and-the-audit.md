## 2026-12-06 — make cis-scan scores CIS v2.0.0 too, and the audit rules use the benchmark's keys

Auto-apply: no — run the site play, reboot in the patch window so the renamed audit keys load, then check that `sudo auditctl -s` shows `enabled 2`

`make cis-scan` now scores its VM a second time, against CIS Ubuntu 24.04
v2.0.0, with Ansible Lockdown's audit run by syver, and compares the result
with `ansible/cis/expected-results-v2.tsv` (docs/06, "The CIS v2.0.0
scorer"). The audit is pinned by commit and syver by version and SHA-256 in
`ansible/cis/content.yml`, and the release signature is checked when gpg is
installed. The audit runs only on `make cis-scan` VMs and on the drill box,
never on a production server; the weekly scan stays on OpenSCAP.

The audit rules now carry the keys the benchmark names (
`system-locale`, `identity`, `time-change`, `mounts`, `sudo_log_file`,
`kernel_modules`, `perm_chng`, `usermod`) in place of ComplianceAsCode's file
names. The rules themselves are unchanged, and ComplianceAsCode accepts any
key. `ausearch -k` takes the new names, and the audit-change alerts know both.
`/etc/login.defs` now carries `PASS_MIN_DAYS 1` with one space, which the
audit's pattern needs.

**Operator actions.** Run the site play. The rules are locked at boot, so
the new keys load after the next reboot: let the patch window reboot the
server, or reboot it yourself at a quiet time, then check that
`sudo auditctl -s` shows `enabled 2`.
