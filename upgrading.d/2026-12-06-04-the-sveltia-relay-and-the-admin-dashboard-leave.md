## 2026-12-06 — The Sveltia relay and the admin dashboard leave the scaffold

Auto-apply: yes

`docker/cms-auth/` (the retired Sveltia OAuth relay) and `docker/dashboard/`
(the opt-in admin hub, whose cards still linked retired pages) are removed.
No server repo includes either: servers run the Decap commit broker as their
own `apps/cms-auth/`, from `uppertoe/cms-auth`. Nothing on a server changes.

**Operator actions.** None. A server that had copied the dashboard into
`apps/dashboard/` and mounts `scaffold/docker/dashboard/www` must copy the
page into its own app before bumping the pointer.
