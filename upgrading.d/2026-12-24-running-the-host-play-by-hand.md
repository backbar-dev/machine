## 2026-12-24 — A host play run by hand says what it waits for, and /tmp is mounted once

Auto-apply: yes

- `sudo vps-host-apply --notes-done` now names the job that it waits for, and
  the command that follows the play. When the wait of 30 minutes runs out, it
  says that nothing was applied and ends with exit code 75. The command still
  counts for the deployed release, so the server applies the change in the next
  maintenance window. Until now the exit code was 0 and the command no longer
  counted.
- Every host play mounted a new, empty `/tmp` over the old one, so files in
  `/tmp` were no longer visible to programs that started later. The play now
  mounts `/tmp` once, and remounts it in place when an option is missing. A
  server can still hold several mounts on `/tmp` from earlier plays. The next
  restart clears them.
