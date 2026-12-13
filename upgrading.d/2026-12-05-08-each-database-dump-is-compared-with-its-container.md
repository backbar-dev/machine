## 2026-12-05 — Each database dump is compared with its container's memory limit

After each database dump, `backup.sh` logs the dump's size beside the
database container's `mem_limit`, and sends a notice when the dump is half
the limit or more. `DUMP_MEMORY_WARN_PERCENT` in the backup `config.env`
changes the share, and `off` disables the check. The check never fails a
backup.

**Operator actions.** Re-run `site-quick.yml` to install the new
`backup.sh`. If a notice arrives, raise that database's `mem_limit` within
the data tier, or reduce what the database holds.

Auto-apply: yes
