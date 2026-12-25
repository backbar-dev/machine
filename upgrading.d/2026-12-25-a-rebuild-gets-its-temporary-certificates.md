## 2026-12-25 — A rebuild gets its temporary certificates at the first try

Auto-apply: yes

During a rebuild, Caddy serves the sites with temporary certificates of its
own. Its cleaning of the storage at the start could delete a certificate that
was just being saved, and that site then answered no TLS connection for a
minute. The cleaning is now off in this mode only. A server with its real
certificates keeps the cleaning.

`run-caddy.sh` has changed, so the next deploy recreates the Caddy container
once.
