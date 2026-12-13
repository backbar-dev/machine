## 2026-12-06 — The CIS scan evaluates every rule, and the tailoring names UFW as the firewall

Auto-apply: no — run the site play, reboot in the patch window so the added audit rules load, then check that `sudo auditctl -s` shows `enabled 2`

Eleven CIS rules reported `error` on every scan, and docs/08 blamed UFW and
the filesystem sweeps. The real cause was that oscap runs ComplianceAsCode's
SCE check scripts through a helper Ubuntu does not ship, from noexec `/tmp`.
The scaffold now installs its own helper (`/usr/local/bin/oscap-run-sce-script`),
for `audit-openscap.yml` and the weekly scan, and all eleven rules evaluate.
Three things follow from that:

- **Some setgid binaries had no audit rule.** `privileged.rules` lists an x86
  server's setuid and setgid binaries, and a server can carry others
  (`dotlockfile`, and `utempter` under another architecture's path).
  baseline-hardening now adds a rule for each binary the host has beyond the
  list. The audit rules are locked, so the new rules load at the next reboot.
- **The tailoring tells ComplianceAsCode that the firewall is UFW**
  (`var_network_filtering_service=ufw`, `ansible/cis/tailoring-values.tsv`).
  The 0.1.83 Level 2 profile assumes nftables, which is why the scan asked for
  UFW to be removed. `package_ufw_removed` and `service_nftables_enabled` are
  no longer exceptions. The firewall role masks `nftables.service`, which UFW
  never uses, so that no second ruleset can load beside UFW's. Three rules
  that describe a stand-alone nftables firewall remain excepted.
- **docs/08 was corrected.** It now states the host target as CIS Level 2
  (it said Level 1), says that servers apply host changes themselves in the
  nightly window, says that the container egress allowlist limits ports
  rather than destinations, and records the owner's acceptance of admin's
  passwordless sudo with its compensating controls. CI now fails when the
  level or benchmark version docs/08 states differs from the profile the scans
  use.

**Operator actions.** Run the site play. Then let the patch window reboot the
server, or reboot it yourself at a quiet time, and run `sudo auditctl -s` to
check that it shows `enabled 2`. A server with the weekly scan switched on
will report the eleven rules as differences until it runs this scaffold; after
that, a rule among them that fails is a real finding.
