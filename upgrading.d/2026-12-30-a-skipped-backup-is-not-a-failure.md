## 2026-12-30 — A skipped backup is not a failed check

Auto-apply: yes

- The hourly backup skips an hour when another long job, such as a host apply,
  holds the lock for longer than 25 minutes. `vps-conformance` reported that as a
  failure. It now passes, with a note that the last run was skipped. A backup that
  has not succeeded for 3 hours still sends an alert.
- Monitor names the Machine release that the server applied. Before, a server
  without the two-signature rule never had the name. The server reads the list of
  releases from GitHub after a host apply and once a day.

**Operator actions.** None.
