## 2026-12-07 — atop's and sysstat's logs at 0640, and units that start without the notify spool

Auto-apply: yes

atop starts a new log each day in `/var/log/atop` under systemd's default
umask, so the file was 0644. The /var/log normalisation runs earlier in the
play, so a new server's CIS scan failed `permissions_local_var_log` and v2
6.1.3.1 on that file alone, and an existing server would fail them each day
until its next play. The common role now gives `atop.service` a drop-in with
`UMask=0027`, and restarts atop once. sysstat's daily summary
(`/var/log/sysstat/sarDD`) had the same fault, because `/etc/sysstat/sysstat`
ships with `UMASK=0022`; the role sets it to 0027. The existing atop and
sysstat logs are set to 0640.
`/var/log/apt/history.log` is also 0644, as apt writes it; both benchmarks
exclude it, so it is left alone.

`vps-image-age.service` named `/var/spool/vps-notify` in `ReadWritePaths`.
That directory exists only once `vps-notify` has spooled an alert, and a
missing path stops the unit from starting (226/NAMESPACE), so on a server
that had never spooled, the image age check never ran. The entry now carries
the `-` prefix. `check-scaffold-invariants.py` refuses a `*Paths=` entry in
a role's unit that has no `-` prefix and that no role creates.

**Operator actions.** None. The host play applies both.
