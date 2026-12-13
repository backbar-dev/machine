## 2026-12-06 — restore.sh re-keys every server rule, names each file's type, and connects with the inventory key

Auto-apply: yes

The rebuild drill on 2026-12-06 stopped `restore.sh` in several places, and
this entry fixes each of them. Nothing on a server changes; the changes are to the
laptop scripts and the docs.

- The re-key now puts the new server key on every rule in `.sops.yaml` except
  the recovery rule, so a repo with a `secrets/host/` rule no longer stops
  with "expected one general secrets rule". The old server key is replaced
  wherever it appears, and the abbreviated key in the header comment is
  updated with it. `provision.sh` uses the same step.
- `sops updatekeys` is given each file's type: `dotenv` for an env file and
  `binary` for a whole file. Without it, sops refused every `.env.sops` file.
- Every SSH call from `restore.sh`, and the smoke test it runs at the end,
  uses the inventory's `ansible_ssh_private_key_file`. The smoke test takes a
  new `--identity <file>` option for this.
- `restore.sh --root-key <file>` bootstraps a box whose provider gave a root
  key rather than a root password. The deploy account still receives
  `deploy_user_public_key`, or the public half of the inventory key when the
  inventory sets none.
- `restore.sh --dry-run` now previews every stage on a fresh clone, reading
  `ansible/inventory.yml` without decrypting anything.
- `restore.sh` checks for `/etc/restic/config.env` after the first deploy
  rather than after the backup play. On a SOPS server the backup role leaves
  `/etc/restic` to the deploy, which renders it from `secrets/backup/`, so a
  rebuild used to stop at stage 6.

**Operator actions.** None. Anyone who re-keys by hand should use the loop in
docs/03 Step 8, which names the type for each file.
