## 2026-12-08 — Ring branches let a server take scaffold changes some days later

Auto-apply: yes

The scaffold now keeps two ring branches, `ring-3` and `ring-7`, which a
daily workflow moves forward to the newest commit on `main` whose release
GitHub published at least 3 or 7 days earlier. A server that names a ring in its
`.gitmodules` (`branch = ring-7` under `[submodule "scaffold"]`) receives
scaffold bumps from that branch instead of `main`. The preset
`renovate/image-waits.json5` gives third-party image digests a 3-day wait.
Nothing changes on a server until its repository opts in. The rings were
removed on 2026-12-19; see that day's note.
