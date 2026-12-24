## 2026-12-24 — A hold or a deploy before the play stops the nightly run

Auto-apply: yes

The nightly host apply judges a release and then waits for the lock that keeps
two heavy jobs apart. It now looks once more when it has the lock. If a hold, a
deploy or a site play came in the meantime, it applies nothing and judges again
the next night.

A server whose clock is days behind finds a release too young for that many days
longer. From the sixth night on which it finds the same release too young, each
night counts towards "Host play needs you".
