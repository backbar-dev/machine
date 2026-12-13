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

`bench/waterfall/run.sh` creates the two boxes, builds and ships the images and tools, and drives a run. `lg/driver.py` holds the stages, variants and repeat rounds; `sut/apply.sh` is the configuration switcher; `sut/snap.py` reads the counters; `summarise.py` produces the tables in this page; `export.py` writes the JSON. The run needs a Hetzner token stored by `drillbox store-token`. A full run takes about three and a half hours. `bench/waterfall/baseline.sh` is the short form, which runs five of the stages in three interleaved rounds at each release and compares them with the last release (docs/maintainers/drill-boxes.md). The decisions that followed from this page, to keep Caddy and the Docker bridge, are recorded in [Keeping Caddy and the Docker bridge](../decisions/proxy-engine-and-socket-transport.md), and `docker/check-caddy-pool.py` is the lint that guards items 1 and 2 above.

## Appendix: a table for each stage and variant

Each table is the last pass of that configuration, generated by `summarise.py`. The maximum is the median of every run, with the range; the p50 and p99 beside it are those of the last run.

### 1. Go net/http, direct on the host

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 24,770 req/s over 1 run (24,770 to 24,770); last run p50 1.21 ms, p99 3.8 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 19,820 req/s |
| At 300 req/s | p50 1.57 ms, p99 2.60 ms |
| CPU per request at 300 req/s (user + system, µs) | echo 173; dockerd 5; containerd 2; kernel network work not charged to a process 46; total 227 |
| CPU per request flat out (user + system, µs) | echo 40; kernel network work not charged to a process 1; total 40 |
| Host CPU flat out | user 32.1%, system 40.2%, soft interrupts 27.3%, steal 0.0%, idle 0.4% |
| Context switches per request flat out | host 0.03; echo 0.02 |
| Memory (resident) | echo 12 MB |
| System calls per request (strace -c -f, 300 req/s) | echo 9.6 |
| Load generator CPU during the flat-out run | 19.7 s over 20 s (two vCPUs available) |

### 2. In Docker, bridge, published port

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 19,899 req/s over 1 run (19,899 to 19,899); last run p50 1.54 ms, p99 4.1 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 15,920 req/s |
| At 300 req/s | p50 1.43 ms, p99 2.45 ms |
| CPU per request at 300 req/s (user + system, µs) | app 188; dockerd 2; containerd 2; kernel network work not charged to a process 77; total 270 |
| CPU per request flat out (user + system, µs) | app 49; kernel network work not charged to a process 1; total 50 |
| Host CPU flat out | user 27.9%, system 17.3%, soft interrupts 54.6%, steal 0.0%, idle 0.3% |
| Context switches per request flat out | host 0.03; app 0.02 |
| Memory (resident) | app 11 MB |
| New TCP connections opened per request (flat out) | app 0.000; conntrack entries 780 |
| System calls per request (strace -c -f, 300 req/s) | echo2 9.7 |
| Load generator CPU during the flat-out run | 14.8 s over 20 s (two vCPUs available) |

### 3. Behind Caddy, plain HTTP

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 4,003 req/s over 2 runs (3,509 to 4,497); last run p50 8.14 ms, p99 24.9 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 1,800 req/s |
| At 300 req/s | p50 1.84 ms, p99 3.46 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 491; app 157; dockerd 7; containerd 7; shim 2; kernel network work not charged to a process 112; total 777 |
| CPU per request flat out (user + system, µs) | caddy 222; app 54; kernel network work not charged to a process 8; total 285 |
| Host CPU flat out | user 61.0%, system 14.9%, soft interrupts 24.0%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 1.34; caddy 0.41; app 0.79 |
| Memory (resident) | caddy 56 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; app 0.000; conntrack entries 108 |
| System calls per request (strace -c -f, 300 req/s) | caddy 20.7; starterapp 10.4 |
| Load generator CPU during the flat-out run | 5.1 s over 20 s (two vCPUs available) |

### 4. With TLS

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 3,555 req/s over 2 runs (3,517 to 3,592); last run p50 7.92 ms, p99 23.8 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 1,410 req/s |
| At 300 req/s | p50 2.02 ms, p99 3.86 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 527; app 155; dockerd 7; containerd 2; shim 2; kernel network work not charged to a process 143; total 837 |
| CPU per request flat out (user + system, µs) | caddy 218; app 51; kernel network work not charged to a process 8; total 278 |
| Host CPU flat out | user 62.4%, system 13.9%, soft interrupts 23.6%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 1.35; caddy 0.43; app 0.79 |
| Memory (resident) | caddy 58 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; app 0.000; conntrack entries 129 |
| System calls per request (strace -c -f, 300 req/s) | caddy 20.9; starterapp 10.4 |
| Load generator CPU during the flat-out run | 5.7 s over 20 s (two vCPUs available) |

