## 2026-12-25 — The smoke test accepts the per-host session cookie

Auto-apply: yes

The deploy engine's gateway smoke test, `/etc/vps-scaffold/deploy-smoke`,
now accepts the session cookie names of the sign-in contract (spec A10.3):
`__Host-backbar-session`, and `backbar-session` on a gateway without TLS.
It still accepts the old `__Secure-vps_auth_session` and `vps_auth_session`,
so a server that runs an older gateway sees no change. On a server that runs
a gateway pinned since 21 December 2026, the smoke test failed after every
deploy, and this change corrects it.

**Operator actions.** None. The play replaces only the smoke test script.
An administrator who keeps a smoke hook of their own has already set
`deploy_engine_smoke: none`, and the play leaves that hook alone.
