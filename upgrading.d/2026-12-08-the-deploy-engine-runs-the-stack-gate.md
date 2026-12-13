## 2026-12-08 — The deploy engine runs the stack gate

Auto-apply: yes

A server on `deploy_engine: deployd` skipped the shell's stack gate. The gate
checks that `.generated/caddy` matches its sources, that `render-egress.py
--verify` passes (app separation, outbound access and declared links), and
that `render-app-uids.py --verify` passes (each app on its own uid).
`vps-deployd` now runs the same gate, and refuses the deploy, with one alert,
when the gate refuses the release or cannot run.

The gate now lives in one script, `/usr/local/sbin/vps-deploy-stack-gate`,
which the shell wrapper's `stack_gate` and the engine both run, so the two
paths cannot drift again. On the shell path nothing else changes: the same
checks refuse the same releases, with the same alert titles. A wrapper whose
gate script is missing refuses every deploy, so the play installs the script
before the wrapper. AIDE protects the script as it does the wrapper.

**Operator actions.** None. The change touches `deploy-user/tasks` and
`baseline-hardening/defaults`, which `ansible/host-apply-needs-person.tsv`
lists, so `vps-host-apply` may ask a person to run the play.