### 5. With security headers

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 3,285 req/s over 2 runs (3,207 to 3,364); last run p50 8.95 ms, p99 26.0 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 1,350 req/s |
| At 300 req/s | p50 2.16 ms, p99 3.95 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 596; app 174; dockerd 10; containerd 5; shim 2; kernel network work not charged to a process 101; total 887 |
| CPU per request flat out (user + system, µs) | caddy 247; app 55; kernel network work not charged to a process 9; total 312 |
| Host CPU flat out | user 60.5%, system 13.1%, soft interrupts 26.4%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 1.57; caddy 0.48; app 0.89 |
| Memory (resident) | caddy 59 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; app 0.000; conntrack entries 89 |
| System calls per request (strace -c -f, 300 req/s) | caddy 20.8; starterapp 10.5 |
| Load generator CPU during the flat-out run | 5.9 s over 20 s (two vCPUs available) |

### 5b. With compression (zstd, gzip)

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 3,067 req/s over 2 runs (2,732 to 3,402); last run p50 10.14 ms, p99 31.5 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 1,360 req/s |
| At 300 req/s | p50 2.15 ms, p99 4.20 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 596; app 157; dockerd 7; containerd 7; shim 2; kernel network work not charged to a process 134; total 903 |
| CPU per request flat out (user + system, µs) | caddy 291; app 64; kernel network work not charged to a process 10; total 366 |
| Host CPU flat out | user 64.3%, system 13.9%, soft interrupts 21.7%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 1.86; caddy 0.60; app 1.08 |
| Memory (resident) | caddy 62 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; app 0.000; conntrack entries 129 |
| System calls per request (strace -c -f, 300 req/s) | caddy 21.5; starterapp 10.7 |
| Load generator CPU during the flat-out run | 4.8 s over 20 s (two vCPUs available) |

### 6. With JSON access log (production preamble)

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 2,181 req/s over 4 runs (1,985 to 2,603); last run p50 15.10 ms, p99 42.1 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 1,040 req/s |
| At 300 req/s | p50 2.29 ms, p99 5.93 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 703; app 172; dockerd 10; containerd 5; kernel network work not charged to a process 145; total 1,033 |
| CPU per request flat out (user + system, µs) | caddy 406; app 79; dockerd 1; kernel network work not charged to a process 14; total 503 |
| Host CPU flat out | user 67.8%, system 14.1%, soft interrupts 18.0%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 2.56; caddy 0.86; app 1.47 |
| Memory (resident) | caddy 63 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; app 0.000; conntrack entries 124 |
| System calls per request (strace -c -f, 300 req/s) | caddy 23.1; starterapp 10.4 |
| Load generator CPU during the flat-out run | 3.9 s over 20 s (two vCPUs available) |

### 7. Interlock forward_auth, unsigned

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,321 req/s over 4 runs (1,252 to 1,401); last run p50 20.82 ms, p99 59.9 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 540 req/s |
| At 300 req/s | p50 2.67 ms, p99 6.22 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 900; auth 191; app 153; dockerd 5; containerd 2; shim 2; kernel network work not charged to a process 132; total 1,387 |
| CPU per request flat out (user + system, µs) | caddy 489; auth 119; app 82; dockerd 2; containerd 1; kernel network work not charged to a process 20; total 713 |
| Host CPU flat out | user 68.3%, system 17.1%, soft interrupts 14.5%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 7.73; caddy 2.33; auth 3.03; app 2.02 |
| Memory (resident) | caddy 66 MB; auth 40 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 139 |
| System calls per request (strace -c -f, 300 req/s) | caddy 30.0; auth 10.5; starterapp 10.7 |
| Load generator CPU during the flat-out run | 3.0 s over 20 s (two vCPUs available) |

