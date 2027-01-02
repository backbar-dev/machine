# Handing an estate over

Everything a successor needs is in two places: the server repository, and
one password-manager vault that the organisation owns. Handing the estate
over therefore takes two steps.

1. Share the vault with the successor.
2. Make the successor an owner of the GitHub organisation. If the
   predecessor cannot do this, the successor signs in with the owner login in
   the vault and does it themselves.

The successor then removes the predecessor's access:

1. Remove the predecessor from the vault's sharing and from the GitHub
   organisation.
2. Change the password and second factor of each login in the vault, because
   the predecessor may have kept a copy.
3. Replace every secret that the server makes for itself, following the
   rule in [docs/13-secrets.md](13-secrets.md) that a retired or exposed key
   means rotating every secret it could decrypt. The successor does this by
   hand for now. A script to do it, `scripts/rotate.sh`, is planned and not built.
4. Replace the signing key and the admin SSH key, and put the new ones in
   the vault.

Before handing over one of several servers, the predecessor runs
`bash scripts/setup.sh replace-recovery-key` in that server's repository, and
deletes `ADMIN_SSH_KEY_B64`, `SIGNING_SSH_KEY_B64` and `OWNER_AGE_KEY_B64` from
`secrets/recovery.sops` with `sops unset`. The shared recovery key, and the
predecessor's own signing and owner keys, would otherwise open the servers that
the predecessor keeps.

Nothing else should be needed. Anything that is needed is a gap in the
platform, and the handover drill (docs/maintainers/handover-drill.md) exists
to find it.

## The vault

The vault holds the same fixed items in every Backbar estate. The worked
example uses 1Password, and any password manager that can share a vault
works the same way. Give each item a title that starts with "Backbar – ", so
the items are easy to find.

| Item | What it holds |
|---|---|
| `recovery-age-key` | The age recovery key, which opens every secret in the repository. |
| `github-owner` | The GitHub organisation owner's login and its two-factor codes. |
| `registrar` | The domain registrar's login. |
| `dns` | The DNS provider's login, which may be the registrar's. |
| `vps-provider` | The VPS provider's login, which also opens the server's console. |
| `cloud-admin` | The cloud account's root or administrator login (AWS), for backups, logs and email. |
| `signing-key` | The deploy signing key, an SSH key listed in `deploy_allowed_signers`. |
| `admin-ssh-key` | The SSH key for the server's admin account. |
| `gateway-admin` | The sign-in gateway administrator's login and its TOTP. |
| `ntfy` | The ntfy account or topic that receives the server's alerts. |

Every other credential is either in the repository's SOPS files, which the
recovery key opens, or belongs to an app's outside account, which the app
declares (below).

`vault.yaml` at the root of the server repository records which vault the
estate uses, who it is shared with, and the title of each fixed item. It may
also give an `op://` reference, a renewal date and whether automatic renewal
is on. It never holds a value. Start from `scaffold/docs/templates/vault.yaml`.

Three more lists in `vault.yaml` complete the register:

- `domains` names each domain the estate depends on. A domain whose registry
  publishes an expiry needs only its name. A `.au` name also needs a
  `renews:` date, because auDA publishes none.
- `secrets` names the credential-like settings in every `*.sops` file under
  `secrets/` other than an app's `.env.sops` (`secrets/host/`,
  `secrets/backup/`, `secrets/registry/`), and any whole-file secret by its
  path.
- `workflow_secrets` names each GitHub Actions secret that a workflow in
  `.github/workflows/` uses, other than `GITHUB_TOKEN`.

## Each app declares its accounts

An app that uses an outside account, such as an LLM API or a supplier's
feed, declares it in `apps/<app>/accounts.yaml` in the server repository.
Start from `scaffold/docs/templates/accounts.yaml`. Each account gives the
provider, what the app uses it for, the settings in
`secrets/apps/<app>/.env.sops` that hold the credential, whether the
organisation or a person owns it and pays for it, and the title of its vault
item. `generated` lists the secrets the server makes for the app, such as a
signing key or a database password, which no outside account backs.

An app built with Circuit will declare the first three of these
(provider, purpose and settings) in an `accounts:` block in its `app.yaml`,
beside `outbound:`, and the kit will carry them into the image's declaration
label. The deploy's declaration check (docs/04) will then warn when the
image declares an account that `apps/<app>/accounts.yaml` does not list. The
owner, the payer and the vault item stay in the server repository, because
they are the organisation's facts rather than the app author's. The kit's
half is not built yet.

## The check

```bash
python3 scaffold/scripts/server/check-ownership.py              # warnings only
python3 scaffold/scripts/server/check-ownership.py --register   # the register, then the results
python3 scaffold/scripts/server/check-ownership.py --json       # for a monitor
python3 scaffold/scripts/server/check-ownership.py --enforce-secret-register   # secret findings fail
```

