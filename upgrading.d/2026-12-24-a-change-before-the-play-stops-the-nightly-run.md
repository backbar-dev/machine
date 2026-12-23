## 2026-12-24 — A hold or a deploy before the play stops the nightly run

Auto-apply: yes

The nightly host apply judges a release and then waits for the lock that keeps
two heavy jobs apart. It now looks once more when it has the lock. If a hold, a
deploy or a site play came in the meantime, it applies nothing and judges again
the next night.

A server whose clock is days behind finds every release too young. Once it has
found the same release too young more than five times, each further night counts
towards "Host play needs you".
