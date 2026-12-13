## 2026-12-07 — A fresh server's bootstrap no longer bans its operator

Auto-apply: yes

The common role installed fail2ban before it wrote the SSH jail. apt starts
fail2ban as it installs it, and the stock jail reads the last ten minutes of
the journal when it starts, so the failed sign-ins from before the server had
its keys, which come from the operator's own address, banned the operator in
the middle of the bootstrap. Port 22 then refused the play. This stopped the
a server rebuild drill on 2026-12-06 and a fresh build of the test server on
2026-12-07.

The role now writes the SSH jail before it installs any package. The jail
ignores loopback, the address the play connects from (read from
`SSH_CLIENT`; empty when the play runs on the box itself) and the new
`common_fail2ban_ignoreip` list. fail2ban 1.0.2 cannot be told to skip the
journal it reads at start, so ignoring the operator's address is what keeps
those earlier failures from banning them. The address is the play's own, so
a later play from another address replaces it. CI checks that the jail comes
before the package install (`scripts/check-scaffold-invariants.py`), and
Molecule reads the ignore list back.
