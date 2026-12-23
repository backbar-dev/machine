## 2026-12-23 — A new server can wait for its DNS records

Auto-apply: yes

The host play installs `vps-dns-arrival`, and `vps-container-watch.service`
runs it every five minutes. It does nothing unless
`/etc/vps-scaffold/dns-waiting` exists, and it refuses to make that file on a
server that has already deployed. An existing server has nothing to do.
