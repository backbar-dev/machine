## 2026-12-03 — Caddy and the gateway go first for CPU

Auto-apply: no — set `cgroup_parent: vps-noswap-front.slice` on the gateway service in `apps/auth/docker-compose.yml`

Until now every container and every host job competed for the single vCPU at
the same weight, so a page from Caddy or a forward_auth check from the
gateway could queue behind a busy app, a site build, AIDE or a backup. The
existing `CPUWeight=20` on the backup and the other timers ranked them only
against their neighbours in `system.slice`; at the top level `system.slice`
and `vps.slice` (the containers) were equal, so a backup still took half the
vCPU whenever it collided with the apps. Three slices now set the order:

- `vps-noswap-front.slice` holds Caddy and the auth gateway at
  `CPUWeight=400` (`docker_front_cpu_weight`). It is a child of
  `vps-noswap.slice`, so the swap ban and memory ceiling are unchanged.
- `vps-batch.slice` drops to `CPUWeight=50` (`docker_batch_cpu_weight`).
- `background.slice` (common role, `CPUWeight=20`,
  `common_background_cpu_weight`) now holds the backup, backup-verify,
  restore drill, AIDE, unattended upgrades, log export, vuln scan, docker
  prune, the SQLite watch and the pending-updates check.

A weight only matters while the vCPU is contended, and reserves nothing.
Caddy and the gateway go ahead of the apps in the no-swap tier; against the
data tier (databases, and SQLite apps kept out of the no-swap
tier) the tiers compete at 100 each, as before.
`docker/caddy.base.yml` now names `cgroup_parent: vps-noswap-front.slice`, and
the compose audit accepts children of the no-swap slice for `web_no_swap`.

**Operator actions.**

1. In a server repo with the auth gateway, set
   `cgroup_parent: vps-noswap-front.slice` on the gateway service in
   `apps/auth/docker-compose.yml` (on both gateways where there are two). Nothing
   else belongs in that slice.
2. Re-run `site-quick.yml` to install the slices and move the host jobs.
   Order does not matter: if the deploy recreates Caddy first, systemd
   creates the slice under `vps-noswap.slice` with the default weight until
   the play installs the unit.
3. Check it with `cat /sys/fs/cgroup/vps.slice/vps-noswap.slice/vps-noswap-front.slice/cpu.weight`
   (400), `cat /sys/fs/cgroup/background.slice/cpu.weight` (20) and
   `systemctl show -p Slice backup.service` (`background.slice`).
