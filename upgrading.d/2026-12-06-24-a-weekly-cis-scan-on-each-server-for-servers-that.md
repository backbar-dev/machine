## 2026-12-06 — A weekly CIS scan on each server, for servers that switch it on

Auto-apply: yes

A server can now scan itself each week with the pinned CIS content and
compare every rule with `ansible/cis/expected-results.tsv`. Monday's digest
carries the result, and a rule that newly fails raises one ntfy alert
(docs/06, "The weekly scan on a server"). It is off by default
(`notify_cis_scan_enabled: false`), because a scan holds about 300 MiB for half
a minute. The ComplianceAsCode pin now lives in `ansible/cis/content.yml`,
which every scan reads.

**Operator actions.** None until a server switches the scan on. To switch it
on for a 2 GB server, set `notify_cis_scan_enabled: true` for it in the
inventory and run the site play; the first result arrives after the next
Sunday's scan, or at once with `sudo systemctl start vps-cis-scan.service`.
