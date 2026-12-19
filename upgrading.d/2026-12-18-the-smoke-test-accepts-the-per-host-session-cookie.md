## 2026-12-18 — The smoke test accepts the per-host session cookie

Auto-apply: yes

The deploy engine's gateway smoke test, `/etc/vps-scaffold/deploy-smoke`,
now accepts the session cookie names of the sign-in contract (spec A10.3):
`__Host-backbar-session`, and `backbar-session` on a gateway without TLS.
It still accepts the old `__Secure-vps_auth_session` and `vps_auth_session`,
so a server that runs the current gateway sees no change. Without this
change, every deploy's smoke test would fail once the server runs a gateway
that issues the per-host cookie.

**Operator actions.** None. The play replaces only the smoke test script.
An administrator who keeps a smoke hook of their own has already set
`deploy_engine_smoke: none`, and the play leaves that hook alone.
