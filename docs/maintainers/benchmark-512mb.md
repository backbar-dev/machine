# The 512 MB benchmark

Backbar's stated goal is a server of 512 MB of memory, costing US$3 to US$5 a
month, that serves about 500 people. This benchmark measures what such a
server does with a real stack on it. It is maintainer tooling, run from a
laptop, and it is deterministic: no model takes part.

The run makes two drill boxes (see [drill-boxes.md](drill-boxes.md)). The
server under test is a `cpx12`, the smallest type drillbox allows, with one
shared vCPU and 2 GB. Machine's own plays harden it as they harden a real
server. It then boots with `mem=512M` on the kernel's command line, so the
kernel itself sees 512 MB and the page cache, the kernel's structures, Docker
and the host's services all share that. The load comes from the second box, a
`cpx22`, with k6.

The server runs a throwaway Theatre made by `theatre.sh`: Machine's Caddy
service, Interlock as the gateway, two copies of Gas's starter app (named
`bench1` and `bench2`, each with its own SQLite database) and Monitor, which is
also a Gas app. Sessions are seeded into the gateway's database, so every
signed-in request goes through Caddy's forward_auth to Interlock and on to the
app, which checks the gateway's signed identity (`GATEWAY_ASSERTION=enforce`).

## Running it

You need Go, `gh`, `ssh` and Python 3 here, a Hetzner token stored with
`drillbox store-token`, and checkouts of Interlock (`backbar-dev/interlock`) and Gas
(`backbar-dev/gas`).

```bash
INTERLOCK_SRC=~/path/to/vps-scaffold-auth GAS_SRC=~/path/to/vps-app-template \
  scripts/benchmark-512mb/run.sh reports/benchmark-512mb-$(date +%Y%m%d)
python3 scripts/benchmark-512mb/summarise.py report reports/benchmark-512mb-<date>
```

The phases are `prepare boxes setup cap stack idle load hold collect down`, and
`run.sh OUTDIR PHASE...` runs some of them. Provisioning takes about twenty
minutes, and the load steps about fifteen. Both boxes bill by the started
hour, so the run costs about US$0.15. `drillbox spend` shows the month's
total, and `drillbox list` must show no `bench512` box afterwards; the `down`
phase deletes them, and the boxes' TTL of four hours is the backstop.

Two optional phases compare the same box with one thing changed. `uncap` removes
the memory limit and reboots, and `tune` (with `BENCH_VARIANT=caddy-memlimit` or
`trim-host`) gives Caddy a Go memory limit, and for `trim-host` also stops
multipathd and atop. Run the steps after either with `BENCH_TAG=<letter>
BENCH_APPEND=1 BENCH_WARM=1 BENCH_RATES="..."`, which adds them to the same
`steps.tsv` under their own names.

`BENCH_RATES` sets the requests a second to try, `BENCH_STEP` how many seconds
each lasts, `BENCH_PEOPLE` how many sessions are seeded (500), and `BENCH_MEM`
the kernel limit.

## What the steps do

`k6/mix.js` sends requests at a fixed arrival rate, whether or not earlier
ones have been answered. Each request is one person's action, drawn from a
mix: 55% the notes page (the page and its list of the latest 50 notes), 10%
a form post, 20% an app's landing page, 5% its privacy page and 10% a page of
Monitor. The first two go through the gateway. The run stops at the first
step where the p95 of all requests passes one second, more than 1% fail, or
k6 could not start more than 1% of its iterations. `summarise.py` turns the
steps into tables, and states how many people each rate stands for at a
request every 10, 30 and 60 seconds.

## What the numbers do not show

- The load is open-loop with at most a few thousand virtual users, each with
  its own connection, so it does not model a browser's connection pool.
- COOKIE_INSECURE is on, so the gateway's log mail backend can be used and the
  session cookie has its plain name; nothing else changes.
- The images are built on the server before the memory limit, because a real
  server pulls its images from a registry and does not compile them.
- The drill box's vCPU is shared, and the host may not be quiet. Repeat a run
  before relying on one figure.
