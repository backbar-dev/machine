---
title: Where the time goes on a one-processor server
summary: A measured waterfall of one request through Caddy, Interlock and a Circuit app on the smallest production server type, with the cost of each layer, the variants that were tried, and the changes worth considering.
weight: 90
lastmod: 2026-12-08
---

This page reports a performance waterfall for the Backbar stack: the cost of one request as each layer is added, from a bare Go server to a durable SQLite write behind Caddy, Interlock and a Circuit app. It was measured on 8 December 2026 on two disposable Hetzner Cloud boxes in Helsinki. The scripts that produced it are in `bench/waterfall/`, and the results are in `bench/waterfall/results-2026-12-08.json`.

Each statement below is marked as measured, which means a number from this run, or as inference, which means reasoning from those numbers or from the desk research in [caddy-performance-desk-research-2026-12](caddy-performance-desk-research-2026-12.md). That page is cited where it explains a result.

## The short answer

- **Measured.** One shared vCPU with 2 GB (a `cpx12`) serves about 1,300 requests a second flat out through Caddy and Interlock to a small app, 750 with Circuit verifying the signed identity, about 420 for an indexed SQLite read rendering an HTML page, and about 300 for a durable write. The highest rate at which p99 stayed under 50 ms was between 40% and 75% of those figures, and the old 38,000 a second figure for the gateway cannot be compared with any of them (see the next section).
- **Measured.** Caddy is the largest single consumer. At the forward-auth stage it uses 489 of 713 microseconds of CPU a request (69%), Interlock 119 (17%), and the app 82 (11%). Interlock's own handler is cheap: alone, with no Caddy and no TLS, it answered 12,213 verifications a second at 58 microseconds of CPU each.
- **Measured.** The forward-auth hop costs about 210 microseconds of CPU a request, and that cost is almost the same whether the gateway is Interlock or a trivial Go handler that returns fixed headers (1,321 requests a second against 1,315). The cost lies in a second proxied request through Caddy, not in Interlock's work.
- **Measured.** A client that opens a new TLS connection for every request cuts throughput by two thirds (864 requests a second against 2,510) and adds about 760 microseconds of CPU a request. Nothing else this run tried comes close.
- **Measured.** The high system CPU is the kernel's network path, not steal, conntrack or the userland proxy. At the forward-auth stage 17% of CPU is system time and 14.5% is soft interrupts, with no steal. Caddy, Interlock and the app open no new connections in steady state (0.000 a request), conntrack held about 140 entries, and conntrack dropped one packet in the whole session.
- **Measured.** Every variant tried at the forward-auth stage moved throughput by 13% or less, which is about the run-to-run spread on a shared vCPU. Logging off was the largest (+13%), and it is a diagnostic, not a recommendation. An nginx control with `auth_request` and the same arrangement was 1.5 to 2.1 times as fast as Caddy with the same dummy gateway.

## Are the earlier benchmarks valid?

I read `docs/benchmarks.md` in backbar-dev/interlock before starting.

- **The container benchmark** (`scripts/bench-container.sh`, 125,246 and 92,623 verifications a second, and 50,147 with the gateway limited to one CPU) ran on a MacBook Air with an 8-CPU Docker Desktop virtual machine. The load generator and the gateway shared that machine, with no TLS, no Caddy and no app. It measures the gateway's handler in isolation on a fast core. It is not comparable with a one-vCPU server, and my direct figure for the same handler on a shared vCPU, 12,213 a second with the generator on the same core, is a quarter of the 50,147.
- **The "38,000 signed" figure** is derived from the 26 microsecond in-process benchmark (one divided by 26 microseconds), not from a request through any network. It should not be quoted as a throughput.
- **The end-to-end benchmark** (7 December, Caddy 2.11.7, `traefik/whoami`) did use two separate Hetzner boxes (`cpx12` and `cpx22`) in the same location, kept connections alive, used TLS, and closed 2% of connections. Its method is sound, and this run agrees with it: it found 1,072 requests a second flat out at 500 sessions, and this run found 1,131 at the signed-identity stage. Both generators used keep-alive, so neither invalidates the other.