The register is built from `vault.yaml` and every `accounts.yaml`, so nobody
writes or maintains it by hand. The server's CI runs the check through
`check-server-files.sh`. A fault in the files, or anything that looks like a
credential's value, fails CI. Everything else is a warning.

| Code | What it means |
|---|---|
| `no-vault-file`, `missing-vault-item` | `vault.yaml` is missing, or names no vault item for a fixed item. |
| `single-holder` | The vault is shared with fewer than two people. |
| `no-totp` | `vault.yaml` does not record that the gateway administrator's item holds its TOTP. |
| `undeclared-secret` | A credential-like setting in `secrets/apps/<app>/.env.sops` is in neither an account's settings nor `generated`, or one in any other `*.sops` file under `secrets/` is not under `secrets` in `vault.yaml`. |
| `undeclared-workflow-secret` | A workflow uses `secrets.NAME`, and `workflow_secrets` in `vault.yaml` does not list it. |
| `domain-needs-renews` | A `.au` domain has no `renews:` date. |
| `no-vault-item` | A declared account names no vault item. |
| `held-by-person`, `unknown` | A person owns or pays for an account, or nobody has recorded who does. |
| `missing-setting` | A declared setting is not in the app's secrets file. |
| `expired`, `renewal-due` | A renewal date has passed, or falls within 30 days (7 when it renews automatically). |
| `not-reviewed`, `review-stale` | Nobody has recorded checking the vault against `vault.yaml`, or the last check was more than a year ago. |

The check reads key names from the SOPS files as text and never decrypts
anything. A whole-file secret has no key names, so its path stands for it.

## What watches the register

Three scheduled workflows in `backbar-dev/machine` send an ntfy alert, using
the repository's `NTFY_URL` and `NTFY_TOKEN` secrets:

| Watch | What it compares | Alerts when |
|---|---|---|
| `webflow-key-watch.yml`, weekly | The key at `https://github.com/web-flow.gpg` with `deploy_github_webflow_fingerprints` | The two differ, or a listed key expires within 60 days. |
| `domain-expiry-watch.yml`, weekly | RDAP's expiration event (or `renews:` for a `.au` name) for each domain in `docs/external-dependencies.yaml` | A domain expires within 60 days, has no published expiry and no `renews:`, or its RDAP server has been unreachable for 7 days. |
| `moved-tag-review.yml`, daily | Renovate pull requests that move an Actions tag | One has waited 7 days. |

These three watch this platform repository itself: `docs/external-dependencies.yaml`
lists backbar.run, which is the platform's own domain. A server's domains and
register are watched on the server (below), because the public workflow cannot
read a private server repository.

## What watches a server's register

`vps-ownership-watch.timer` runs weekly on every server (notify role,
`notify_ownership_watch_enabled`). It reads the deployed release's `vault.yaml`
and runs the scaffold's two checks, `domain-expiry-watch.py` for the `domains:`
list and `check-ownership.py` for the register, then sends one ntfy alert when
something needs a person. A domain within 60 days of expiry, and a register
date that has passed or falls due, are sent every week while they stand.
Every other finding, and any fault in `vault.yaml` or an `accounts.yaml`, is
sent when it first appears and again every 28 days. A release with no
`vault.yaml` has nothing to watch and sends nothing. The result of each run is
in `/var/lib/vps-notify/ownership-watch/status.json`, and `vps-job-freshness`
alerts when the timer has not succeeded for nine days. Monitor does not yet
publish these counts, and nothing watches a card's expiry, because no vault
field records one.

`python3 scripts/domain-expiry-watch.py --file vault.yaml` runs the domain
check against a server's own `vault.yaml` from any computer.

## Proposed: the laptop holds nothing

This part is a design only. The tools could read each secret from the vault
at the moment they need it, so that no key lives on a laptop. It would take
four changes:

- **The age key.** sops accepts the key in the `SOPS_AGE_KEY` environment
  variable, so each command could run with
  `SOPS_AGE_KEY="$(op read 'op://…/Recovery age key/private key')"`. The
  scripts would need to accept that instead of insisting on a key file.
- **Signing and SSH.** 1Password's SSH agent signs git commits and offers SSH
  keys without the private key leaving the vault. `setup.sh signing` would
  offer the agent instead of writing `~/.ssh/git-signing`, and `provision.sh`
  and `restore.sh` would accept an agent in place of
  `ansible_ssh_private_key_file`.
- **Outside credentials.** Where `set-app-secret.sh` now prompts for a value, it
  could read it from the account's vault item with `op read`. `rotate.sh`, which
  is planned and not built, could do the same.
- **Other password managers.** A small `vault-read` shim would map an item
  reference to 1Password (`op read`), Bitwarden (`bw get`) or a hidden
  prompt.

An unlocked vault session reaches every item in the vault for as long as it
lasts, so the shim would read one item per command and never cache it.
