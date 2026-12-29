## 2026-12-29 — Monitor can show packages, updates and what each check found

Auto-apply: yes

- Servers that run Monitor's collector get monitor-collector 0.6.1, from 0.4.1. A
  release that failed and was rolled back is now shown as rolled back. The older
  version could show it as live.
- `monitor_collector_publish_details: true` lets Monitor show what the server is
  made of and how it is kept up to date: the operating system and every
  installed package, each update with its packages and who made it, each app's
  change of image, the scheduled jobs and failed services, the known
  vulnerabilities in the running images, and the words of each check. Every
  container has a row, with its health as Docker last reported it. It is false by
  default.
- Anyone who can open Monitor can then read this. The collector publishes no
  secret, address, account name or log line.
- Six existing jobs write a record for the collector when they end
  (`vps-monitor-record`, in `/var/lib/backbar-monitor/host-records`). There is no
  new timer. The weekly conformance check also runs the live-state checks.
- The daily check for waiting security updates notes when apt last fetched every
  package list, so Monitor never shows an old answer as a new one.
- Setting it back to false, or switching the collector off, removes the records
  and what writes them.

**Operator actions.** None. To use it, set `monitor_collector_publish_details: true`
in the inventory. A server whose inventory sets `monitor_collector_version` itself
needs 0.6.1 or later there. For the CIS
benchmark's results, also set `notify_cis_scan_enabled: true`; the weekly scan
holds about 300 MB of memory for half a minute.
