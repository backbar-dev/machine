---
title: "Keeping Caddy and the Docker bridge: nginx and Unix sockets considered and declined"
summary: The decision of 8 December 2026 to keep Caddy as the proxy and the Docker bridge between Caddy and each app, with the measurements behind declining nginx with auth_request and Unix sockets from Caddy to Interlock, and the conditions under which the decision would be reopened.
weight: 10
date: 2026-12-08
status: accepted
supersedes: []
superseded_by: ''
decided-by: The platform's owner
lastmod: 2026-12-09
---

On 8 December 2026 the owner decided that Machine keeps Caddy as its reverse
proxy, keeps Docker's bridge networking between Caddy and each app, and keeps
the audit log and the sign-in architecture as they are. This page records the
two faster alternatives that were measured and declined, so that nobody has to
measure them again to learn why they were declined. The measurements come from
the performance waterfall,
[Where the time goes on a one-processor server](../research/perf-waterfall-2026-12.md),
which ran on a `cpx12` (one shared vCPU, 2 GB), the smallest production server
type, and from the desk research
[Caddy performance, a literature review](../research/caddy-performance-desk-research-2026-12.md).
Every figure below comes from the waterfall unless it says otherwise.

## The decision

- Machine keeps Caddy. It does not move to nginx with `auth_request`, and it
  does not add HAProxy, which was not measured.
- Caddy keeps reaching Interlock and each app over the Docker bridge. Machine
  does not offer Unix sockets for the hop from Caddy to Interlock, or for any
  other hop.
- Nothing about the proxy architecture changes for the first release candidate.
  What the waterfall did show is cheap to protect and costs nothing to keep, so
  Machine now checks that Caddy's connection reuse stays in the supported shape
  (`docker/check-caddy-pool.py`, which server CI runs) and records a short
  performance baseline at each release (`bench/waterfall/baseline.sh`).

## Alternatives considered

Two faster alternatives were measured and declined.

### nginx with auth_request

**What was measured.** nginx 1.27 was run as a control with `auth_request`
against the same stand-in gateway and the same small app, with TLS, the same
four headers, gzip and keep-alive pools to both upstreams, one worker, on the
same Docker network.

| Proxy | Requests a second, flat out | CPU a request, whole box (µs) | The proxy's own CPU (µs) |
|---|---:|---:|---:|
| Caddy with a JSON access log (three runs) | 1,315 | 892 | 630 |
| nginx with a JSON access log | 2,032 | 492 | 224 |
| nginx with no access log | 2,818 | 354 | 194 |

