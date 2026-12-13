---
title: "The target server is 1 GB of memory with one vCPU"
summary: "The decision of 10 December 2026 that Backbar is designed and measured for a server with 1 GB of memory and one vCPU, with 512 MB possible but unsupported."
weight: 60
date: 2026-12-10
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-10
---

## The decision

On 10 December 2026 the owner chose a server with 1 GB of memory and one vCPU as Backbar's target. Machine's defaults, the benchmarks and the capacity claims in the documentation are set for that shape. A 512 MB server remains possible but is not supported, and images are never built on the server itself.

## Alternatives considered

A 512 MB server was the earlier target. On one vCPU it sustained about 140 requests a second and collapsed past about 300, and building an image on it stopped the host. A 2 GB server sustained 400 requests a second, at about twice the cost.

## The reason

On one vCPU, a 1 GB server sustained 200 requests a second for five minutes with no failures and handled 250 cleanly. That is a wide margin over the 5 to 50 requests a second that a few hundred staff generate, at a small cost over 512 MB. At 300 requests a second the first process to fail was Caddy, at its own memory limit, while the host still had memory free, so Caddy's limit is to be sized from the host's memory. The benchmark scripts are in `scripts/` and the drill reports are kept with the pull requests that introduced them.