### 8. Ed25519 signed identity

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,131 req/s over 4 runs (1,071 to 1,233); last run p50 28.04 ms, p99 78.5 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 690 req/s |
| At 300 req/s | p50 2.60 ms, p99 7.65 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 887; auth 256; app 158; dockerd 12; containerd 7; kernel network work not charged to a process 190; total 1,510 |
| CPU per request flat out (user + system, µs) | caddy 574; auth 189; app 100; dockerd 2; containerd 1; shim 1; kernel network work not charged to a process 33; total 899 |
| Host CPU flat out | user 70.9%, system 16.2%, soft interrupts 12.8%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.74; caddy 2.36; auth 3.57; app 2.30 |
| Memory (resident) | caddy 66 MB; auth 39 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 172 |
| System calls per request (strace -c -f, 300 req/s) | caddy 29.3; auth 12.2; starterapp 10.8 |
| Load generator CPU during the flat-out run | 2.5 s over 20 s (two vCPUs available) |

### 9. Ed25519 and ML-DSA-87

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 950 req/s over 2 runs (937 to 963); last run p50 31.23 ms, p99 81.0 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 560 req/s |
| At 300 req/s | p50 2.63 ms, p99 22.09 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 934; auth 389; app 189; dockerd 7; containerd 5; shim 7; kernel network work not charged to a process 136; total 1,667 |
| CPU per request flat out (user + system, µs) | caddy 649; auth 209; app 143; dockerd 3; containerd 2; shim 2; kernel network work not charged to a process 30; total 1,037 |
| Host CPU flat out | user 68.6%, system 16.7%, soft interrupts 14.6%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 9.52; caddy 2.40; auth 3.71; app 2.77 |
| Memory (resident) | caddy 67 MB; auth 48 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 133 |
| System calls per request (strace -c -f, 300 req/s) | caddy 32.0; auth 13.5; starterapp 14.2 |
| Load generator CPU during the flat-out run | 2.3 s over 20 s (two vCPUs available) |

### 10a. Circuit app, assertion not checked

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 938 req/s over 2 runs (921 to 956); last run p50 31.67 ms, p99 77.9 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 550 req/s |
| At 300 req/s | p50 2.93 ms, p99 26.32 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 955; auth 269; app 240; dockerd 110; containerd 5; shim 81; kernel network work not charged to a process 160; total 1,820 |
| CPU per request flat out (user + system, µs) | caddy 585; auth 178; app 154; dockerd 43; containerd 1; shim 47; kernel network work not charged to a process 36; total 1,043 |
| Host CPU flat out | user 69.4%, system 18.6%, soft interrupts 11.8%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 16.81; caddy 2.65; auth 3.95; app 4.04 |
| Memory (resident) | caddy 66 MB; auth 40 MB; app 27 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 143 |
| System calls per request (strace -c -f, 300 req/s) | caddy 18.1; auth 12.4; starterapp 13.4 |
| Load generator CPU during the flat-out run | 2.2 s over 20 s (two vCPUs available) |

### 10. Circuit app verifies the signature

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 747 req/s over 4 runs (694 to 773); last run p50 41.51 ms, p99 98.4 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 540 req/s |
| At 300 req/s | p50 3.26 ms, p99 94.07 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 944; auth 262; app 406; dockerd 85; containerd 5; shim 87; kernel network work not charged to a process 179; total 1,967 |
| CPU per request flat out (user + system, µs) | caddy 696; auth 199; app 270; dockerd 48; containerd 2; shim 52; kernel network work not charged to a process 45; total 1,313 |
| Host CPU flat out | user 70.2%, system 18.4%, soft interrupts 11.3%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 20.33; caddy 8.01; auth 4.10; app 1.98 |
| Memory (resident) | caddy 67 MB; auth 40 MB; app 28 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 110 |
| System calls per request (strace -c -f, 300 req/s) | caddy 24.6; auth 12.2; starterapp 13.7 |
| Load generator CPU during the flat-out run | 2.0 s over 20 s (two vCPUs available) |

### 11. Indexed SQLite read, HTML page

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 419 req/s over 4 runs (370 to 444); last run p50 66.88 ms, p99 194.5 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 270 req/s |
| At 300 req/s | p50 4.36 ms, p99 453.48 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 1,164; auth 262; app 1,075; dockerd 89; containerd 7; shim 82; kernel network work not charged to a process 151; total 2,830 |
| CPU per request flat out (user + system, µs) | caddy 1,012; auth 210; app 881; dockerd 64; containerd 4; shim 64; kernel network work not charged to a process 79; total 2,313 |
| Host CPU flat out | user 71.0%, system 18.2%, soft interrupts 10.7%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 34.73; caddy 16.81; auth 4.10; app 6.29 |
| Memory (resident) | caddy 76 MB; auth 39 MB; app 28 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 148 |
| System calls per request (strace -c -f, 300 req/s) | caddy 29.4; auth 9.8; starterapp 11.1 |
| Load generator CPU during the flat-out run | 1.8 s over 20 s (two vCPUs available) |

