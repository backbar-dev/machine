## 2026-12-06 — A static message of the day, and the console login no longer runs update-motd

Auto-apply: yes

CIS v2.0.0 forbids a message of the day that names the operating system
(1.6.1, 1.6.4, 1.6.9). Ubuntu's dynamic motd does: the scripts in
`/etc/update-motd.d` print the release at every console login. The server's
motd is now the same warning as the SSH banner, in a static `/etc/motd`
(root, 0644). In `/etc/pam.d/login`, the two `pam_motd` lines become one,
`session optional pam_motd.so motd=/etc/motd noupdate`, which shows that file
and runs no scripts; the scripts that name the OS are removed. SSH logins
already showed no motd (devsec removes `pam_motd` from `/etc/pam.d/sshd`), so
nothing changes there, and no other PAM line is touched: the auth, account
and password stacks, faillock among them, are as they were.

The operator no longer sees pending updates or "restart required" at a
console login. Both already reach ntfy.

`make cis-scan` now also signs in over SSH as admin and as deploy with the
run's own keys and runs their sudo, opens and closes a console login session
and checks `su` with pamtester, and checks the motd.

**Operator actions.** Run the site play with a second SSH session open. Then
open a new SSH session, run `sudo -n true` as admin, and run the smoke test,
whose live-state section now includes the motd check.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