nginx served 1.5 to 2.1 times as many requests, depending on logging, on about
a third of the proxy CPU. That is a large and real difference, and a vendor
benchmark on larger hardware found the same ordering (Caddy 22,871 requests a
second against 85,434 for nginx and 83,953 for HAProxy, with the caveat that
the source is a competitor's). It was a single run of each nginx configuration,
and nginx's log was a plain JSON line rather than Caddy's filtered record, so
the figures are approximate.

**Why it was declined.** The speed is not the only thing Caddy provides on
this platform. Four things would have to be rebuilt, and each is more work and
more risk than the gain is worth at the sizes Machine serves.

- **Automatic certificates.** Caddy obtains, renews and serves certificates for
  every site with no configuration beyond the site's name. nginx needs a
  separate client, a renewal timer, a reload on renewal and a way to survive
  its failure. A missed renewal is an outage of every site on the server, and
  the servers are looked after by people who are not system administrators.
- **Configuration the platform can read and check.** The route renderer, the
  guard catalogue that Interlock supplies, the site-access lint, the
  who-can-reach-what table and `caddy adapt --validate` in server CI all read
  Caddy's configuration. They would each need rewriting for nginx's syntax, and
  nginx's `auth_request` module does not let a guard copy the response headers
  into the request as flexibly as the catalogue's `handle_response` blocks do.
- **Simplicity.** A server's whole proxy configuration is a few lines per
  site plus guards that are imported by name. That is why a layperson can read
  it and why a model can write it. nginx would add more directives to learn and
  more ways to be wrong.
- **The audit log.** The access log carries the signed-in person's identity,
  with bearer tokens redacted. Producing the same record in nginx means
  rebuilding a log format and its redaction, which is the part of the platform
  that must not be rebuilt carelessly.

The performance gain is also smaller in practice than in the table. A server
that does 1,300 requests a second flat out through Caddy and Interlock is
serving a department that makes a few requests a second; the proxy is not the
limit that anyone reaches.

**When to reconsider.** Reopen the decision if any of these becomes true:

- a real server sustains more than about 500 requests a second at its busy
  hour, measured by the access log, so that the proxy's share of the one core
  starts to matter;
- the proxy, and not an app, is shown to be what slows a real server, in a
  profile taken on that server;
- a replacement for certificate automation exists that is as hands-off as
  Caddy's, and the renderer and its checks can target both proxies from one
  description of a site;
- Caddy stops being maintained, or a Caddy release regresses throughput and the
  regression is not fixed.

HAProxy should be measured, with the same method, before any move is
considered.

### Unix sockets from Caddy to Interlock

**What was measured.** With the stand-in gateway (it matched Interlock to
within 0.5%, 1,315 against 1,321 requests a second, so the cost of the hop is
Caddy's and not Interlock's), the transport between Caddy and its two upstreams
was changed in two interleaved rounds.

| Transport, Caddy to both upstreams | Round 2 | Round 3 | Mean | Against the Docker bridge |
|---|---:|---:|---:|---:|
| Docker bridge, TCP (production) | 1,315 | 1,371 | 1,343 | |
| Unix sockets in a shared directory | 1,494 | 1,463 | 1,479 | +10% |
| h2c from Caddy | 1,399 | 1,341 | 1,370 | +2% |

A first pass in a slow stretch of the shared host gave 1,120 and 1,261 for the
bridge and the socket, and 1,580 and 1,597 for loopback and h2c, which is why
only the interleaved rounds are used. The baseline alone moved by 14% from one
run to the next. A gain of about 10% is therefore inside the noise, even though
the two rounds agree in direction. The socket moves tens of microseconds a hop,
not hundreds, because what it removes is part of the kernel's network work and
the per-request cost of Caddy's proxy engine remains.

**Why it was declined.** The gain is small and not clearly outside the noise,
and what it costs is the network-isolation model.

- Today every app is reachable only over its own private bridge, which no
  other app shares, and the audit rejects a server where two apps share one.
  A socket in a shared directory makes file permissions the isolation instead.
  It can be built safely, with a directory for each app mounted only into Caddy
  and that app, but the property then rests on mounts and permissions being
  right on every server instead of on the network, which is the thing the audit
  already proves.
- The generated proxy networks, the compose audit and the containment checks
  would all need rules for a second kind of channel.
- Interlock and each app would need a listener on a socket, and every app
  template would carry a second way of listening.
- Offering it for Interlock alone, as the waterfall suggested, would leave two
  transports to test and explain, for a hop that is one of three on a request.

**When to reconsider.** Reopen the decision if all of these hold:

- a profile on a real server shows the kernel's network path for the hop
  between Caddy and Interlock as a measurable share of that server's CPU at its
  own busy hour, not on the benchmark;
- a repeat of the transport comparison, in at least three interleaved rounds on
  the smallest server type, shows a gain clearly larger than the run-to-run
  spread, for example 25% or more;
- the isolation can be kept by a check as strong as the one that governs the
  bridges today, so that a mistake in a mount fails CI instead of passing
  silently.

## The reason

Caddy provides the certificates, the readable configuration, the simple site
description and the audit log that the platform relies on, and rebuilding any
of them costs more and risks more than the speed is worth at the sizes
Machine serves. The measured gain from Unix sockets was small and not clearly
outside the noise, and it would have moved each app's isolation from the
network, which the audit proves, to file permissions, which each server would
have to get right.

## What was protected instead

The waterfall found two ways to lose a large share of throughput without any
error, and the platform now guards both.

- A client that opens a new TLS connection for every request costs about three
  times the CPU of one that reuses its connection (864 requests a second
  against 2,510 at the production preamble).
- An idle upstream pool of 8 connections against 32 requests in flight opens a
  new connection for 38% of requests and cut throughput by 27%. Caddy's default
  of 32 held, and 512 measured the same as 32.

`docker/check-caddy-pool.py` refuses settings that reduce either, and a server
that needs a different value declares it with a reason. The floor of 32 is what
was measured on the smallest server type and is not a claim that it suits every
server. The release baseline (`bench/waterfall/baseline.sh`) reports any drop in
throughput or rise in CPU a request that is larger than the run-to-run spread.
