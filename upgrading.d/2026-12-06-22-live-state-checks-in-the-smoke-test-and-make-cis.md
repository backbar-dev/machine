## 2026-12-06 — Live-state checks in the smoke test and make cis-scan

Auto-apply: yes

`scripts/cis/live-state.sh` checks what is in force on a server rather than
what its files say: the loaded audit rules against the rules on disk, with the
set locked; every sysctl against the running kernel; `sshd -T` against the
SSH policy; the PAM stack's shape, and that cron ran a job without a
credential failure; and AppArmor in enforce mode. The post-provision smoke
test now runs it, and `make cis-scan` runs it with a throwaway user that signs
in, locks and unlocks.

**Operator actions.** None on the servers. The next smoke test shows the new
"Live state" section; a failure there names what differs.
