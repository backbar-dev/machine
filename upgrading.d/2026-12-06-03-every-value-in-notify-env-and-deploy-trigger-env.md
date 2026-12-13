## 2026-12-06 — Every value in `notify.env` and `deploy-trigger.env` is shell-quoted

Auto-apply: yes

The notify scripts and `deploy-trigger` source these files as shell, as
root. The ntfy, fallback and dead-man URLs, the priority and the numeric
settings in `notify.env`, and both values in `deploy-trigger.env`, are now
shell-quoted, as the tokens already were. A URL holding `&`, `;`, `$`, a
quote or a space now reaches `curl` unchanged instead of being run or split.
A plain URL or number renders exactly as before, and an unset URL stays
empty. The smoke test reads a quoted dead-man URL's host correctly.

**Operator actions.** None.
