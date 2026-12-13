## 2026-12-07 — Servers at BinaryLane, created through its API

Auto-apply: yes

`scripts/cloud-server` creates a production server at BinaryLane, the
default provider for a new estate, and sets its cloud firewall
(docs/maintainers/commissioning.md). It is the drillbox tool's BinaryLane
adapter, with production labels: a server it creates carries
`backbar-server=1` and its alias, has no expiry, and is never deleted by any
command. The BinaryLane token is kept in `secrets/recovery.sops`, which the
server cannot decrypt. Server repos gain the `scripts/cloud-server` shim
through `check-server-files.sh --fix`. Nothing on a running server changes.

**Operator actions.** None. An estate that moves to BinaryLane stores its
token with `scripts/cloud-server store-token`.
