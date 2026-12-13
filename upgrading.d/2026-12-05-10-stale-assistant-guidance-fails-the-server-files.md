## 2026-12-05 — Stale assistant guidance fails the server-files check

`check-server-files.sh` now reads a server's `CLAUDE.md` and `AGENTS.md` and
fails on phrases from the retired model: plaintext `.env` files set to mode
600 on the server, `/opt/deploy` as a clone that pulls, `git pull
--recurse-submodules`, and the docs range `01`–`12`. An assistant reads that
file first and would otherwise write plaintext secrets on the server. The
check names each phrase and why it is stale.

Auto-apply: no — rewrite the named parts of CLAUDE.md (or AGENTS.md) for SOPS and the release tree, using server-instance-template's CLAUDE.md as the reference, before the bump's CI can pass.

**Operator actions.** Run `bash scaffold/scripts/server/check-server-files.sh`
after bumping the pointer. If it reports `stale:` lines, rewrite those parts
of the guidance and commit them with the bump; `--fix` cannot write a
server's own guidance.
