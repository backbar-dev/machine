## 2026-12-01 — An alert when our own app images stop reaching the server

Auto-apply: yes

`vps-image-age` checks four times a day whether a newer build of any
first-party image (by registry namespace: `notify_image_age_namespaces`) has
waited more than `notify_image_age_hours` (6) without reaching the server,
and alerts through ntfy if so. Push to deploy brings a new image in about
fifteen minutes and Renovate's daily run catches the rest, so a late image
means the pipeline has stalled, as it did unnoticed from 10 November. The
sign-in gateway, pinned by hand after review, is excluded
(`notify_image_age_exclude`). It reads GHCR with the credentials docker
already uses.

**Operator actions:** re-run `site-quick.yml`. `sudo vps-image-age --dry-run`
prints the current state without alerting.
