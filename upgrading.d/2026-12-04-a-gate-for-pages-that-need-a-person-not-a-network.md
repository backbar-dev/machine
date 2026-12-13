## 2026-12-04 — A gate for pages that need a person, not a network

Auto-apply: yes

The renderer accepts `import role_gate_person "<app>" "<role>"`, the
gateway's new static-site gate for pages that a person must sign in to read
even on a staff computer. It counts as `role_gate` does in the manifest,
the route lint and `route-access.tsv`, where its row reads
`<app> <role> person`. With a second gateway enabled, the render now also
requires the catalogue's `(auth_gate_static)` and `(auth_gate_person)`
snippets, when present, to ask `{vars.scaffold_gateway}`. See
`docs/07-auth.md`.

**Operator actions.** None on bumping the pointer. Before a server's
`apps/auth/auth.caddy` uses `role_gate_person`, its gateway image must be
the release that sends `Remote-Reader` and honours `X-Auth-Require`;
otherwise the gate stays shut for everyone. Update the gateway first, then
copy the new catalogue snippets into `apps/auth/auth.caddy`, re-render and
commit.
