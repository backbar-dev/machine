## 2026-12-06 — Fourteen small CIS v2.0.0 settings, and a minimum password age of one day

Auto-apply: no — run the site play, reboot in the patch window so the added audit rules load, then check that `sudo auditctl -s` shows `enabled 2`

CIS Ubuntu 24.04 v2.0.0 asks for settings that v1.0.0 did not. Each is small,
and most state what the server already does:

- kernel modules `firewire-core`, `atm` and `can` are disabled (1.1.1.9,
  3.2.1, 3.2.2);
- `kernel.dmesg_restrict = 1` and `net.ipv6.conf.default.forwarding = 0` are
  written to a sysctl file (1.5.5, 3.3.2.2), and
  `kernel.apparmor_restrict_unprivileged_unconfined = 1` stops an unconfined
  process creating an unprivileged user namespace (1.3.1.4); Docker and its
  containers are unaffected;
- systemd-coredump keeps nothing (`ProcessSizeMax=0`, `Storage=none` in
  `/etc/systemd/coredump.conf.d/60-coredump.conf`; 1.5.11, 1.5.12);
- `/etc/cron.yearly` is root-only (2.4.1.7);
- journald states `Storage=persistent` and `Compress=yes` (6.1.1.1.6,
  6.1.1.1.7), which is what it already did;
- `rsyslog-gnutls` is installed (6.1.2.8), unused, because nothing forwards
  through rsyslog;
- the audit rules watch `/etc/hostname` and record `renameat2` with the other
  deletions (6.2.3.7, 6.2.3.22).

The owner also set the minimum password age to one day (`PASS_MIN_DAYS 1`;
v1.0.0 `accounts_minimum_age_login_defs`, v2.0.0 5.4.1.2), which closes the
last open rule. Every account signs in with a key and has no password, so
nothing changes for deploy or admin. devsec's template no longer writes the
line, so the os-hardening role adds it after the template, and a site play
reports two changes to `/etc/login.defs` that leave it as it was.

**Operator actions.** Run the site play. The audit rules are locked at
boot, so the two new rules load after the next reboot: let the patch window
reboot the server, or reboot it yourself at a quiet time. Then run
`sudo auditctl -s` and check that it shows `enabled 2`.