### 12. Durable SQLite write

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 295 req/s over 4 runs (273 to 331); last run p50 108.02 ms, p99 404.3 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 130 req/s |
| At 300 req/s | p50 1,038.26 ms, p99 2,559.34 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 1,043; auth 274; app 973; dockerd 80; containerd 7; shim 75; kernel network work not charged to a process 265; total 2,717 |
| CPU per request flat out (user + system, µs) | caddy 1,138; auth 271; app 1,090; dockerd 82; containerd 8; shim 81; kernel network work not charged to a process 252; total 2,922 |
| Host CPU flat out | user 53.0%, system 19.0%, soft interrupts 7.7%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 55.46; caddy 19.63; auth 5.30; app 11.45 |
| Memory (resident) | caddy 68 MB; auth 39 MB; app 28 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 143 |
| System calls per request (strace -c -f, 300 req/s) | caddy 25.0; auth 7.4; starterapp 23.1 |
| Load generator CPU during the flat-out run | 1.3 s over 20 s (two vCPUs available) |

### Stage 7 again (variant baseline)

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,272 req/s over 4 runs (1,179 to 1,351); last run p50 24.29 ms, p99 64.8 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 760 req/s |
| At 300 req/s | p50 2.56 ms, p99 5.74 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 837; auth 178; dockerd 5; containerd 7; shim 5; kernel network work not charged to a process 279; total 1,310 |
| CPU per request flat out (user + system, µs) | caddy 530; auth 132; dockerd 1; containerd 1; shim 2; kernel network work not charged to a process 119; total 785 |
| Host CPU flat out | user 68.0%, system 17.7%, soft interrupts 14.3%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 8.53; caddy 2.56; auth 3.25 |
| Memory (resident) | caddy 66 MB; auth 40 MB; app 8 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 161 |
| Load generator CPU during the flat-out run | 2.6 s over 20 s (two vCPUs available) |

### Docker userland proxy on

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,207 req/s over 4 runs (1,091 to 1,219); last run p50 28.17 ms, p99 88.0 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 550 req/s |
| At 300 req/s | p50 2.65 ms, p99 23.38 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 873; auth 186; app 148; dockerd 7; containerd 7; shim 5; kernel network work not charged to a process 157; total 1,383 |
| CPU per request flat out (user + system, µs) | caddy 611; auth 146; dockerd 2; containerd 2; shim 2; kernel network work not charged to a process 146; total 909 |
| Host CPU flat out | user 67.7%, system 17.8%, soft interrupts 13.7%, steal 0.0%, idle 0.8% |
| Context switches per request flat out | host 8.64; caddy 2.54; auth 3.24 |
| Memory (resident) | caddy 66 MB; auth 39 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; conntrack entries 172 |
| Load generator CPU during the flat-out run | 2.4 s over 20 s (two vCPUs available) |

### Caddy on the host network

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,305 req/s over 4 runs (1,099 to 1,396); last run p50 28.38 ms, p99 72.5 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 550 req/s |
| At 300 req/s | p50 2.47 ms, p99 17.96 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 911; auth 205; app 158; dockerd 12; containerd 7; shim 5; kernel network work not charged to a process 173; total 1,470 |
| CPU per request flat out (user + system, µs) | caddy 613; auth 150; app 103; dockerd 2; containerd 2; shim 1; kernel network work not charged to a process 38; total 909 |
| Host CPU flat out | user 72.0%, system 20.5%, soft interrupts 7.4%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.42; caddy 2.48; auth 3.19; app 2.23 |
| Memory (resident) | caddy 66 MB; auth 40 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 167 |
| Load generator CPU during the flat-out run | 2.4 s over 20 s (two vCPUs available) |

### Upstream keep-alive 512 idle connections

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,228 req/s over 4 runs (1,175 to 1,346); last run p50 27.04 ms, p99 66.7 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 590 req/s |
| At 300 req/s | p50 2.50 ms, p99 36.34 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 917; auth 196; app 156; dockerd 40; containerd 38; shim 5; kernel network work not charged to a process 239; total 1,590 |
| CPU per request flat out (user + system, µs) | caddy 577; auth 140; app 98; dockerd 2; containerd 2; shim 2; kernel network work not charged to a process 31; total 851 |
| Host CPU flat out | user 69.0%, system 17.3%, soft interrupts 13.7%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 8.36; caddy 2.49; auth 3.19; app 2.22 |
| Memory (resident) | caddy 66 MB; auth 40 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 174 |
| Load generator CPU during the flat-out run | 2.5 s over 20 s (two vCPUs available) |

