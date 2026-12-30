## 2026-12-30 — The weekly digest counts fail2ban's bans

Auto-apply: yes

- The weekly digest looked for fail2ban's bans in the systemd journal, where
  Ubuntu's fail2ban does not write them, and always reported 0. It now counts
  the SSH bans in fail2ban's own log.

**Operator actions.** None.
