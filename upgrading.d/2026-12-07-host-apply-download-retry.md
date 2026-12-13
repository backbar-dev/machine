## 2026-12-07 — The host apply's downloads wait longer and retry

Auto-apply: yes

The host-apply role downloads ansible-core and the pinned collections with
`get_url`, whose default timeout is 10 seconds, and tried once. Galaxy's
artefact store sometimes answers more slowly than that, and the role then
failed the site play (CI's Molecule run failed this way twice on
2026-12-07). Each download now waits up to 60 seconds and is tried up to
five times, 15 seconds apart. The checksums are unchanged, so nothing
different is installed. No action is needed.
