## 2026-12-10 — A pull request that changes a trust file needs an Auto-apply: no note

Auto-apply: no — this change touches scripts/upgrading-notes.py, one of the files that always ask a person before a server applies a change; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

The pull-request check in `scripts/upgrading-notes.py` now reads the `TRUST_FILES`
list from `vps-host-apply`, at the merge base and at the head, and fails a pull
request that changes any of those files unless it adds a note that says
`Auto-apply: no`. A note that says `Auto-apply: yes` in such a pull request also
fails. The check fails, rather than passing, when `vps-host-apply` is present but
its list cannot be read or is empty. It changes nothing on a server.

**Operator actions.**

1. Once the scaffold bump has deployed, sign in as the administrator (on a
   restricted-mode server, the `-admin` SSH alias) and run
   `sudo vps-host-apply --notes-done`. `--notes-done` stands for every note in the
   range, so first deal with any other note that says `Auto-apply: no`;
   `sudo vps-host-apply --status` names what the server is waiting for.
