## 2026-12-28 — A reset leaves out every app that a deploy refused

Auto-apply: yes

- The reset of a demonstration leaves out an app that has no container and that
  a deploy held back before the reset was installed, or whose own check failed.
  Before, the first reset started such an app.
- If the record of these apps is lost or cannot be written, the reset starts no
  app that has no container, and it stops until the next deploy has written the
  record.
- The log of a deploy has a warning when `AUTH_URL`, `GATEWAY_ASSERTION_ISSUER`
  or `DEMO_SWITCH_URL` of a demonstration's app names another host than its
  gateway.
- Nothing changes on a server without a demonstration gateway.

**Operator actions.** None.
