## 2026-12-28 — Machine is tested with Interlock 45173e3

Auto-apply: yes

Machine is now tested with the sign-in gateway that was built from Interlock
`45173e37`. The image check in a server's CI no longer warns about that image.
It warns about the earlier one, from `acd19f1c`. The gateway's guard contract
stays 6, and its `auth.caddy`, settings and database have not changed.

In the demonstration build, a visitor now goes straight in as the member, and
`/demo/switch` changes to the administrator and back. An app shows the link for
it when its `DEMO_SWITCH_URL` is set (docs/07).

**Operator actions.** None. The entry "The sign-in gateway with guard contract 7"
names the image to change to, also for a server that still pins the gateway from
`acd19f1c`.
