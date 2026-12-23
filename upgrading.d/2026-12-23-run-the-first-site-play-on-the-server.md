## 2026-12-23 — A new server runs its own first site play

Auto-apply: yes

`provision.sh` now has a new server run its first site play itself, from the
commit on `main` that root fetched and verified. The operator's computer may
sleep or disconnect while the play runs (docs/12, "The first site play").

An existing server needs nothing. It gets the new `vps-host-apply` commands,
which refuse to start a first play on a server where a site play has finished.
The conditions under which the nightly run applies a change are the same, and
it now also waits while a first play has not finished. The access guard treats
a firewall that was off before a play as one that admitted SSH, so it reverts a
play that turns the firewall on without its SSH rule. needrestart, which
restarts services after a package upgrade, now leaves a running
`vps-host-apply` alone. The first two files enforce the
deploy boundary, so a server applies them by itself only from an official
release.

A new server's repository must carry `ansible/inventory.yml`, because the
server reads its settings from there. `restore.sh` has not changed.
