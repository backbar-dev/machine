## 2026-12-08 — The dry run no longer fails on a unit the play is about to install

Auto-apply: yes

The host apply runs the site play with --check before the real run. A dry run
writes no unit file, so on the first run after a role gained a timer or a
service, the task that enables it failed with "Could not find the requested
service", and the real run never began. The monitor collector's timer stopped
the apply on a new server this way. Every task that enables or starts a unit
its own role installs now forgives that one message in a dry run only, so a
unit that is already installed still reports drift and a real run still fails
on a genuinely missing unit. The invariant check for dry-run traps now fails
on any such task that carries no guard. No operator action is needed.