### Access log off

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,379 req/s over 4 runs (1,343 to 1,531); last run p50 22.25 ms, p99 64.2 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 540 req/s |
| At 300 req/s | p50 2.51 ms, p99 16.09 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 813; auth 200; app 150; dockerd 7; containerd 5; shim 2; kernel network work not charged to a process 156; total 1,333 |
| CPU per request flat out (user + system, µs) | caddy 486; auth 134; app 92; dockerd 2; containerd 1; shim 2; kernel network work not charged to a process 27; total 745 |
| Host CPU flat out | user 66.6%, system 17.6%, soft interrupts 15.9%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 7.79; caddy 2.25; auth 3.10; app 2.03 |
| Memory (resident) | caddy 65 MB; auth 40 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 170 |
| Load generator CPU during the flat-out run | 2.8 s over 20 s (two vCPUs available) |

### Compression off

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,262 req/s over 4 runs (1,168 to 1,312); last run p50 26.96 ms, p99 69.1 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 820 req/s |
| At 300 req/s | p50 2.35 ms, p99 12.91 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 865; auth 193; app 153; dockerd 10; containerd 2; shim 5; kernel network work not charged to a process 172; total 1,400 |
| CPU per request flat out (user + system, µs) | caddy 575; auth 141; app 100; dockerd 2; containerd 2; shim 2; kernel network work not charged to a process 35; total 855 |
| Host CPU flat out | user 67.0%, system 17.2%, soft interrupts 15.8%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.37; caddy 2.46; auth 3.17; app 2.19 |
| Memory (resident) | caddy 62 MB; auth 39 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 145 |
| Load generator CPU during the flat-out run | 2.8 s over 20 s (two vCPUs available) |

### Log off, compression off, keep-alive 512

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,449 req/s over 4 runs (1,009 to 1,532); last run p50 18.86 ms, p99 55.9 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 610 req/s |
| At 300 req/s | p50 2.50 ms, p99 6.22 ms |
| CPU per request at 300 req/s (user + system, µs) | caddy 733; auth 183; app 137; dockerd 7; containerd 5; shim 2; kernel network work not charged to a process 153; total 1,220 |
| CPU per request flat out (user + system, µs) | caddy 427; auth 120; app 81; dockerd 1; containerd 1; shim 1; kernel network work not charged to a process 21; total 653 |
| Host CPU flat out | user 65.4%, system 16.7%, soft interrupts 17.9%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 7.32; caddy 2.13; auth 2.95; app 1.84 |
| Memory (resident) | caddy 60 MB; auth 39 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 177 |
| Load generator CPU during the flat-out run | 3.4 s over 20 s (two vCPUs available) |

### Upstream keep-alive 8 idle connections

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 932 req/s over 1 run (932 to 932); last run p50 31.77 ms, p99 86.9 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 420 req/s |
| CPU per request flat out (user + system, µs) | caddy 687; auth 173; app 122; dockerd 33; containerd 2; shim 1; kernel network work not charged to a process 54; total 1,072 |
| Host CPU flat out | user 63.9%, system 20.7%, soft interrupts 15.3%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 11.43; caddy 3.01; auth 3.85; app 2.51 |
| Memory (resident) | caddy 66 MB; auth 39 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.383; auth 0.000; app 0.000; conntrack entries 10107 |
| Load generator CPU during the flat-out run | 2.1 s over 20 s (two vCPUs available) |

### Literal gateway address in the guards

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,102 req/s over 1 run (1,102 to 1,102); last run p50 28.30 ms, p99 72.4 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 500 req/s |
| CPU per request flat out (user + system, µs) | caddy 619; auth 150; app 104; dockerd 2; containerd 2; shim 2; kernel network work not charged to a process 30; total 907 |
| Host CPU flat out | user 68.8%, system 17.0%, soft interrupts 14.2%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 8.45; caddy 2.51; auth 3.21; app 2.25 |
| Memory (resident) | caddy 66 MB; auth 40 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 158 |
| Load generator CPU during the flat-out run | 2.4 s over 20 s (two vCPUs available) |

