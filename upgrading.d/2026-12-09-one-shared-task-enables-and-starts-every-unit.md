## 2026-12-09 — One shared task enables and starts every unit

Auto-apply: yes

Every role now enables, starts and restarts a systemd unit through one shared
task, `ansible/roles/systemd-unit/tasks/main.yml`, in place of the 33 copies
of a block that forgave the error "Could not find the requested service" in a
dry run. In a dry run (`--check`) the shared task looks for the unit's file in
systemd's directories and skips the unit when no file is there yet, because a
dry run installs nothing. It no longer reads the text of an error. A real
apply passes each unit to the systemd module with the same arguments as
before, and every
failure other than a missing unit file fails a dry run as it always did.

A unit that a dry run used to report as failed for another reason, such as a
packaged service on a server where the package is not installed yet, is now
skipped in the dry run, and the real apply installs and starts it.

The Docker role's package install also waits in a dry run for the repository
task that adds Docker's apt source, so a dry run on a server without Docker
no longer fails there.

**Operator actions.** None. The dry run that the host apply makes before each
real run needs nothing from the operator.
