## 2026-12-23 — A lost connection does not fail the host play

Auto-apply: yes

The host play now tries a download up to three times when the connection
fails: GitHub's signing key for merges, Docker's apt key, the deploy engine's
fallback copy, the monitor collector and the content of the weekly CIS scan.
Until now one lost connection stopped the play. A file that arrives is still
judged once, so a wrong checksum or fingerprint fails as before.