### Gateway container limited to 0.5 CPU

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,184 req/s over 1 run (1,184 to 1,184); last run p50 26.72 ms, p99 70.0 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 530 req/s |
| CPU per request flat out (user + system, µs) | caddy 577; auth 140; app 97; dockerd 2; containerd 1; shim 2; kernel network work not charged to a process 24; total 844 |
| Host CPU flat out | user 69.4%, system 16.7%, soft interrupts 13.9%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.33; caddy 2.48; auth 3.19; app 2.22 |
| Memory (resident) | caddy 66 MB; auth 39 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 139 |
| Load generator CPU during the flat-out run | 2.5 s over 20 s (two vCPUs available) |

### Reduced-field access log

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,315 req/s over 4 runs (1,261 to 1,357); last run p50 23.44 ms, p99 62.9 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 790 req/s |
| CPU per request flat out (user + system, µs) | caddy 521; auth 128; app 88; dockerd 2; containerd 2; shim 2; kernel network work not charged to a process 20; total 762 |
| Host CPU flat out | user 68.7%, system 17.0%, soft interrupts 14.3%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.02; caddy 2.42; auth 3.11; app 2.10 |
| Memory (resident) | caddy 65 MB; auth 39 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 143 |
| Load generator CPU during the flat-out run | 2.7 s over 20 s (two vCPUs available) |

### encode minimum_length 2048

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,283 req/s over 1 run (1,283 to 1,283); last run p50 24.06 ms, p99 65.2 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 580 req/s |
| CPU per request flat out (user + system, µs) | caddy 528; auth 128; app 90; dockerd 2; containerd 1; kernel network work not charged to a process 30; total 779 |
| Host CPU flat out | user 66.8%, system 16.7%, soft interrupts 16.5%, steal 0.0%, idle 0.0% |
| Context switches per request flat out | host 8.11; caddy 2.40; auth 3.11; app 2.09 |
| Memory (resident) | caddy 62 MB; auth 39 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 158 |
| Load generator CPU during the flat-out run | 3.1 s over 20 s (two vCPUs available) |

### Stage 7 on Caddy 2.11.7

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,252 req/s over 4 runs (1,078 to 1,286); last run p50 28.71 ms, p99 76.7 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 490 req/s |
| CPU per request flat out (user + system, µs) | caddy 634; auth 152; app 106; dockerd 2; containerd 2; shim 2; kernel network work not charged to a process 29; total 926 |
| Host CPU flat out | user 69.5%, system 16.3%, soft interrupts 14.2%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.66; caddy 2.57; auth 3.27; app 2.31 |
| Memory (resident) | caddy 66 MB; auth 40 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 109 |
| Load generator CPU during the flat-out run | 2.4 s over 20 s (two vCPUs available) |

### Stage 7 on Caddy 2.11.9

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,256 req/s over 4 runs (1,004 to 1,354); last run p50 30.30 ms, p99 82.5 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 600 req/s |
| CPU per request flat out (user + system, µs) | caddy 677; auth 161; app 114; dockerd 4; containerd 2; shim 1; kernel network work not charged to a process 36; total 994 |
| Host CPU flat out | user 68.4%, system 17.1%, soft interrupts 14.4%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.79; caddy 2.61; auth 3.28; app 2.34 |
| Memory (resident) | caddy 67 MB; auth 40 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 143 |
| Load generator CPU during the flat-out run | 2.5 s over 20 s (two vCPUs available) |

### Dummy forward-auth (trivial Go handler)

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,315 req/s over 3 runs (1,120 to 1,371); last run p50 27.96 ms, p99 73.3 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 500 req/s |
| CPU per request flat out (user + system, µs) | caddy 630; auth 113; app 107; dockerd 2; containerd 2; shim 1; kernel network work not charged to a process 36; total 892 |
| Host CPU flat out | user 67.6%, system 17.4%, soft interrupts 14.9%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 8.43; caddy 2.61; auth 3.00; app 2.24 |
| Memory (resident) | caddy 66 MB; auth 12 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 143 |
| Load generator CPU during the flat-out run | 2.5 s over 20 s (two vCPUs available) |

### Dummy forward-auth, access log off

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,249 req/s over 1 run (1,249 to 1,249); last run p50 25.40 ms, p99 63.0 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 750 req/s |
| CPU per request flat out (user + system, µs) | caddy 553; auth 112; app 104; dockerd 2; containerd 1; shim 2; kernel network work not charged to a process 26; total 800 |
| Host CPU flat out | user 66.2%, system 17.8%, soft interrupts 15.9%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 7.96; caddy 2.43; auth 2.97; app 2.11 |
| Memory (resident) | caddy 65 MB; auth 12 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 134 |
| Load generator CPU during the flat-out run | 2.7 s over 20 s (two vCPUs available) |

