## 2026-12-03 — Security updates install overnight

Auto-apply: no — on a busy server, run the play after that day's update run and its re-baseline have finished

Ubuntu installs its daily updates at 06:00 UTC plus up to an hour, which is
17:00–18:00 in Melbourne. Any package change then starts a full AIDE
re-baseline 20 minutes later, and on a single vCPU that held prod-reference-vps at
83–91% busy for half an hour every evening. Updates now install at 15:30 UTC
(02:30 AEDT, 01:30 AEST) plus up to 10 minutes. That is after the nightly AIDE
check, and the re-baseline finishes before the 17:00 UTC reboot window. Set
`common_apt_upgrade_schedule` and `common_apt_upgrade_random_delay` to change
it.

**Operator action:** none beyond the site play, which writes the timer drop-in.
Check it with `systemctl list-timers apt-daily-upgrade.timer`: the next run
should be at 15:30–15:40 UTC.

The timer catches up missed runs (`Persistent=true`), so on a running server
the play starts one update run straight away if the server's last run came
before the latest 15:30 UTC. Any package change then brings an AIDE
re-baseline 20 minutes later. On a busy single-vCPU server, run the play
after that day's 17:00–18:00 AEDT update and its re-baseline have finished;
the new schedule then has nothing to catch up. (Touching the timer's stamp
file does not prevent it: systemd keeps the last trigger time itself.)
