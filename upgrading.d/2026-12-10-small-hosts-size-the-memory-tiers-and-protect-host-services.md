## 2026-12-10 — Small hosts size the memory tiers from their memory, and fail2ban and unattended-upgrades are kept off the OOM killer's list

Auto-apply: no — this change touches the files that enforce the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

The docker role's five memory ceilings (`docker_slice_memory_max`,
`docker_slice_swap_max`, `docker_noswap_memory_max`, `docker_batch_memory_max`
and `docker_data_memory_max`) were fixed figures for a 2 GB host. Below 1800 MiB
of memory they are now scaled by the host's memory over 1967 MiB, with a floor
of 32 MiB. A host with 1800 MiB or more renders exactly the figures it had
before, so a 2 GB server is unchanged. A figure set explicitly in an inventory
still wins.

fail2ban, unattended-upgrades and `deploy-trigger.service` now run with
`OOMScoreAdjust=-900`, below Caddy's -800, so that under memory pressure the
kernel chooses an app container before any of them. sshd is left at OpenSSH's
own setting, because a value set on the service would pass to every SSH
session. The units that run deploy hooks are left alone for the same reason:
their hooks would inherit the value. The setting reaches a running service the
next time it restarts or the host reboots, and it changes nothing while memory
is free.

On a host with under 1024 MiB of memory, `run-caddy.sh` also sets a Go memory
limit for Caddy of 40% of its `mem_limit`. The compose file is unchanged, so
Caddy is not recreated. A 2 GB host is left alone: measured there at 400
requests a second the limit failed two runs in two.

**Operator actions.**

1. Once the scaffold bump has deployed, sign in as the administrator (on a
   restricted-mode server, the `-admin` SSH alias) and run
   `sudo vps-host-apply --notes-done`, or leave the server waiting for a
   person. `--notes-done` stands for every note in the range, so first deal
   with any other note that says `Auto-apply: no`; `sudo vps-host-apply
   --status` names what the server is waiting for.
2. On a server with 1800 MiB or more, nothing else changes. On a smaller one,
   check afterwards that `systemctl show vps.slice -p MemoryMax` shows about
   81% of the host's memory, and that `sudo docker ps` shows every container
   still up.
