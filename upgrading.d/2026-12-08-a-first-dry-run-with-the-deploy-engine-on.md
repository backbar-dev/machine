## 2026-12-08 — A first dry run no longer fails on the deploy engine's staged file

Auto-apply: yes

On a server with `deploy_engine: deployd`, the first dry run (`--check`) of the
site play after the engine is turned on or its version changes failed, because
a dry run stages no engine and the checksum check and the install read the file
that was never written. Both now wait for the staged file in a dry run; a real
run checks and installs it as before.

`scripts/check-dry-run-traps.py` now also refuses an assert that reads a stat of
a file the same role writes, and a remote copy of such a file, unless a guard
names `ansible_check_mode`. No operator action is needed.

A server that failed with "/etc/vps-scaffold/github-web-flow.gpg carries , none
of which is in deploy_github_webflow_fingerprints" is on a scaffold older than
this month's dry-run fixes (#324) and needs only to update the scaffold.
