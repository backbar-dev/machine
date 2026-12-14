## 2026-12-14 — A server name with capitals is lower-cased

Auto-apply: yes

Bootstrap now lower-cases the server's name before it checks it and sets it
as the host name, so an inventory name such as `Trial-1` becomes `trial-1`
rather than stopping the play. Bootstrap runs only on a fresh server, so a
server already running is not affected. Provision also checks for every
collection in `ansible/requirements.yml` before it skips installing them.
