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
`vps-host-apply` and the site-play lock alone. Automatic deploys wait while a
first play has not finished. An existing server has no record of a first play,
and deploys as before, because a site play has recorded there what it applied.
While a server has the record of a first play, a site play limited with
`--tags` or `--skip-tags` no longer records its commit as applied. Several of
these files enforce the deploy boundary, so a server applies them by itself
only from an official release.

Each preparation of a new server restarts sshd and checks the running service.
`sudo vps-access-guard check --sign-in` runs that check on any server, and the
smoke test now includes it. It authorises its key for admin only, and it needs
`AllowUsers` in sshd's configuration and a journal that can be read. Every check
of the guard now fails if its key is still authorised at the end, and the next
boot removes a key that a killed check left.

A new server's repository must carry `ansible/inventory.yml`, because the
server reads its settings from there. `restore.sh` has not changed.