### Dummy and echo over unix sockets

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,463 req/s over 3 runs (1,261 to 1,494); last run p50 20.45 ms, p99 76.6 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 950 req/s |
| CPU per request flat out (user + system, µs) | caddy 492; auth 84; app 80; dockerd 2; shim 1; kernel network work not charged to a process 133; total 792 |
| Host CPU flat out | user 73.1%, system 19.2%, soft interrupts 7.7%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 10.51; caddy 3.58; auth 3.64; app 2.72 |
| Memory (resident) | caddy 66 MB; auth 12 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 100 |
| Load generator CPU during the flat-out run | 2.7 s over 20 s (two vCPUs available) |

### Dummy and echo on host loopback (diagnostic)

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,525 req/s over 3 runs (1,519 to 1,580); last run p50 18.32 ms, p99 55.4 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 710 req/s |
| CPU per request flat out (user + system, µs) | caddy 461; auth 80; app 74; containerd 1; shim 1; kernel network work not charged to a process 15; total 632 |
| Host CPU flat out | user 72.9%, system 19.8%, soft interrupts 7.3%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 7.47; caddy 2.47; auth 2.79; app 1.98 |
| Memory (resident) | caddy 64 MB; auth 12 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 120 |
| Load generator CPU during the flat-out run | 3.2 s over 20 s (two vCPUs available) |

### Dummy and echo over h2c

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 1,399 req/s over 3 runs (1,341 to 1,597); last run p50 18.63 ms, p99 52.4 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | - req/s |
| CPU per request flat out (user + system, µs) | caddy 420; auth 95; app 90; dockerd 1; containerd 1; shim 1; kernel network work not charged to a process 17; total 626 |
| Host CPU flat out | user 67.8%, system 16.8%, soft interrupts 15.4%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 5.94; caddy 1.71; auth 2.27; app 1.64 |
| Memory (resident) | caddy 135 MB; auth 12 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.000; auth 0.000; app 0.000; conntrack entries 18314 |
| Load generator CPU during the flat-out run | 2.9 s over 20 s (two vCPUs available) |

### nginx auth_request, no access log (control)

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 2,818 req/s over 1 run (2,818 to 2,818); last run p50 10.77 ms, p99 26.3 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 1,690 req/s |
| CPU per request flat out (user + system, µs) | caddy 194; auth 73; app 72; kernel network work not charged to a process 14; total 354 |
| Host CPU flat out | user 38.7%, system 33.5%, soft interrupts 27.8%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 5.6; caddy 1.42; auth 1.78; app 1.73 |
| Memory (resident) | caddy 14 MB; auth 12 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.002; auth 0.000; app 0.000; conntrack entries 343 |
| Load generator CPU during the flat-out run | 4.7 s over 20 s (two vCPUs available) |

### nginx auth_request, JSON access log (control)

| Measure | Value |
|---|---|
| Maximum throughput (32 connections, flat out) | median 2,032 req/s over 1 run (2,032 to 2,032); last run p50 15.15 ms, p99 32.4 ms |
| Highest rate with p99 under 50 ms (steps of 10% of maximum) | 1,520 req/s |
| CPU per request flat out (user + system, µs) | caddy 224; auth 79; app 78; dockerd 46; shim 50; kernel network work not charged to a process 15; total 492 |
| Host CPU flat out | user 39.3%, system 37.7%, soft interrupts 23.0%, steal 0.0%, idle 0.1% |
| Context switches per request flat out | host 12.64; caddy 2.46; auth 2.20; app 2.15 |
| Memory (resident) | caddy 13 MB; auth 12 MB; app 12 MB |
| New TCP connections opened per request (flat out) | caddy 0.002; auth 0.000; app 0.000; conntrack entries 247 |
| Load generator CPU during the flat-out run | 4.0 s over 20 s (two vCPUs available) |

## Appendix: every configuration, all runs

### Stage 7 variants (Interlock unsigned, 1 KiB echo app)

