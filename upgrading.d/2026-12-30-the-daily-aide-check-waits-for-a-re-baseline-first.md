## 2026-12-30 — The daily AIDE check waits for a re-baseline before it takes the lock

Auto-apply: yes

- When a re-baseline is due after a deploy or a package update, the daily AIDE
  check now waits for it first, and then takes the lock for heavy jobs. Before, the
  check held the lock that the re-baseline needed, ran after 30 minutes against
  the old baseline, and could report ordinary changes.
- The check still runs when the re-baseline takes longer than 30 minutes, and when
  a wait or the lock fails. A check that exceeds its start limit fails and sends the
  usual alert.

**Operator actions.** None.
