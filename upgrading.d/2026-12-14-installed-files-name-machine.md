## 2026-12-14 — Installed files name Machine

Auto-apply: yes

The comments at the top of the files that the common and docker roles
install (the systemd slices, the swap unit, the zram settings, the PackageKit
setting and the image prune script) now name Machine in place of the legacy
repository name. Only comments change; no setting does.