| Configuration | Max req/s | Change from baseline | Req/s at p99 under 50 ms | CPU per request flat out (µs) | Proxy | Gateway | App | New connections to upstreams per request | Throttled periods, gateway |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| Stage 7 again (variant baseline) | 1,272 (1,179 to 1,351, 4 runs) | +0% | 760 | 785 | 530 | 132 | - | caddy 0.000 | 0 |
| Docker userland proxy on | 1,207 (1,091 to 1,219, 4 runs) | -5% | 550 | 909 | 611 | 146 | - | caddy 0.000 | 0 |
| Caddy on the host network | 1,305 (1,099 to 1,396, 4 runs) | +3% | 550 | 909 | 613 | 150 | 103 | caddy 0.000 | 0 |
| Upstream keep-alive 512 idle connections | 1,228 (1,175 to 1,346, 4 runs) | -3% | 590 | 851 | 577 | 140 | 98 | caddy 0.000 | 0 |
| Access log off | 1,379 (1,343 to 1,531, 4 runs) | +8% | 540 | 745 | 486 | 134 | 92 | caddy 0.000 | 0 |
| Compression off | 1,262 (1,168 to 1,312, 4 runs) | -1% | 820 | 855 | 575 | 141 | 100 | caddy 0.000 | 0 |
| Log off, compression off, keep-alive 512 | 1,449 (1,009 to 1,532, 4 runs) | +14% | 610 | 653 | 427 | 120 | 81 | caddy 0.000 | 0 |
| Upstream keep-alive 8 idle connections | 932 (1 run) | -27% | 420 | 1,072 | 687 | 173 | 122 | caddy 0.383 | 0 |
| Literal gateway address in the guards | 1,102 (1 run) | -13% | 500 | 907 | 619 | 150 | 104 | caddy 0.000 | 0 |
| Gateway container limited to 0.5 CPU | 1,184 (1 run) | -7% | 530 | 844 | 577 | 140 | 97 | caddy 0.000 | 0 |
| Reduced-field access log | 1,315 (1,261 to 1,357, 4 runs) | +3% | 790 | 762 | 521 | 128 | 88 | caddy 0.000 | 0 |
| encode minimum_length 2048 | 1,283 (1 run) | +1% | 580 | 779 | 528 | 128 | 90 | caddy 0.000 | 0 |

### Dummy forward-auth, transports and the nginx control

| Configuration | Max req/s | Change from baseline | Req/s at p99 under 50 ms | CPU per request flat out (µs) | Proxy | Gateway | App | New connections to upstreams per request | Throttled periods, gateway |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| Dummy forward-auth (trivial Go handler) | 1,315 (1,120 to 1,371, 3 runs) | +0% | 500 | 892 | 630 | 113 | 107 | caddy 0.000 | 0 |
| Dummy forward-auth, access log off | 1,249 (1 run) | -5% | 750 | 800 | 553 | 112 | 104 | caddy 0.000 | 0 |
| Dummy and echo over unix sockets | 1,463 (1,261 to 1,494, 3 runs) | +11% | 950 | 792 | 492 | 84 | 80 | caddy 0.000 | 0 |
| Dummy and echo on host loopback (diagnostic) | 1,525 (1,519 to 1,580, 3 runs) | +16% | 710 | 632 | 461 | 80 | 74 | caddy 0.000 | 0 |
| Dummy and echo over h2c | 1,399 (1,341 to 1,597, 3 runs) | +6% | - | 626 | 420 | 95 | 90 | caddy 0.000 | 0 |
| nginx auth_request, no access log (control) | 2,818 (1 run) | +114% | 1,690 | 354 | 194 | 73 | 72 | caddy 0.002 | 0 |
| nginx auth_request, JSON access log (control) | 2,032 (1 run) | +54% | 1,520 | 492 | 224 | 79 | 78 | caddy 0.002 | 0 |

### Spread of the headline numbers

| Stage | Flat-out runs | Max req/s, range | Rate tried for p99 under 50 ms | p99 at that rate over its runs (ms) |
|---|---:|---|---:|---|
| 6. With JSON access log (production preamble) | 3 | 1,985 to 2,293 (median 2,070) | 1,040 | 9.2 to 15.2 |
| 7. Interlock forward_auth, unsigned | 3 | 1,252 to 1,401 (median 1,296) | 540 | 8.4 to 42.7 |
| 8. Ed25519 signed identity | 3 | 1,071 to 1,233 (median 1,111) | 690 | 25.5 to 61.4 |
| 10. Circuit app verifies the signature | 3 | 694 to 760 (median 734) | 540 | 40.1 to 1310.2 |
| 11. Indexed SQLite read, HTML page | 3 | 370 to 432 (median 407) | 270 | 42.1 to 201.0 |
| 12. Durable SQLite write | 3 | 273 to 299 (median 292) | 130 | 27.0 to 465.8 |
