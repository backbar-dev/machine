## 2026-12-30 — The files for the weekly CIS scan are downloaded to disk

Auto-apply: yes

- With `notify_cis_scan_enabled: true`, the server downloads about 200 MB of scan
  content. The download now goes to `/var/cache/openscap` instead of `/run`, which
  is in memory and too small for it on a small server. Before, the dry run
  stopped with "No space left on device" and nothing was applied.
- The first dry run no longer downloads the content.

**Operator actions.** None.
