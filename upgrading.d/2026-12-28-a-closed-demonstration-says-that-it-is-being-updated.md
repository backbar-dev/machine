## 2026-12-28 — A closed demonstration says that it is being updated

Auto-apply: yes

- While a demonstration gateway or an app behind it does not run, its sites
  show the page for a site that is being updated. Before, visitors saw an
  empty 502 answer. The page is in the rendered routes (`.generated/caddy`).
- When a due reset finds the server's lock busy, the server closes the
  demonstration as before and tries again within five minutes, not after an
  hour.
- The final check (`scripts/post-provision-smoke-test.sh`) asks for no second
  step and no backup of a demonstration gateway that the server resets. Every
  other second gateway is checked as before.
- Nothing changes on a server without a demonstration gateway.

**Operator actions.** None.
