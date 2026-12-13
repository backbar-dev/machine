## 2026-12-07 — The engine's smoke test uses a gateway smoke session

Auto-apply: yes

On a server with `deploy_engine: deployd`, the play now installs
`/etc/vps-scaffold/deploy-smoke`, the gateway smoke test (docs/deploy-engine.md,
"Verification"). After each deploy, the hook asks the running gateway for a
two-minute smoke session that every guard refuses. It then checks that the
gateway's `/login` page answers 200 and that the first site gated by the
gateway alone sends the session to the gateway's `/denied?` page. The
session's value never appears on a command line or in the log. A failed
smoke test sends an alert and leaves the deploy live, as the external
checks do.

A server with no `auth` service, or a gateway built before the smoke
session (Interlock #201), is skipped with a line in the log. A server on
the shell path is not affected.

**Operator actions.** None. An administrator who keeps a smoke hook of
their own at that path sets `deploy_engine_smoke: none` before the play,
which then leaves the path alone; without that setting, the play stops and
says so rather than replace the hook. The change touches `deploy-user/tasks`
and `deploy-user/defaults`, which `ansible/host-apply-needs-person.tsv`
lists. On a server that stays on the shell path, the check run shows that
the play changes nothing, so `vps-host-apply` applies it without a person.
On a server on the engine, the play installs the hook, so `vps-host-apply`
asks a person.
