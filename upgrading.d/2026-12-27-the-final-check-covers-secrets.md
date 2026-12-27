## 2026-12-27 — The final check covers secrets

Auto-apply: yes

- For a server whose repository holds encrypted secrets,
  `post-provision-smoke-test.sh` now also checks that the server's age key
  exists and only root can read it (mode `0400`), that
  `vps-secrets-render --check` passes, registry logins included, and that no plaintext copy of a settings
  file (`*.env.bak*` or `*-env.bak-*`) is left in `/root`, `/home`, `/opt` or
  `/etc/restic`. The first two fail the check. A copy left behind is a warning,
  and fails it under `--strict`, which lists each copy. The check prints file
  names and never a value. It does not cover `secrets/host/`.
- If your repository has encrypted secrets and the server has none, the check
  says that it did not check them.
- The check runs on your own computer, so nothing on the server changes.

**Operator actions.** None. If the check names a plaintext copy, make sure that
its values are in the encrypted settings, and delete the copy.
