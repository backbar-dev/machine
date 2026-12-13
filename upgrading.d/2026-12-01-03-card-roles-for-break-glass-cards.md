## 2026-12-01 — Card roles for break-glass cards

Auto-apply: yes

A snippet may now name roles that only break-glass cards hold, with
`# scaffold-card-roles: <role> ...`, and guard exactly the pages a card
should reach with them, instead of giving a card the app's whole User role
(docs/07). The renderer writes `@card-role` lines to the app-roles manifest
and refuses a card role that is undeclared or is `user`; its paths may not
overlap any other role's. It also refuses any path with an empty, "." or ".."
segment. On every pull request, server CI compares who decides each path,
across every gateway's manifest, with the base: a path an ordinary role other
than user decided that a card role now decides fails, and a new card role is
flagged with its paths for review.

**Operator actions:** none until a snippet uses the marker. A snippet that
uses it needs a gateway release that reads `@card-role` (vps-scaffold-auth
#118 and later).
