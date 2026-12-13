## 2026-12-06 — The audit ruleset loads in full on any architecture, and three gaps a fresh build exposed

Auto-apply: no — run the site play, reboot in the patch window so the full audit ruleset loads, then check that `sudo auditctl -s` shows `enabled 2`

`make cis-scan` and the new live-state checks found four defects on a fresh
server:

- **The CIS audit rules stopped loading part-way.** `privileged.rules` names
  `/usr/bin/chacl` and `/usr/bin/setfacl`, from the `acl` package, which
  Canonical's server image does not install. auditctl stops at a rule whose
  file is missing, so every later rule, including the final `-e 2` that
  locks the set, never loaded. baseline-hardening now installs `acl`. A
  server built from Canonical's image may be in this state today; the
  smoke test's "Live state" section shows it as a failed audit check.
- **On a non-x86 server the rules named syscalls that do not exist** (`open`,
  `creat`, `chmod` and others on arm64), with the same effect. Each rules file
  is now filtered through the host's own syscall tables and drops rules for
  binaries the host lacks; on x86_64 the files are written unchanged.
- **The crash record (ramoops) hung an arm64 server at boot,** because
  `memmap=` is an x86 kernel parameter. It now stays off on other
  architectures, with a message saying so.
- **AIDE's first-run logs were left at 0644,** so a new server failed the CIS
  check on `/var/log` permissions until its next play. They are now 0640.

**Operator actions.** Run the site play. The audit rules are locked at
boot, so the full set loads only after the next reboot: let the patch window
reboot the server, or reboot it yourself at a quiet time. Then run
`sudo auditctl -s` and check that it shows `enabled 2`, and that
`sudo auditctl -l | wc -l` matches `sudo grep -c '^-[aw] ' /etc/audit/audit.rules`.
