## 2026-12-10 — On hosts under 1800 MiB, Caddy's memory limit follows the host's memory and Caddy refuses excess gateway requests with a 503

Auto-apply: no — this change updates the files that enforce the deploy boundary. After the scaffold bump deploys, apply the host play for your layout as described below.

Each deploy reads the host's `MemTotal`. Below 1800 MiB it applies 40% of
that memory, rounded down to whole MiB and bounded between 256 and 384 MiB,
as Caddy's container limit. A host reporting 956 MiB gets 382 MiB. The
release tree, both checkout layouts and the Go deploy engine apply the same
host-owned Compose override for checks and startup. A rollback uses the
target release's settings. Plain Compose and hosts awaiting their host play
keep the literal base limit of 256 MiB. Hosts with at least 1800 MiB keep
their existing Compose configuration. Changing the container limit recreates
Caddy once, which may briefly interrupt connections.

On those hosts `run-caddy.sh` also changes two things. Caddy's Go memory limit
(`GOMEMLIMIT`) is now 75% of `mem_limit` where it was 40%, and it applies below
1800 MiB where it applied below 1024 MiB. And Caddy caps the requests in flight
to the gateway (the guard's `/verify` call) at 48 for each CPU, and at most a
quarter of `mem_limit` in MiB: a request past the cap is refused at once with a
503, where before it queued until the browser gave up. Apps' own upstreams are
not capped, so a stream an app holds open is never counted. A host with 1800 MiB
or more has neither the Go limit nor the cap, and its generated Caddy
configuration is byte for byte what it was.

**Operator actions.**

1. Once the scaffold bump has deployed, apply the host changes for your layout.

   - **Release tree with host auto-apply enabled.** Sign in as the administrator
     (the `-admin` SSH alias in restricted mode) and run
     `sudo vps-host-apply --status`. Address every note in the range that says
     `Auto-apply: no` before running `sudo vps-host-apply --notes-done`.
   - **Checkout layout or a server that requires a manual site play.** From
     the server repository on your workstation, run
     `bash scripts/site-play.sh scaffold/ansible/site-quick.yml --check`.
     Review the dry run, then run
     `bash scripts/site-play.sh scaffold/ansible/site-quick.yml` and check
     that the play reports zero failures. For an older gitignored inventory,
     use the manual inventory command in [the scaffold update guide](../docs/12-applying-scaffold-updates.md).

2. On a server with 1800 MiB or more, nothing else changes. On a smaller one,
   after the next deploy check that `sudo docker inspect -f '{{.HostConfig.Memory}}' deploy-caddy-1`
   shows the expected limit in bytes (400556032 for a host reporting 956 MiB),
   and that `sudo docker ps` shows every container up.
