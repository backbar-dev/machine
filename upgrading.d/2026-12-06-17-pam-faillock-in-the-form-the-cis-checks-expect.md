## 2026-12-06 — PAM faillock in the form the CIS checks expect

Auto-apply: no — the access guard cannot see a PAM password or console login failing, and a wrong faillock line locks people out of those. Apply it from a laptop with a second SSH session open

Since the PAM fix of 2026-12-02, OpenSCAP has failed four CIS rules:
`accounts_passwords_pam_faillock_enabled`, `_deny`, `_unlock_time` and
`_root_unlock_time`. The lockout itself worked. The checks look for the
line `auth [default=die] pam_faillock.so authfail`, and devsec's profile
wrote `required` in place of `[default=die]`.

baseline-hardening is now the only role that writes the PAM stack. devsec's
PAM tasks are switched off (`os_pam_enabled: false`), which also stops devsec
and baseline-hardening rewriting `/etc/security/faillock.conf` in turn on
every play. The role writes the two faillock profiles in the CIS form, as
ansible-lockdown's UBUNTU24-CIS role writes them: `requisite` for the
preauth line and `[default=die]` for the authfail line, with every setting in
`faillock.conf`. The role also adds `no_pass_expiry` to pam_unix in
`common-account` itself, as devsec did.

The first play after the bump regenerates `/etc/pam.d/common-auth`,
`common-account`, `common-password` and `common-session` once, with
`pam-auth-update --force`, and then removes `nullok` again and puts back the
pwquality, pwhistory and `no_pass_expiry` edits in the same run. A hand edit in any of those four
files is replaced at that point. Later plays leave the files alone unless the
faillock lines are wrong again.

**Operator actions.** Keep a second SSH session open while the site play
runs. Once it has finished, open a new SSH session as admin and run
`sudo -n true`. Then run
`sudo journalctl --since -1h -g "Failure setting user credentials"`, which
should print nothing once cron has run a job. The next OpenSCAP audit should
show the four faillock rules passing.

**Update, 2026-12-08.** The server applies most host changes itself under the access guard (docs/12, "The access guard"), but this one stays with a person until the guard can see the failure it could cause (docs/12 lists what the guard does not see).
