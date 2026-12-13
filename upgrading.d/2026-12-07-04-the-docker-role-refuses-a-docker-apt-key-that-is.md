## 2026-12-07 — The docker role refuses a Docker apt key that is not Docker's

Auto-apply: yes

The docker role fetched Docker's apt signing key over HTTPS and trusted it
without checking it. It now reads the key's fingerprint and refuses any key
other than Docker's published one
(`9DC8 5822 9FC7 DD38 854A E2D8 8D81 803C 0EBF CD88`,
`docker_apt_key_fingerprint`). The key already on a server is checked; nothing
is downloaded again.

**If the play stops.** The server applies this itself. If the play stops at "Refuse a Docker apt
key that is not Docker's", treat the server's key as suspect: remove
`/etc/apt/keyrings/docker.asc`, run the play again, and if the fingerprint
still differs, check Docker's installation page before changing
`docker_apt_key_fingerprint`.

**Update, 2026-12-08.** The server applies this itself in the nightly window, under the access guard (docs/12, "The access guard").
