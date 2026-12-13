## 2026-12-08 — The PAM stack is normalised before it is checked

Auto-apply: no — the access guard cannot see a PAM password or console login failing. Apply it from a laptop with a second SSH session open

The baseline-hardening role now puts `/etc/pam.d/common-auth` right before it
checks it. A second `pam_faillock.so authfail` line, left behind by the late-November
faillock jump fault, no longer stops the host play at "Check that pam_faillock
sits around pam_unix in the stack". The role removes the duplicate, counts
pam_unix's `success=` jump from the file so that it lands on `pam_permit`, and
walks the result for a correct password, a wrong password and a locked account
before it replaces the file. The last five previous files are kept in
`/var/backups/vps-scaffold/` as `common-auth.<time>.previous`. The role drops a
duplicate only when it matches the line it keeps, apart from spacing.

A stack the role does not recognise, including two different pam_faillock lines
of one kind, is left untouched. That produces a warning and an ntfy alert, and
the earlier shape checks decide whether the play goes on, as they did before.
A result that would admit a wrong password, skip the failure count, admit a
locked account or refuse a correct password stops the play.

**Operator actions.** None.

**Update, 2026-12-08.** The server applies most host changes itself under the access guard (docs/12, "The access guard"), but this one stays with a person until the guard can see the failure it could cause (docs/12 lists what the guard does not see).
