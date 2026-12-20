## 2026-12-20 — Retry only complete alerts

Auto-apply: yes

The retry timer could pick up an empty file while `vps-notify` was still
writing an alert. It now sees the file once the write succeeds. The fallback
notice reports the outage without promising delivery when the disk is full.

**Operator actions.** None.
