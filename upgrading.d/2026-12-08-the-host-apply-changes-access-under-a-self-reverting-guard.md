## 2026-12-08 — The host apply changes access under a self-reverting guard

Auto-apply: yes

A server no longer waits for a person to apply a change to SSH, sudo, the
deploy and admin accounts, the firewall's SSH rule or Docker. The real run of
`vps-host-apply` is now made under `vps-access-guard` (docs/12, "The access
guard"). Before the run, the guard snapshots those settings and the
`authorized_keys` of both accounts, and arms a transient revert timer that
survives the apply, its play and a reboot. After the run it proves access from
the box itself: fresh SSH logins as admin and deploy with a root-only probe
key that can run only `id -un`, `sudo -n true` for admin, the deploy wrapper's
restricted sudo, the firewall's rules for the SSH port, 80 and 443, and Caddy.

A revert restores reachability and never authority. Only the access checks
(SSH, keys, admin's sudo, the firewall's SSH rule) can trigger one, and it
puts back only what the failed check needs; a failing Docker, Caddy, web-port
or deploy-sudo check sends an alert and nothing is undone. A failed apply
sends an urgent "Host apply reverted to protect access" alert, and records the
failure where `vps-conformance` (an "access guard" row) and the version
manifest (`machine.access_guard`) report it. A reboot while armed restores
what is unusable before SSH, the firewall and Docker start.

sshd reads the probe key from a root-owned file under
`/etc/ssh/vps-guard-probe/`, through an `AuthorizedKeysFile` line the
ssh-hardening role adds, so the guard never writes into a home directory.

`ansible/host-apply-needs-person.tsv` is now empty. A note still says `no`
for a decision or a prerequisite only a person can supply, and for a change
whose failure the guard cannot see: PAM password logins, ufw's `before.rules`
and the Docker chains (the notes of 2026-12-06 on PAM faillock and ufw, and
the PAM normalisation of 2026-12-08, say `no` again). An inventory change that
adds access (a new or changed key, a declared exception, a safety setting
turned off) waits for a person, and so does a change to a file that sets who
may sudo; a reduction or any other inventory change applies by itself.
`--notes-done` remains the override and runs under the guard too.

A change to `ansible/inventory.yml` or `secrets/host/` alone, with the scaffold
unchanged, used to be ignored: the apply exited quietly because the scaffold
was already applied. It now plans a play (it compares the server repo commit
the last play recorded with the deployed one).

**Operator actions.** None for the guard itself. This change touches files
that enforce the deploy boundary, so the first apply that brings it in waits
for a person: read the diff, then run `sudo vps-host-apply --notes-done`. A
site play run from a laptop is not under the guard; keep a second session open
for it.
