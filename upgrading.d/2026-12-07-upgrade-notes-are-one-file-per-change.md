## 2026-12-07 — Upgrade notes are one file per change

Auto-apply: yes

The upgrade notes have moved from `UPGRADING.md` into `upgrading.d/`, one
file per note, so that pull requests adding notes no longer conflict with one
another. Every note keeps its heading and its text unchanged. `vps-host-apply`
reads the same notes in the same order and reaches the same decision as
before, and a server does not ask again about notes it has already applied.
`UPGRADING.md` keeps the instructions for upgrading.

A server repo needs no change. To read the notes for a range, run
`python3 scaffold/scripts/upgrading-notes.py show --since <date> scaffold`.
A pull request that adds a note writes a new file,
`upgrading.d/<YYYY-MM-DD>-<slug>.md`, and CI refuses a dated entry added to
`UPGRADING.md`.
