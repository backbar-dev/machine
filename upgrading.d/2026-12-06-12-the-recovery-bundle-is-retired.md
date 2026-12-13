## 2026-12-06 — The recovery bundle is retired

Auto-apply: yes

Every server keeps its recovery set in SOPS, so the encrypted recovery
bundle is gone from the scaffold: `make-recovery-bundle.sh`, `restore.sh`'s
bundle mode and `--list`, the helpers that copied plaintext env files onto
the box over SSH, and the smoke test's bundle check. `restore.sh` reads only
the SOPS recovery set (the tracked inventory with `secrets/host/`, or
`secrets/recovery.sops`, and `secrets/backup/`); `--from-sops` is still
accepted and is now the default. Given a bundle file or `--list`, it stops
and says the bundle is retired. The smoke test's "Recovery set" check now
passes on a tracked inventory as well as on `secrets/recovery.sops`. Nothing
on a server changes.

**Operator actions.** With the pointer bump, run
`bash scripts/check-server-files.sh --fix`, which deletes the
`scripts/make-recovery-bundle.sh` shim, and commit. An old bundle file kept
offsite can be destroyed once the server's SOPS recovery set has been
checked with the recovery key.
