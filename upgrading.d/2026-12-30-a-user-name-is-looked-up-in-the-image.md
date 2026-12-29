## 2026-12-30 — A user name is looked up in the image before a deploy

Auto-apply: yes

- A user name that stands for root in the image is judged like root. The same
  grants and exceptions apply, and so does `deploy_stack_gate`: in warn mode the
  server sends an alert, and in enforce mode it refuses the deploy.
- A name that the server cannot look up in the image is judged in the same way,
  and the message says so. Give a number instead, for example `10001:10001`.
- The name needs a plain number in the image's list of users.
- `server-push check` makes the same look-up without pulling an image. When the
  image is not on your computer, you get a warning, because the server decides.
- The server looks a name up only when a service has one, in its Compose file or
  as the image's own user. Services with a number are not affected.

**Operator actions.** None.
