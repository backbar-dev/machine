## 2026-12-08 — The team marker and setting replace their old names

Auto-apply: yes

The owner renamed the concept to team. An app's snippet now opts in with
`# scaffold-team -- <why>`, and `render-app-roles.sh` writes `@team<TAB><app>`
to the app-roles manifest. An app expects the team claim with
`GATEWAY_SENDS_TEAM=true`, and `check-app-declarations.py` holds the app back
on the same terms as before. The renderer refuses the old
`# scaffold-tenant` marker by name. <!-- retired-term-ok: the old name -->

An app may opt in only once its server runs a gateway release that reads
`@team`. Earlier gateway releases read only `@tenant`. The renderer enforces <!-- retired-term-ok: the old name -->
this: it refuses `# scaffold-team` unless `apps/auth/auth.caddy` declares
guard contract 3 or later, the first contract to ship with a gateway that
reads `@team`.

**Operator actions.** None on an ordinary server, because no server declares
the marker today. A server that does declares it as `# scaffold-team` and
renames `GATEWAY_SENDS_TENANT` to `GATEWAY_SENDS_TEAM` in the app's settings. <!-- retired-term-ok: the old name -->
