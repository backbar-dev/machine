## 2026-12-08 — The Caddy access log rolls at 50 MiB and is not compressed

Auto-apply: yes

The renderer now sets Caddy's access log to roll at 50 MiB, keep 20 rolled
files and leave them uncompressed, where it rolled at 20 MiB, kept 12 files
and compressed each with gzip. Compressing a rolled file stalled requests for
up to a second under load. The `caddy_logs` volume can now hold about 1 GiB
in the worst case, where it held about 50 MiB, and the hourly log export
still ships every entry (docs/08, "Caddy access log"). The pointer bump
re-renders `.generated/caddy/apps.caddy`, and the deploy recreates Caddy. No
operator action is needed.
