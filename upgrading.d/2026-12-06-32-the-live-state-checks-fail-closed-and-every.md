## 2026-12-06 — The live-state checks fail closed, and every server disables SSH forwarding

Auto-apply: yes

An outside review and the second rebuild drill found places where the
live-state checks could pass without having checked anything. They now fail
closed:

- **Audit rules** are compared rule by rule (`auditctl -l` against
  `/etc/audit/audit.rules`, both normalised), not by count.
- **A missing `auditctl`** fails, unless the server's policy switches auditd
  off. baseline-hardening now writes that policy, from the inventory, to
  `/etc/vps-scaffold/host-policy.env`. A server without the CIS Level 2 audit
  rules is held to the base set and told so, rather than failed for not being
  locked; one production instance was the case.
- **A sysctl the kernel does not show, or that cannot be read,** is reported
  as unverified and fails.
- **The embedded Python** in the sysctl and audit checks must exit cleanly and
  give a result that parses, or the check fails.
- **`sshd -T`** is checked again for deploy and admin (`-C user=…`), so a
  `Match` block cannot relax the policy for them, and `make cis-scan` checks
  on its VM that SSH offers no password method and refuses root.

A fresh server from one budget provider carries `/etc/ssh/sshd_config.d/99-ctrl.conf`
(`PermitRootLogin yes`, `PasswordAuthentication yes`) from the provider's
installer, and cloud-init's `50-cloud-init.conf`. devsec's `sshd_config` has no
`Include`, so neither is read, but either would open root or password logins
the moment one returned, and ComplianceAsCode's root-login rule fails on them
(found on the test server, 2026-12-06). baseline-hardening now removes any
drop-in that would allow root or password logins, and the live-state check
reports one.

`DisableForwarding yes` used to follow `baseline_cis_l2_audit_rules`, so a
server without the Level 2 audit rules showed `disableforwarding no` and
allowed stream-local forwarding. Every server now gets it. Nothing in the
scaffold uses SSH forwarding: site plays and the deploy wrapper run commands,
and the deploy key pulls from GitHub outbound.

**Operator actions.** Run the site play with a second SSH session open, then
run the smoke test and check its live-state section. A check that now fails
names what it could not verify.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
