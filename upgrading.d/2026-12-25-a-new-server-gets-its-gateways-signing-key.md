## 2026-12-25 — A new server gets its gateway's signing key

Auto-apply: yes

`scripts/new-server run` and `bash scripts/setup.sh gateway-keys` now give a
sign-in gateway that has no keys yet an `AUTH_SIGNING_KEY`, and write its
public line into `apps/auth/signing-keys.pub`. A gateway that already has its
keys is left as it is. On a computer that sets up a new server,
`scripts/new-server` now asks for OpenSSL 1.1.1 or later, and
`scripts/new-server setup-laptop` installs it on macOS.

The image pin check in the server CI now warns, and still passes, when the
gateway in `apps/auth/docker-compose.yml` differs from the one with which this
version of Machine was tested. The warning says what to do.