Neither earlier benchmark is invalid, but only the end-to-end one answers the question this page asks.

## How it was measured

**Boxes.** The server under test was a `cpx12` (1 shared AMD EPYC-Genoa vCPU, 1,914 MB, Ubuntu with kernel 6.8.0-155, Docker 29.1.3). The load generator was a separate `cpx22` (2 vCPUs, 4 GB) in the same location (hel1). The drill-box tooling refused the type I first asked for (`cx33`), so the generator is the `cpx22` it accepts, which is larger than the server. It used between 2 and 5 seconds of CPU in each 20-second run, so it was never the limit. Both boxes were created by `scripts/drillbox/drillbox up` and deleted afterwards (see the end of this page).

**The server's configuration** is the production one wherever it could be. The Caddyfile bundle is the output of the scaffold's own route renderer (`render-caddy-routes.sh`), so every site carries the production preamble: compression, the JSON access log with its token filter, `log_append user`, and the four security headers. Docker ran with the production daemon settings (`userland-proxy: false`, `icc: false`, live-restore, local log driver), Caddy and Interlock ran in `vps-noswap-front.slice`, and the scaffold's `VPS-SCAFFOLD-DOCKER-USER` firewall chain was in place. Interlock was the real image (a build of main with a profiler added only for the profile runs), Caddy was 2.11.9 from the scaffold's pinned digest, and the app was the Circuit starter app with one extra route. Provenance is in `results-2026-12-08.json` and in `bench/waterfall/` (image digests, the bundle's hash, tool hashes and versions).

**The load generator** is `wfload`, a small Go program. It speaks HTTP/1.1 with keep-alive, parses `Content-Length` and chunked responses, and runs either closed-loop (a fixed number of connections, as fast as the server answers) or open-loop (a fixed arrival rate, with each latency counted from when the request was due, so a server that falls behind is charged for its queue). TLS used Caddy's internal CA.

**For each stage** the driver ran a short settling load, then 20 seconds flat out on 32 connections for the maximum, then a coarse search from the maximum downwards in steps of 10% for the highest rate at which p99 stayed under 50 ms, and finally 300 requests a second for CPU per request at a low rate. During every run a sampler on the server read each process's user and system time from `/proc`, per-thread context switches, the host's CPU breakdown including steal and soft interrupts, TCP `ActiveOpens` per container, the conntrack count, and each container's cgroup throttling. `strace -c -f` and `perf` were used for brief samples.

**Repeats.** The headline stages were run at least three times, and the stage 7 variants were run in three interleaved rounds (each variant once per round, in turn), because the host drifted by about 15% to 20% over the session: single runs taken in the slow stretch between 07:35 and 07:55 UTC are marked below and should not be compared with the interleaved rounds.

**A correction.** The first pass read Caddy's CPU from the container's init process (Docker's `init: true` makes `docker-init` the container's first process), so Caddy's per-process CPU was near zero for stages 3 to 12 and its system-call counts were invalid. Throughput, latency and host-wide CPU were unaffected. I fixed the sampler and ran every Caddy stage again; the CPU figures below come from the second pass, and throughput is the median of all passes.

## The waterfall

All figures are for the `cpx12`. "Max" is flat out on 32 connections, as the median of every run with the range beside it. "At p99 under 50 ms" is the highest rate from a coarse search that kept p99 under 50 ms with no errors; it is a single search per stage, so treat it as accurate to within one step (10% of the maximum), and see the spread table below for how much the p99 moved when it was repeated. CPU is user plus system, in microseconds a request, summed over every process on the box and including kernel network work charged to none of them. Stage 12's figure at 300 requests a second is not meaningful because 300 a second is more than it can serve.

| Stage | Max req/s, median and range | Req/s at p99 under 50 ms | p50 / p99 at 300 req/s (ms) | CPU per request at 300 req/s (µs) | CPU per request flat out (µs) |
|---|---:|---:|---|---:|---:|
| 1. Go net/http, direct on the host | 24,770 (1 run) | 19,820 | 1.57 / 2.60 | 227 | 40 |
| 2. In Docker, bridge, published port | 19,899 (1 run) | 15,920 | 1.43 / 2.45 | 270 | 50 |
| 3. Behind Caddy, plain HTTP | 4,003 (3,509 to 4,497, 2 runs) | 1,800 | 1.84 / 3.46 | 777 | 285 |
| 4. With TLS | 3,555 (3,517 to 3,592, 2 runs) | 1,410 | 2.02 / 3.86 | 837 | 278 |
| 5. With security headers | 3,285 (3,207 to 3,364, 2 runs) | 1,350 | 2.16 / 3.95 | 887 | 312 |
| 5b. With compression (zstd, gzip) | 3,067 (2,732 to 3,402, 2 runs) | 1,360 | 2.15 / 4.20 | 903 | 366 |
| 6. With JSON access log (production preamble) | 2,181 (1,985 to 2,603, 4 runs) | 1,040 | 2.29 / 5.93 | 1,033 | 503 |
| 7. Interlock forward_auth, unsigned | 1,321 (1,252 to 1,401, 4 runs) | 540 | 2.67 / 6.22 | 1,387 | 713 |
| 8. Ed25519 signed identity | 1,131 (1,071 to 1,233, 4 runs) | 690 | 2.60 / 7.65 | 1,510 | 899 |
| 9. Ed25519 and ML-DSA-87 | 950 (937 to 963, 2 runs) | 560 | 2.63 / 22.09 | 1,667 | 1,037 |
| 10a. Circuit app, assertion not checked | 938 (921 to 956, 2 runs) | 550 | 2.93 / 26.32 | 1,820 | 1,043 |
| 10. Circuit app verifies the signature | 747 (694 to 773, 4 runs) | 540 | 3.26 / 94.07 | 1,967 | 1,313 |
| 11. Indexed SQLite read, HTML page | 419 (370 to 444, 4 runs) | 270 | 4.36 / 453.48 | 2,830 | 2,313 |
| 12. Durable SQLite write | 295 (273 to 331, 4 runs) | 130 | 1,038.26 / 2,559.34 | 2,717 | 2,922 |

### What each layer costs

**Measured.** The change from one stage to the next, in maximum throughput (medians) and in CPU a request flat out:

| From | To | Max req/s | Change | CPU per request (µs) | Change |
|---|---|---:|---:|---:|---:|
| 1. Go net/http, direct on the host | 2. In Docker, bridge, published port | 24,770 to 19,899 | -20% | 40 to 50 | +10 |
| 2. In Docker, bridge, published port | 3. Behind Caddy, plain HTTP | 19,899 to 4,003 | -80% | 50 to 285 | +235 |
| 3. Behind Caddy, plain HTTP | 4. With TLS | 4,003 to 3,555 | -11% | 285 to 278 | -7 |
| 4. With TLS | 5. With security headers | 3,555 to 3,285 | -8% | 278 to 312 | +34 |
| 5. With security headers | 5b. With compression (zstd, gzip) | 3,285 to 3,067 | -7% | 312 to 366 | +54 |
| 5b. With compression (zstd, gzip) | 6. With JSON access log (production preamble) | 3,067 to 2,181 | -29% | 366 to 503 | +137 |
| 6. With JSON access log (production preamble) | 7. Interlock forward_auth, unsigned | 2,181 to 1,321 | -39% | 503 to 713 | +210 |
| 7. Interlock forward_auth, unsigned | 8. Ed25519 signed identity | 1,321 to 1,131 | -14% | 713 to 899 | +186 |
| 8. Ed25519 signed identity | 9. Ed25519 and ML-DSA-87 | 1,131 to 950 | -16% | 899 to 1,037 | +138 |
| 8. Ed25519 signed identity | 10a. Circuit app, assertion not checked | 1,131 to 938 | -17% | 899 to 1,043 | +143 |
| 10a. Circuit app, assertion not checked | 10. Circuit app verifies the signature | 938 to 747 | -20% | 1,043 to 1,313 | +270 |
| 10. Circuit app verifies the signature | 11. Indexed SQLite read, HTML page | 747 to 419 | -44% | 1,313 to 2,313 | +1000 |
| 11. Indexed SQLite read, HTML page | 12. Durable SQLite write | 419 to 295 | -30% | 2,313 to 2,922 | +609 |

Reading the deltas:

- **Docker** costs 20% of a bare Go server's throughput but only 10 microseconds a request. At 19,900 requests a second the box spends 55% of its CPU in soft interrupts and 17% in system time, which is the bridge, veth and netfilter path. That is a lot of time per second but little per request.
- **Caddy's first hop** is the largest single step: 235 microseconds a request and an 80% fall in throughput. Plain HTTP and TLS cost about the same here (285 and 278 microseconds), so on persistent connections TLS is not the issue; the run to run spread (4,497 and 3,509 for the same stage 3) is larger than the difference.
- **Headers and compression** together cost about 90 microseconds on a 1 KiB body. **The access log** costs about 140 more, the largest of Caddy's own options.
- **Interlock's forward auth** adds 210 microseconds and cuts throughput by 39%. **Signing** the identity adds 186 more (the in-process `/verify` benchmark is 26 microseconds, so most of this is the larger response and header handling at both ends; this is inference), and **adding ML-DSA-87** adds another 138.
- **Circuit** adds 143 microseconds to carry the headers, and 270 more to verify the signature (inference: parsing and verification, mostly in the app kit; the profile in the next section shows verification at about 8% of the app's CPU at stage 11).
- **The page and the write** dominate everything before them: 1,000 microseconds for an indexed read rendering HTML, and a further 609 for a durable write. This is application work, not platform work.

### The stage 7 variants, and why single runs mislead

**Measured.** The three interleaved rounds below are the fair comparison, because the host's speed drifted during the session. Each cell is one 20-second flat-out run.

| Configuration | Round 1 | Round 2 | Round 3 | Mean | Against the baseline |
|---|---:|---:|---:|---:|---:|
| Baseline (stage 7 again) | 1,179 | 1,271 | 1,351 | 1,267 | |
| Docker userland proxy on | 1,207 | 1,206 | 1,219 | 1,211 | -4% |
| Caddy on the host network (diagnostic only) | 1,261 | 1,349 | 1,396 | 1,335 | +5% |
| Upstream keep-alive, 512 idle connections | 1,192 | 1,264 | 1,346 | 1,267 | 0% |
| Access log off (diagnostic only) | 1,390 | 1,368 | 1,531 | 1,430 | +13% |
| Compression off | 1,225 | 1,312 | 1,298 | 1,278 | +1% |
| Header maps and TLS block deleted from the log (diagnostic only) | 1,357 | 1,321 | 1,261 | 1,313 | +4% |
| Log off, compression off, keep-alive 512 (diagnostic only) | 1,424 | 1,474 | 1,009 | 1,302 | +3% |

The baseline alone spread from 1,179 to 1,351 (14%), and the identical stage 7 configuration measured 1,252 to 1,401 in its own repeats. **Only the access-log result is larger than that spread**, and it is the one change the security model does not allow. The userland proxy is already off on the servers (their `daemon.json` says so, and this rig copies it), so switching it on is a regression test, not a finding. Host networking moved soft-interrupt time into system time (14.5% to 7.4% and 17.1% to 20.5%) and changed throughput by less than the spread. Both are diagnostics only: host networking removes the per-app network isolation.

**Single runs outside the rounds** (taken in the slow stretch, so lower than the rounds by 10% to 20%): keep-alive of 8 idle connections per host, 932 requests a second with 0.38 new connections to the upstream for every request, which is the one clear loss; a literal gateway address in the guards in place of the placeholder, 1,102; a 0.5 CPU limit on the gateway container, 1,184 with no throttled periods, because the gateway used 16.5% of a CPU; and `encode minimum_length 2048`, 1,283. Only the keep-alive result is outside the spread.

### Upstream pooling

**Measured.** In steady state Caddy opened 0.000 new TCP connections a request to Interlock and to the app, at every stage (the per-container `ActiveOpens` counter, read from each network namespace). The forward-auth hop therefore does reuse its connections. The default pool of 32 idle connections a host is enough for 32 in flight. When the pool was set to 8, every request had a 38% chance of opening a connection, host context switches rose from 7.7 to 11.4 a request, and throughput fell 27%. The desk research predicted that raising the pool above the default would gain nothing (section 1, item 3), and this agrees: 512 idle connections measured the same as 32.

### Transports, with a dummy gateway

**Measured.** The dummy gateway is a trivial Go handler that returns 200 and a fixed identity, so what is left is the cost of the hop. It matched Interlock (1,315 against 1,321), which is why the cost of the hop is Caddy's and not Interlock's. The three transports were run in two interleaved rounds after the first pass (the first pass on the old echo image failed on the Unix socket, and was rerun):

| Transport, Caddy to both upstreams | Round 2 | Round 3 | Mean | Against the Docker bridge |
|---|---:|---:|---:|---:|
| Docker bridge, TCP (the production arrangement) | 1,315 | 1,371 | 1,343 | |
| Unix sockets in a shared directory | 1,494 | 1,463 | 1,479 | +10% |
| Host loopback (diagnostic only: removes network isolation) | 1,525 | 1,519 | 1,522 | +13% |
| h2c from Caddy | 1,399 | 1,341 | 1,370 | +2% |

The first pass in the slow stretch gave 1,120, 1,261, 1,580 and 1,597 in the same order, which is why only the interleaved rounds are used. The ranking agrees with the desk research (section 1, item 4): the socket removes some network work, and the gain is tens of microseconds a hop, not hundreds. h2c gained nothing visible.

### The nginx control

**Measured.** With nginx 1.27 (`auth_request`, the same dummy gateway and echo app, TLS, the four headers, gzip, keep-alive pools to both upstreams), one worker, in Docker on the same network:

| Proxy | Max req/s | At p99 under 50 ms | CPU a request (µs) | Proxy's own CPU (µs) |
|---|---:|---:|---:|---:|
| Caddy, JSON log, dummy gateway (3 runs) | 1,315 | 500 | 892 | 630 |
| nginx, JSON log | 2,032 | 1,520 | 492 | 224 |
| nginx, no log | 2,818 | 1,690 | 354 | 194 |

nginx is 1.5 to 2.1 times as fast as Caddy on this arrangement, depending on logging, and uses about a third of the proxy CPU. The desk research found the same ordering in a vendor benchmark on a larger machine (section 3: Caddy 22,871 against nginx 85,434 and HAProxy 83,953 requests a second, with the caveat that the source is a competitor's). **HAProxy was not run.** The nginx log format is a plain JSON line, not Caddy's filtered record, so the log comparison is approximate.

### TLS and new connections

**Measured.** At stage 6 on the echo app: 2,510 requests a second and 398 microseconds a request with 32 persistent connections, against 864 requests a second and 1,156 microseconds a request when every request opened a new TLS connection (about 20,000 dials in 20 seconds). A fresh connection costs about 760 microseconds, most of it in Caddy (user time 614 against 228). A real browser mix sits between the two extremes.

### Caddy 2.11.7 against 2.11.9

**Measured.** Three interleaved rounds at stage 7: 2.11.7 gave 1,235, 1,286 and 1,269 (mean 1,263); 2.11.9 gave 1,248, 1,264 and 1,354 (mean 1,289), a difference of 2%, which is inside the spread. The desk research's release-note review (section 1, item 1) found allocation and header-handling improvements between these versions, and this rig cannot see them at this resolution. The servers still pin 2.11.7 where the scaffold pins 2.11.9, so bumping them is worthwhile for the fixes but not for speed.

### Compression of a page

**Measured.** Stage 11 (a 10 KiB HTML page) with and without Caddy's compression, in two interleaved rounds: 367 and 438 requests a second with compression, 418 and 467 without (+10%); Caddy's CPU a request fell from 1,005 to 914 microseconds. The response was 1.7 KiB compressed and 10.4 KiB without. Compression was 23.7% of Caddy's CPU samples in the stage 11 profile. It is a small saving for six times the bytes on the wire, so it should stay on.

### Garbage collection

**Measured.** With `GODEBUG=gctrace=1` at stage 7, Caddy reported 3% of its time in GC (245 collections in the 40 seconds sampled, concurrent mark about 13 ms each) and Interlock 0% (26 collections). In the profiles the GC mark worker is 5.0% of Caddy's samples and 4.0% of Interlock's, and `mallocgc` is 9.5% and 5.1%. The desk research's GC tuning (section 1, item 9, GOGC and GOMEMLIMIT) therefore cannot be worth more than a few percent here, and I did not try it.

## Profiles

CPU profiles were taken of Caddy (the admin endpoint over its Unix socket), of Interlock (a build with the standard pprof handler added, for the profile run only) and of the app, at stage 7 and stage 11, for 20 seconds under 32 connections of load. The raw `.pb.gz` files are not kept in the repository. Percentages are shares of each process's own samples.

| Process, stage | Where the samples were |
|---|---|
| Caddy, stage 7 (13.7 s of samples in 20 s) | System calls 25% flat (`Syscall6`, mostly socket reads and writes; `net.conn.Write` is 17% cumulative and `Read` 6%); the reverse proxy handler 30% cumulative; the access log (zap) 11%; `mallocgc` 9.5%; TLS record work 6.6%; GC mark 5.0%; compression 3.2% |
| Interlock, stage 7 | System calls 33% flat; `net.conn.Write` 22% and `Read` 9%; scheduler 12%; GC 4%. Nothing in its own handler stands out |
| Caddy, stage 11 | The reverse proxy 48% cumulative; compression 23.7% (the zstd encoder is 11% flat); system calls 26% flat; the log 9.6%; TLS 9% |
| Interlock, stage 11 | Ed25519 signing 18.9% cumulative; system calls 18% flat |
| App, stage 11 | `text/template` 37.6% cumulative; system calls 17% flat; SQLite 10.2%; Ed25519 verification 8.2%; GC 3.6% |

**Measured.** In every process the largest single item is system calls, which is the kernel path again. In Caddy the proxy's per-request work is spread thinly (no function above 2% flat except the syscall wrapper), so there is no single hot spot to fix; the cost is the number of requests handled, 30 system calls a request in Caddy against 10.5 in Interlock and 10.7 in the app (`strace -c -f` at 300 requests a second, which inflates every figure but not their ratio). On a page the app itself is 38% of the box's CPU, and a third of the app is template evaluation.

## Why the system CPU is high

The question was whether the high system time comes from Docker's bridge and NAT, conntrack, the userland proxy, connection churn between Caddy and its upstreams, or steal. **Measured**, at stage 7 flat out (all in `results-2026-12-08.json`):

- **Steal** is 0.0% at every stage. The shared vCPU gave this box its full share during the run, though its speed drifted by 15% to 20% over three hours.
- **Soft interrupts and system time** together are about 32% of CPU (14.5% and 17.1%), against 68% in user mode. At stage 2, with Docker and no Caddy, they are 72% (55% soft interrupts), so the kernel path is a fixed cost per packet, and Caddy's multiple hops multiply the packets: at stage 7 each request makes three round trips through the kernel's network stack (client to Caddy, Caddy to Interlock, and Caddy to the app).
- **Connection churn** is not the cause. Caddy, Interlock and the app each opened 0.000 new connections a request. Established connections held steady at about 140 conntrack entries. The one case with churn was the deliberately small pool (0.38 a request, with system time up from 17.7% to 20.7%).
- **Conntrack** is a small cost. In the 60 most expensive symbols perf listed, the conntrack and netfilter functions (`nf_conntrack_tcp_packet`, `__nf_conntrack_find_get`, `nft_do_chain`) account for about 2.3 of the 12.8 points that perf named, against 3.3 for scheduler wake-ups and 2.6 for soft interrupts. The kernel's counters over the whole session show one insert failure and one drop, and 390 invalid packets. The perf sample is a single 20-second run and its listing is truncated, so this is an estimate.
- **The userland proxy** is already off on the servers, and switching it on cost 4% (inside the spread). Perf's samples at stage 7, across all processes, were 51% in Caddy's binary, 32% in the kernel and 16% in the other processes' binaries.
- **Context switches** are 7.7 a request on the host at stage 7 (2.3 in Caddy, 3.0 in Interlock, 2.0 in the app), rising to 34.7 for a page, where Caddy alone has 16.8.
- **Cgroup throttling** was zero for every container; a 0.5 CPU limit on the gateway was never reached.

**Inference.** The system CPU is mostly the cost of moving a small request across several loopback-like hops through the kernel's network stack on one core: each hop is several system calls on each side, a pair of soft-interrupt passes, and a scheduler wake-up. Removing a hop (the unix socket and loopback rows) helps by about the size of that hop's kernel work, 10% to 13%. Nothing here points to a misconfiguration.

## What I did not measure

- **HAProxy**: only nginx was run as the control.
- **ML-DSA-87 verification in Circuit.** The dual-signing stage measured the gateway signing both algorithms; the Circuit stages verified the Ed25519 assertion only.
- **Caddy's own runtime profile at 2,600 requests a second** specifically: the Caddy profile was taken at stage 7 (about 1,300) and at stage 11, not at stage 6.
- **Real browsers**: a mix of connection reuse, HTTP/2 and resumption is not reproduced. The two extremes (all persistent, or all fresh) are bounds.
- **The 12,213 a second for Interlock alone** was taken with the generator on the same core, so the true figure is higher.
- **Cost per configuration** is allocated by load-seconds, not billed.

## What to change, ranked

The ranking weighs the measured or expected gain against the risk to the security boundaries: Caddy as the only public listener, Interlock as a separate process, apps trusting only the gateway's headers, immediate revocation, signed identity, network isolation, auditability, and failing closed. I have not recommended anything that weakens one of them, and I have added no runtime dependency. Where a change lives is named in each item, using the Backbar names.

1. **Keep clients on persistent, resumed connections, and keep it that way (Machine).**
   Gain, measured: a fresh TLS connection every request is three times the cost of a reused one. Risk: none to the boundaries. Action: check that nothing in the Caddy server settings shortens idle timeouts, that HTTP/2 stays on, and that the apps' fingerprinted assets stay cacheable (the scaffold already does this). Whether real browsers sit nearer the good end is inference.
2. **Guard the forward-auth pool size (Machine).**
   Gain, measured: it prevents a 27% loss, because a pool smaller than the concurrency opens a new connection for 38% of requests. The default of 32 is enough for this server. Risk: none. Action: a lint in the renderer's checks that a snippet does not set `keepalive_idle_conns_per_host` below 32, with Interlock's idle timeout above Caddy's (desk research, section 1, item 3).
3. **Reduce Circuit's per-request work for pages (Circuit).**
   Gain, measured then inferred: at stage 11 the app is 881 of 2,313 microseconds, a third of it in `text/template` and 8% in verifying the assertion. Halving the template cost would save about 165 microseconds (7%). A verified-assertion memo keyed on the exact assertion bytes and its expiry would save most of the verification (inference: about 70 microseconds) and keeps immediate revocation, because an assertion arrives only with a request that Interlock has just approved, so the memo never stands in for the revocation check. Risk: low for the memo, provided its key is the full assertion and it is bounded in size.
4. **Offer a Unix socket for the Caddy-to-Interlock hop only (Machine and Interlock; the owner decides).**
   Gain, measured: about 10% on the forward-auth stage (1,479 against 1,343), inside a spread of about 14% but consistent in two rounds. Risk, from the desk research (section 1, item 4): filesystem permissions replace network isolation for that one channel, `audit-compose.yml` would need a rule for it, and Interlock would need a listener on a socket. It should not extend to the apps. I would not do it for 10% alone.
5. **Evaluate replacing Caddy's proxy engine (Machine; the owner decides).**
   Gain, measured: the nginx control was 1.5 to 2.1 times as fast with a third of the proxy CPU. Risk: large and not a performance question. Caddy provides the certificate automation, the route renderer, the guards and the audit tooling the whole platform leans on. Preserving Caddy as the only public listener would not be affected, but the migration would. I recommend recording the number and not acting on it. HAProxy would need measuring first.

Other results that are not recommendations: Caddy 2.11.9 for the fixes (no speed difference); the reduced-field log (+4%, inside the spread, and it removes evidence); compression stays on (a 10% saving for six times the bytes).

### Do not do these

- **Do not cache Interlock's decision in Caddy.** It would remove the hop (about 210 microseconds, or 30% of the box's CPU at stage 7), and it is the largest available gain. It also breaks immediate revocation: a cached allow outlives a removal for the cache's lifetime. This is the design's central guarantee, so only the owner could redefine it (desk research, section 1, item 6).
- **Do not run Caddy or any app on the host network.** It gained 5% to 13% in this run, which is inside the spread, and it removes the per-app network isolation the audit relies on. Diagnostic only.
- **Do not weaken the log, or turn it off.** Logging off measured +13%, and reduced fields +4%. Both remove audit evidence. Diagnostic only.
- **Do not drop ML-DSA signing for speed.** It costs 16% of throughput at the gateway (1,131 to 950), and reducing the cryptography is a security decision, not a tuning one. Diagnostic only.
- **Do not move the authorisation into a Caddy module.** That puts credential handling inside the public listener and gives up the separate process (desk research, section 1, item 7).
- **Do not sample the audit log, or enable request buffering, or raise the pool well above the default** (desk research, section 2).

## Housekeeping, and keeping diagnostics apart

Every configuration that is a diagnostic (the host network, the loopback transport, the log off or reduced, compression off, the nginx control) is selected only by a named option of `bench/waterfall/sut/apply.sh`, writes into the benchmark's own `/srv/bench` tree on a disposable box, and shares no file with anything a production server reads. Nothing in `bench/` is referenced by the scaffold's roles, wrappers or checks. Both boxes were deleted and the deletion was confirmed with `drillbox list`, which reported no drill servers. The run cost US$0.22 (the ledger: US$0.08 for the `cpx12` and US$0.14 for the `cpx22`, four billed hours each). The scratch outputs were removed and no shared Go or Docker caches were pruned.

## Reproducing it

`bench/waterfall/run.sh` creates the two boxes, builds and ships the images and tools, and drives a run. `lg/driver.py` holds the stages, variants and repeat rounds; `sut/apply.sh` is the configuration switcher; `sut/snap.py` reads the counters; `summarise.py` turns the readings into tables; `export.py` writes the JSON. The run needs a Hetzner token stored by `drillbox store-token`. A full run takes about three and a half hours. `bench/waterfall/baseline.sh` is the short form, which runs five of the stages in three interleaved rounds at each release and compares them with the last release (docs/maintainers/drill-boxes.md). The decisions that followed from this page, to keep Caddy and the Docker bridge, are recorded in [Keeping Caddy and the Docker bridge](../decisions/proxy-engine-and-socket-transport.md), and `docker/check-caddy-pool.py` is the lint that guards items 1 and 2 above.

The figures for every stage, variant and run are in `bench/waterfall/results-2026-12-08.json`.
