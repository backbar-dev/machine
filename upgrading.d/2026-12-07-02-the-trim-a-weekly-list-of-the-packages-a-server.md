## 2026-12-07 — The trim: a weekly list of the packages a server does not need

Auto-apply: yes

A new role, `trim`, lists every installed package that is absent from
Canonical's signed Ubuntu 24.04 minimal cloud image manifest and that no part
of the scaffold needs, together with snapd, the LXD helpers, pollinate and
apport. It keeps the scaffold's own packages and everything they depend on,
required, important and boot packages, `needrestart`, the Ubuntu Pro client
and a small debugging toolbox. The basis is CIS Ubuntu 24.04 section 2 and
NIST SP 800-53 CM-7 (docs/08, "Least functionality: the trim").

On a running server the role only reports: it writes the list to
`/var/lib/vps-notify/trim/report.txt` each week, and Monday's digest and the
evidence bundle carry it. Nothing is removed until the inventory sets
`trim_apply: true` for that server. `provision.sh` and `restore.sh` apply the
trim to a new server directly.

**Operator actions.** None beyond the site play. The trim's manifests are on
`ansible/host-apply-needs-person.tsv`, so a server waits for a person before
it applies this change, and before any later change to the manifests; run
the site play (it only reports). After that play, read each server's list
with `sudo cat /var/lib/vps-notify/trim/report.txt` (docs/08 says what to look
for). To trim a server, set `trim_apply: true` for it in the inventory and run
the site play; an inventory change always waits for a person, so the nightly
apply never makes this change by itself.
