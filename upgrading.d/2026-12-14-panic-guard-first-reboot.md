## 2026-12-14 — The panic guard records the first reboot after it is installed

Auto-apply: yes

The panic guard's service runs at boot, and stopping it is what records an
orderly shutdown. In the boot the guard was installed in, the service had not
run, so the first deliberate reboot of a new server was counted as a crash:
the guard disarmed itself for `PANIC_GUARD_STABLE_MIN` minutes, sent a high
"Auto-reboot disarmed" alert and wrote an unclean boot to the interventions
ledger. The notify role now runs `vps-panic-guard adopt`, which starts the
service in that boot without judging the boot before it. On a server whose
service has already run since its last boot, `adopt` does nothing.

The post-provision smoke test now reports a guard that is disarmed inside its
re-arm window as a warning that gives the re-arm time, and fails only once
that time has passed.
