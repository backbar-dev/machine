## 2026-12-14 — The deploy engine handles a failed deploy as the shell wrapper does

Auto-apply: yes

The deploy engine, `vps-deployd` 0.1.6, now does what the shell wrapper
does in the four cases where the two differed, so a server can move to
`deploy_engine: deployd` without losing a safeguard.

- An automatic deploy no longer applies an image change to a service that
  declares `vps-scaffold.deploy.migration: incompatible`. The engine holds the
  commit, sends "Deploy needs you: S declares an incompatible migration" and
  changes nothing. A person applies the change with `sudo vps-deploy`.
- A deploy whose `compose up --wait` fails is rolled back by the same rule as
  a deploy whose probes fail, with the alert "Deploy did not become healthy".
- A rollback runs the pre-deploy check on the release it restores, and
  recreates the services on a network that the failed deploy changed.
- The exit codes and alert titles are now the shell's, so `auto-deploy` sends
  one alert for each failure from either path. An app held back by its
  declaration alone now exits 0, as in the shell.

App deploy hooks run with `PYTHONDONTWRITEBYTECODE=1`, and with root's
`python3` that writes no bytecode first on `PATH`, so a hook that runs Python
cannot make `vps-release verify` fail. `docs/deploy-engine.md` lists the
releases that the engine refuses and the shell would deploy, and says that
the engine starts no post-deploy watch.

The boot-time resume unit, `vps-deploy-resume.service`, now counts exit 8
(probes failed and not rolled back, already alerted) as handled, so it no
longer sends a second alert. When `vps-release` is busy, the engine now
waits for it for at most half its own time limit, and then reports exit 75
(try later), not a failure.

The site play installs the new engine on a server with
`deploy_engine: deployd`. A server on the shell wrapper is not affected.
