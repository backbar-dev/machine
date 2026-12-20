## 2026-12-19 — Retry temporary connection failures for SOPS, age and restic

Auto-apply: no — Review the download tasks in the deploy-user and backup roles before the scaffold update. After deployment, run `sudo vps-host-apply --notes-done`.

Machine can try twice more if a connection fails to open or the publisher
returns a temporary error. An incomplete file or a failed checksum stops
installation. The pins and sources stay the same.
