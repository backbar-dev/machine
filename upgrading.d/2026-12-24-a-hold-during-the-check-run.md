## 2026-12-24 — A hold during the check run stops the real play

Auto-apply: yes

The nightly host apply makes a check run before the real play, and the check run
takes some minutes. The apply now looks again after it. If a hold, a deploy or a
site play came in the meantime, the server applies nothing and judges again the
next night.

`sudo vps-host-apply --status` now gives the whole reason for a wait that an
older version recorded.
