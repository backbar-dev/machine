---
title: Caddy performance, a literature review
summary: Desk research on how to make the Caddy front door cheaper per request, ranked by effect and by risk to the security model, written before the waterfall was measured.
weight: 91
lastmod: 2026-12-08
---



Desk research only. Nothing was run or changed. "FACT" means a statement taken from the cited source. "INFERENCE" means my reasoning from facts, and is not sourced. Where I found nothing, I say so.

## 0. What the measurements already tell us (INFERENCE)

Converting the measured rates to CPU time per request (1 / req/s):

| Setup | req/s | approx. cost per request |
|---|---|---|
| Plain Go | 24,800 | 40 us |
| In Docker | 19,900 | 50 us |
| Behind Caddy, HTTP | 4,500 | 222 us |
| With TLS | 3,500 | 286 us |
| Plus headers and logging | 2,600 | 385 us |
| Plus forward_auth | 1,350 | 741 us |

- One Caddy hop costs about 170 us over the bare container. The forward_auth hop adds about 356 us, which is roughly one more full proxied request. That fits the idea that each Caddy-to-container hop costs about the same, and that the auth call is simply a second proxy hop plus Interlock's own work.
- TLS adds about 64 us per request on keep-alive connections. Headers plus logging add about 100 us. Both are smaller than the proxy hop itself.
- On one vCPU the load generator, Caddy and the apps all share the same core, so these figures are throughput of the whole box, not of Caddy alone. The profiling agent should confirm where the CPU goes (see section 4).

## 1. Ranked candidate changes

Ranking weighs the expected size of the effect, how well it is sourced, and the risk to the security model.

### 1. Run the newest Caddy 2.11.x patch release (Machine)

