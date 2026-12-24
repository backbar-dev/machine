## 2026-12-24 — Names and settings are read as bytes

The backup reads the names and paths in its settings as bytes, and
`vps-disk-watch` measures a volume at any mount point. The notify role
installs the helpers before the watcher that uses them.

**Operator actions.** Re-run `site-quick.yml` to install the new scripts.

Auto-apply: yes
