## 2026-12-31 — A held app no longer stops the rest of a deploy

Auto-apply: yes

- When the server holds an app's update, the app keeps running as it was and
  the other apps of the same push are updated. The deploy engine still started
  the one-shot services that prepare the held app's data, such as
  `<app>-uid-init`. The deploy then failed, the other apps went back to their
  previous versions, and a second alert followed. The engine (deployd 0.1.24)
  now holds those services with the app.
- A one-shot service whose own mounted file or network has changed made a
  deploy fail in the same way. The engine now recreates it together with the
  services that wait for it, so those services restart briefly.

**Operator actions.** None.
