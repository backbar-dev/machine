## 2026-12-07 — Disposable drill boxes for developing the platform

Auto-apply: yes

`scripts/drillbox` makes a fresh cloud server for one drill, builds it from
nothing with this scaffold, runs the drill programme's stages on it, and
deletes it (docs/maintainers/drill-boxes.md). Hetzner Cloud is its first
provider. `make drill-rebuild` runs the programme, `make containment-drillbox`
runs the containment suite on such a box, and `lab.sh up --drillbox NAME`
starts the security lab on one. The post-provision smoke test gains
`--ssh-config FILE`. This is maintainer tooling that runs on a laptop or the
fleet runner; nothing on a server changes, and nothing that commissions or
runs a server needs a cloud token.

**Operator actions.** None.