- Effect. FACT: the release notes list fewer allocations in request hot paths, encoding negotiation and the reverse proxy in v2.11.6 (#7847, #7903, #7911, #7925, #7926, #7936); faster reverse proxy header handling in v2.11.8 (#8025); faster TLS handshakes in v2.11.7 (#8010); and fewer allocations in path cleaning and header rewriting in v2.11.9 (#7842). Source: https://github.com/caddyserver/caddy/releases. The notes give no throughput numbers, so the size of the gain is unknown. INFERENCE: it is free to try and cheap to measure, so do it first.
- Security risk. None beyond normal image pinning. Keep the digest pin and let Renovate propose the bump.
- Lives in: Machine (the pinned Caddy image).

### 2. Cut the logging cost: filter fields and drop what is not used (Machine, base Caddyfile)

- Effect. FACT: Caddy's own documentation says logging uses a zero-allocation library, so emitting logs adds almost no overhead (https://caddyserver.com/docs/logging). FACT, contrary anecdote: a user's pprof profile on 1 vCPU showed the zap logger using "a noticeable share" of CPU even at error level (https://caddy.community/t/cpu-usage-is-high/23398); the percentage was in an image I could not read. The documented access-log record includes full request and response header maps and TLS details (same logging page), so JSON encoding of those maps is the likely cost. INFERENCE: a `format filter` that deletes `request>headers`, `resp_headers`, and `request>tls` would shrink the record and the encoder work. I found no published benchmark of the saving, so the profiling agent must measure it.
- The filter syntax is documented: `format filter { <field> delete; <field> ip_mask ...; <field> cookie {...} }` (https://caddyserver.com/docs/caddyfile/directives/log).
- Security risk. Auditability. Deleting header maps removes evidence (for example the Remote-* identity headers, if those are logged). Keep status, method, host, uri, client_ip, duration and the user id. Note that deleted fields cannot be recovered later. Do not delete the cookie-redaction filters that already protect secrets; add deletes, do not replace them.
- Do not use sampling for the audit log. FACT: sampling keeps the first N entries per interval and then every Mth (https://caddyserver.com/docs/caddyfile/directives/log), so it drops records and breaks auditability. Sampling is acceptable only for a separate, non-audit logger, if one exists.
- Lives in: Machine (base Caddyfile and shared log snippet).

### 3. Make sure the forward_auth upstream connection is pooled and sized (Machine shared snippet, or Interlock guard catalogue)

- Effect. FACT: forward_auth is a preset that expands to a reverse_proxy block with a GET rewrite and handle_response, and "any reverse_proxy subdirectives" can be used inside it (https://caddyserver.com/docs/caddyfile/directives/forward_auth). FACT: the page says nothing about connection reuse. FACT: the http transport defaults are keepalive 2m, keepalive_idle_conns unlimited, keepalive_idle_conns_per_host 32 (https://caddyserver.com/docs/caddyfile/directives/reverse_proxy). FACT: turning keepalive off makes every request open a new connection and send `Connection: close` (https://caddy.community/t/proxy-pre-warmed-connections-understanding-keepalive/3453, as summarised by search; I did not open the thread). INFERENCE: because each forward_auth is its own reverse_proxy handler it has its own pool, and with defaults it should already reuse connections. The risk is the opposite: Interlock closing idle connections sooner than Caddy's 2 minutes, which the docs warn can produce "connection reset" and 502s on non-idempotent requests (reverse_proxy page). So the action is to verify reuse, not to assume it is missing.
- Also relevant. FACT: a maintainer-era thread found that raising keepalive limits to 100k made no latency difference at 100 connections (https://caddy.community/t/caddy-v2-reverse-proxy-performance-tuning-options/6393). So expect little from raising the pool limits.
- Security risk. Low. Keep Interlock's idle timeout above Caddy's keepalive (for example Interlock 120 s or more, Caddy 90 s) so a reset never turns into a fail-open or a confusing failure. A reset must still be fail-closed (Caddy returns 502, not the app).
- Lives in: Machine (shared forward_auth snippet, transport block) and Interlock (its server IdleTimeout).

### 4. Move Caddy-to-container hops to Unix sockets (Machine plus Circuit, with app and Interlock changes)

- Effect. FACT: Caddy documents `unix//path` upstreams and `unix+h2c//path` (https://caddyserver.com/docs/caddyfile/directives/reverse_proxy). FACT, one anecdote: caddyserver/caddy issue #6751 (Caddy 2.8.4) found chained TCP proxy hops lost throughput with almost no CPU used, and Unix sockets removed the degradation; the maintainer's conclusion was that the problem was TCP overhead in the system's network stack, not Caddy (https://github.com/caddyserver/caddy/issues/6751). That test was large-file downloads on a 10 Gbps host, so it is not comparable to small requests per second. A blog write-up of the same issue gives no before/after numbers for the fix (https://twistingtwists.github.io/byte_vault/from-tcp-to-unix-sockets-caddy-performance-case-study). I found no published benchmark of small-request throughput over a Unix socket versus a Docker bridge.
- Expected effect (INFERENCE): the bridge costs something per hop (see section 3.5 below), and a socket skips the veth, bridge, NAT and conntrack path. For a 1 vCPU box the saving might be tens of microseconds per hop, which is small next to Caddy's ~170 us. Worth measuring, not worth assuming.
- Security risk. Real. It changes the network isolation model: today each app is reachable only over its private proxy bridge. A shared socket volume makes filesystem permissions the isolation. Mounting a socket directory into both Caddy and the app, with non-root users, `read_only`, and per-app socket directories mounted only into Caddy and that one app, can preserve the one-app-one-channel property. Interlock's socket must be readable only by Caddy. It also breaks the stated rule that Caddy shares a generated network with each app, and the audit-compose check would need rewriting.
- Lives in: Circuit (generated route uses `unix//run/sockets/<app>/app.sock`), Machine (volumes and the renderer), and each app (listen on a socket). This is an architecture change; it needs the owner's decision, not a unilateral change.

### 5. Disable Docker's userland proxy; consider conntrack settings (Machine, host plays)

- Effect. FACT: Docker's host driver page says host mode "avoids NAT and creates no userland proxy per port" (https://docs.docker.com/engine/network/drivers/host/). FACT: CIS Docker benchmark 2.16 says hairpin NAT is preferred because it improves performance, and the proxy can be disabled with `"userland-proxy": false` in daemon.json (https://tenable.com/audits/items/CIS_Docker_v1.7.0_L1_Docker_Linux.audit:e491740f5720e3870d7e0c5ce4e5b137). The userland proxy only matters for published ports (80/443 on Caddy), and only for traffic that is not already rewritten by iptables, such as connections from the host itself. INFERENCE: for external traffic through Caddy the effect is probably small; the proxy matters mostly for loopback and hairpin cases. This is probably already set, since the repo follows CIS Docker; the profiling agent should check.
- Security risk. None; CIS recommends it.
- Lives in: Machine (host hardening, daemon.json).

### 6. Cache Interlock's positive decisions inside Caddy (Interlock plus Machine; highest effect, highest risk)

- Effect. The forward_auth hop is about 48 percent of per-request cost in the measurements (inference from section 0). A cache removes most of it for repeat requests. FACT: a community user did this with the `caddyserver/cache-handler` module, by routing forward_auth through a separate cached site and stripping the upstream Cache-Control header (https://caddy.community/t/caching-forward-auth-responses/30577). The thread gives no performance numbers. I found no benchmark of any Caddy auth-cache.
- Security risk. High. It conflicts with "immediate revocation": a cached allow outlives a sign-out or removal for the cache lifetime (that user used `stale 10m`). Cache-key mistakes can hand one user's decision to another, since the key must include the session cookie. Stripping Cache-Control overrides the auth service's own intent. Any cache must have a very short lifetime (a few seconds), key on the full session cookie, cache only 2xx, never serve stale, and be purged on revoke, which Caddy's cache handler may not support. Because the human cost of the revocation guarantee is the design's main selling point, I recommend not doing this unless the revocation window is deliberately redefined by the owner.
- Lives in: Interlock (the guard catalogue and its cache headers) and Machine (a custom Caddy build, which also adds a third-party module to the supply chain).

### 7. Replace forward_auth with an in-process Caddy module (Interlock reimplemented as a Caddy plugin)

- Effect. This removes the second hop entirely, so it is the largest possible saving (up to the ~356 us measured, INFERENCE). FACT: caddy-security (AuthCrunch) is an in-process plugin that validates JWT/PASETO tokens with an `authorize` keyword (https://github.com/irishismyname/caddy-security, a mirror; the search summary did not give benchmark numbers). I found no published benchmark comparing it with forward_auth. FACT: the Gately page is not such a benchmark (see section 5).
- Security risk. High. It abandons "Interlock as a separate process". Auth code then runs inside the internet-facing TLS terminator, so a bug in it exposes the certificates and every upstream. Revocation needs shared state (a signed token alone cannot be revoked until it expires), so it cannot be both stateless and immediate. It would also need a custom Caddy build.
- Lives in: a new Caddy module plus Machine. Not recommended; included for completeness.

### 8. Small, low-risk Caddy tuning to test (Machine)

These each have thin support, so treat them as experiments:
- Transport read_buffer and write_buffer. FACT: they default to 4 KB and a community member measured 1 or 2 KB buffers giving about 41k versus 37k req/s on a static file test (https://caddy.community/t/seeking-performance-suggestions-for-optimized-caddyfile/17052). That test was static files on a laptop, so it may not transfer to proxying.
- `encode` only on types that benefit, and with a larger minimum_length. FACT: minimum_length defaults to 512 bytes and the default match already limits to text-like types (https://caddyserver.com/docs/caddyfile/directives/encode). FACT: Caddy 2.11.4 now prefers zstd and br over gzip (release notes). INFERENCE: on small JSON responses most are under 512 bytes already, so the saving is small; on HTML and JSON over a few KB, compression is real CPU on one core. If the apps' large responses are already compressed or are fingerprinted static assets, serve them precompressed. I found no Caddy documentation for a `precompressed` option on `encode`; it exists on `file_server` only, which Backbar does not use in front of apps (I did not verify the file_server page).
- Do not enable flush_interval -1 or request/response buffering. FACT: buffering is described as inefficient and to be avoided (reverse_proxy page). The defaults are already the cheap choice for small responses.
- Turn off anything optional per request: metrics are not in the base Caddy per the JSON docs fetched, so if `metrics` is enabled it should be off. FACT: an old thread reports per-handler metrics were costly (issue #4644, cited in the 17052 thread); I did not verify whether that still holds.
- Lives in: Machine.

### 9. Container runtime settings (Machine for Caddy; Interlock and apps for their own images)

- GOMAXPROCS. FACT: since Go 1.25, when go.mod says 1.25 or higher, GOMAXPROCS defaults to the cgroup CPU limit if lower than the core count, is rechecked periodically and rounds fractions up (https://go.dev/blog/container-aware-gomaxprocs). On a 1 vCPU host the host count is already 1, so there is no effect unless the VPS grows. Caveat FACT: without a CPU limit it still uses the host's count. Caddy's official image is built with a recent Go; check its version, since the default depends on go.mod of the main module (caddy's go.mod), not the toolchain alone (INFERENCE; I did not verify caddy's go.mod).
- GOMEMLIMIT and GOGC. FACT: Go's GC guide recommends a memory limit for a program that is the only consumer of a fixed container reservation, with 5-10 percent headroom, and warns that setting GOGC=off with a limit is wrong when other programs share the memory (https://go.dev/doc/gc-guide). Doubling GOGC roughly halves GC CPU and roughly doubles heap overhead (same page). INFERENCE: Backbar's boxes are 2 GB with many containers, so a modest GOGC rise (for example 200) on Caddy, Interlock and apps, with GOMEMLIMIT set under each container's mem_limit, trades a few tens of MB for less GC CPU. Caddy has no official guidance; its profiling page only says to reduce allocations if GC dominates and found that bufio buffers were half of memory in its example (https://caddyserver.com/docs/profiling). The profiling agent should check the GC share before changing anything. Memory is the scarce resource on this box (see the 2026-08 OOM history in the repo's notes), so any GOGC rise needs a measured memory check.
- Security risk. None.
- Lives in: Machine (Caddy service environment), Interlock and each app (their compose environment).

### 10. Go net/http server settings for Interlock and the apps (Interlock, apps)

- Effect. I could not retrieve the field semantics from pkg.go.dev (the fetch truncated before the Server fields). FACT from what I did retrieve: Server.Protocols can enable unencrypted HTTP/2 in recent Go (https://pkg.go.dev/net/http#Server). FACT: Caddy documents h2c upstreams but says h2c "does not use Go's default HTTP transport and cannot be combined with other features" (reverse_proxy page). INFERENCE: HTTP/1.1 with keep-alive between Caddy and a small handler is the sensible default; h2c multiplexing helps with many concurrent requests on one connection but adds framing cost per small request, and Caddy's h2c path uses a separate transport. I found no benchmark showing h2c is faster for small requests. I do not recommend it without a measurement.
- Keep IdleTimeout above Caddy's keepalive (see item 3), keep ReadHeaderTimeout set (it is a security control against slow-header attacks, not a speed setting), and avoid per-request allocations in Interlock's verify handler (for example parse the cookie once, avoid fmt, reuse buffers). These are general Go practice; I have no source specific to this stack.
- Security risk. Low, provided timeouts are not removed.
- Lives in: Interlock and the apps (and the app kit if one exists).

### 3.5 Docker bridge overhead, for context (not a change in itself)

- FACT: Percona measured sysbench tps with direct 282,780, host-mode server 280,622 (0.99), bridge server 250,104 (0.88), bridge client and server 235,052 (0.83), on two physical servers over 10 Gb with a round-trip-heavy workload; the author called it a worst case and could not say whether the cause was Docker or the Linux bridge (https://www.percona.com/blog/testing-docker-multi-host-network-performance/).
- FACT: a qperf comparison found host mode about 15 percent higher bandwidth and 14 percent lower latency on one machine (search summary of https://yangwwei.github.io/2017/11/22/docker-network-tests.html; I did not open it).
- The Backbar figure of 24,800 to 19,900 (20 percent) for Docker alone is consistent with these, which suggests the bridge and NAT path is a real but second-order cost. INFERENCE only.
- I found no source isolating conntrack or userland-proxy cost.
- Host networking for Caddy alone would drop one NAT hop for inbound traffic, but it removes network isolation between Caddy and the host and conflicts with ports on the host (https://docs.docker.com/engine/network/drivers/host/). It also stops Caddy sharing per-app bridge networks, so it breaks the design. Not recommended.

## 2. Things NOT to do

1. Do not cache auth decisions in Caddy without the owner redefining the revocation promise. A cached allow outlives a revoke (item 6).
2. Do not move auth into a Caddy plugin. It puts credential-handling code in the public listener and gives up the separate process (item 7).
3. Do not use host networking for Caddy or any app. It removes the per-app network isolation the audit relies on, for a gain of tens of microseconds (section 3.5).
4. Do not sample the audit access log. Sampling discards records (item 2).
5. Do not turn on request or response buffering, or flush_interval -1, as a speed-up. The docs say buffering is inefficient (item 8).
6. Do not rely on placeholder (dynamic) upstreams to save work. FACT: the docs note active health checks do not run for dynamic upstreams and recommend a dynamic upstream module instead (reverse_proxy page). Literal upstreams are the cheaper and more predictable form; I found no benchmark of the cost difference.
7. Do not set GOGC=off with a memory limit on this box. The GC guide says not to when memory is shared with other programs, and a thrashing GC is worse than a crash (https://go.dev/doc/gc-guide).
8. Do not treat gately.cn's figures as evidence for Backbar. See section 5.
9. Do not raise keepalive pool limits expecting a gain. The only measurement found showed none (item 3).
10. Do not remove ReadHeaderTimeout or similar timeouts to gain speed.

## 3. Reading the gately.cn benchmark critically (section 4 of your questions)

Source: https://gately.cn/docs/guide/benchmarks. All FACT unless marked.

- It is a vendor benchmark, run by the author of Gately, a competing all-in-one product.
- Hardware: Intel i5-13500T host, a Debian 13 VM with 8 vCPUs, the tested program pinned to 2 vCPUs, origin nginx on 2, load generator on 4. Backbar has 1 vCPU shared by everything, so absolute numbers are not comparable.
- Configuration: host-network Docker, TLS 1.3 with an ECDSA certificate, a 1 KB origin response, access logs off, 20-second runs, median of 3. Backbar runs a bridge network with logging on, so the comparison omits two of Backbar's measured costs.
- Caddy 2.11.9 reached 22,871 req/s over HTTPS keep-alive on that setup, against 85,434 for nginx and 83,953 for HAProxy. nginx had upstream keep-alive tuning and the others used defaults, as the page itself states.
- Authentication: "Caddy + Authelia" reached 7,141 req/s against Gately's 26,726 (built-in session check) and nginx + Authelia 14,291. This is the closest analogue to Backbar's forward_auth, and it shows the same pattern: the external-auth path roughly cost a third of Caddy's proxy rate (22,871 to 7,141). But Authelia's session verification differs from Interlock's, so the ratio is only indicative (INFERENCE).
- It shows no in-process Caddy auth module, so it says nothing about section 7 of the candidate list.
- It reports no per-request CPU or latency, so it cannot separate Caddy's cost from the load generator's.

Use: it supports the claim that Caddy is slower than nginx and HAProxy as a plain proxy, and that an external auth hop costs a lot. It does not support any specific fix.

## 4. Comparable published stacks (question 7)

- I did not find a controlled benchmark of Caddy, nginx and HAProxy over TLS on a 1 vCPU VPS. The nearest items are:
  - FACT, unverified provenance: a Traefik forum thread quoting a Reddit run with nginx 25,427, Caddy 14,930, Traefik 18,291, HAProxy 25,880 req/s (https://community.traefik.io/t/traefik-performance-lags-behind-nginx-and-caddy/28919). Hardware and TLS use are not stated.
  - FACT: a Caddy community report of 6 vCPU, 13-15k direct, 10-11k with TLS, about 5k through Caddy at about 200-250 percent CPU, and HAProxy using 120-150 percent in the same scenario; no maintainer diagnosis (https://caddy.community/t/reverse-proxy-overhead-issue/33838). Its direct-to-TLS-to-proxy sequence (13-15k, 10-11k, 5k) resembles Backbar's ordering, which supports the idea that the proxy hop is the main cost rather than TLS.
  - FACT: a 2019 maintainer remark that the v2 proxy had not been optimised yet, and that on a laptop he reached over 100k req/s with default configs for both Caddy and nginx (https://caddy.community/t/caddy-v2-reverse-proxy-performance-tuning-options/6393 and https://caddy.community/t/seeking-performance-suggestions-for-optimized-caddyfile/17052). That figure is for static responses and is not a proxy figure.
- TLS cost: FACT, one anecdote: a maintainer said high CPU in the TLS stack "isn't often normal" and suggested ECDSA certificates and checking for hardware acceleration (https://caddy.community/t/cpu-usage-is-high/23398). INFERENCE: check Backbar uses ECDSA (Caddy's default for managed certificates) and that keep-alive and TLS session resumption work; the 64 us TLS step on keep-alive suggests handshakes are not the issue in the benchmark, but a real browser mix has more new connections than a wrk run.
- I found no documented performance regression in Caddy 2.10 or 2.11 on the GitHub issue tracker. The search tool could not list the issue tracker directly, so this is "not found", not "does not exist". The release notes above show only improvements.

## 5. Measurements the profiling agent should add

1. CPU profile of Caddy under the 2,600 and 1,350 req/s cases (admin endpoint /debug/pprof/profile?seconds=30, https://caddyserver.com/docs/profiling), with `top -runtime` to separate GC from handler code, and a `-diff_base` comparison before and after each change.
2. The split between Caddy, Interlock, the app and the load generator CPU (for example `docker stats` or cgroup cpu.stat per container) so the single vCPU is accounted for.
3. Logging on versus off, and with the header maps deleted by `format filter`, with everything else equal (item 2).
4. Connection counts: the number of new TCP connections per second from Caddy to Interlock and to the app during the run (`ss -s`, or conntrack counters), to confirm forward_auth reuses connections (item 3). New connections per second should be near zero in steady state.
5. Caddy version sweep: the current pinned 2.11.x patch versus the newest 2.11.9 on the same rig (item 1).
6. A direct Interlock test, bypassing Caddy, to learn Interlock's own ceiling and per-request allocations (Go benchmark or pprof on Interlock). If Interlock alone sustains far more than 1,350, the cost is the hop; if not, it is Interlock's handler.
7. A bridge versus Unix socket comparison on a single hop only (a throwaway test route), before any architecture decision (item 4).
8. GC share: `GODEBUG=gctrace=1` for Caddy and Interlock under load, and RSS at GOGC 100 versus 200 (item 9).
9. TLS: run once with HTTP/1.1 keep-alive and once with a fresh connection per request, so handshake cost is measured separately from per-request encryption.
10. Check that userland-proxy is already disabled, and the nf_conntrack count and drops during the run (`conntrack -S`).

## 6. Gaps and cautions

- Several search-tool summaries are second-hand (the Docker network tests and the keepalive thread); I marked those. The pkg.go.dev fetch did not reach the Server field documentation, so nothing in this report depends on ReadHeaderTimeout semantics beyond common practice.
- I found no published benchmark of any of: forward_auth connection behaviour, an in-process auth module versus forward_auth, Unix sockets versus a bridge for small requests, JSON log encoding cost in Caddy, or h2c versus HTTP/1.1 for small upstream requests. These are the places where measuring beats reading.
