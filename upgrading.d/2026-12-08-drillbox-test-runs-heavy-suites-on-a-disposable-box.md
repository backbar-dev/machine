## 2026-12-08 — `drillbox test` runs heavy test suites on a disposable box

Auto-apply: yes

`scripts/drillbox/drillbox test REPO -- COMMAND` makes a Hetzner drill box, sends
the repository's working tree (never a secret), runs the command there, brings
back the output and results, and deletes the box. `drillbox sweep` deletes test
boxes past their expiry. Full Go suites, Molecule and similar heavy runs belong
there and not on a maintainer's laptop. This is laptop tooling only; nothing on a
server changes.

**Operator actions.** None.
