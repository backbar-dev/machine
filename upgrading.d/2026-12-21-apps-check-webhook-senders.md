## 2026-12-21 — Apps check their own webhook senders

Auto-apply: no — Review any webhook grant that names a header before updating.

Existing `check: app` grants continue to work. Machine rejects the former
header option. It never converts a grant automatically.

For a copy that named a header, first confirm the app checks its sender
before acting on a delivery. Supply its key as an ordinary confidential
setting. Review the exact path, methods and reason with the owner, change
the grant to `check: app` and regenerate the copy. Keep the webhook closed
if the app cannot check the sender.
