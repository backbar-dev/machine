# Secrets: SOPS-encrypted in git, Docker secrets at runtime

**Status (2026-11-04): phase 1 is built and in use on three production servers.**
The owner has made both decisions below. Phase 2 is not built.

## The problem this solves

Each server holds its secrets as plaintext `.env` files under `/opt/deploy`,
edited by hand over SSH. The only other copies are the encrypted env-files
backup and the recovery bundle, which an operator has to remember to refresh.
Four costs follow from that:

- A change to a secret has no history, no author and no review, and it cannot
  be reverted.
- A rebuild depends on a recovery bundle being current. A stale bundle is a
  quiet failure that surfaces only during an outage.
- Hand edits leave copies behind (`.env.bak`, `/root/*-env.bak-*`) and leave
  dead values in place, such as an `OIDC_CLIENT_SECRET` that nothing reads.
- Every container receives its secrets as environment variables. Docker keeps
  those in plaintext in each container's configuration on disk, shows them to
  anyone who can run `docker inspect`, and passes them to every child process.

## The design in one paragraph

Secrets live in git, encrypted with [SOPS](https://github.com/getsops/sops)
using [age](https://age-encryption.org) keys. Each server has its own age key,
held root-only on the box. The owner has one key for editing and one offline
recovery key. At deploy, the root-run wrapper decrypts the files and writes the
`.env` files that Compose already reads. The apps do not change in phase 1. In
phase 2, the most valuable secrets move from environment variables to Docker
secrets, which are files mounted into only the container that needs them.

## Keys

| Key | Where the private half lives | Can decrypt |
|---|---|---|
| Server key (one per server) | `/etc/vps-scaffold/age/key.txt` on that server, root `0400` | that server's secrets only |
| Owner key | the owner's laptop and password manager | every server's secrets |
| Recovery key | offline: printed and in the password manager, never on a computer in daily use | every server's secrets |

The public halves are recorded in `.sops.yaml` in each server repo, which tells
SOPS which keys to encrypt each file to. No private key is ever placed in a
repository, in CI, in GitHub Actions secrets or on a Renovate runner.

**Rule:** retiring a key, or suspecting one has been exposed, means rotating
every secret it could decrypt, not only re-encrypting the files. Git history
keeps the old ciphertext, and the old key still opens it.

## Where the encrypted files live

**Decision 1 (made 2026-11-02): in each server repo.** The alternatives that
were weighed:

- **In each server repo (chosen).** The files sit beside the apps they
  configure, as `secrets/<app>.env.sops` and `secrets/root.env.sops`. The
  wrapper's signed-commit check already covers them, so no second trust path
  is needed. The cost is wider read access to the ciphertext: CI, Renovate
  and any session working in the repo can see it, though none can decrypt it.
- **In a separate private secrets repo.** Only the owner and the servers can
  read it. The cost is a second clone on each server, with its own deploy key
  and its own signature check in the wrapper. That is a second trust path to
  build, test and keep honest.

The second option would change only where step 2 of the deploy reads from,
so it remains open if the owner later wants a tighter circle of readers.

## Deploy flow

The wrapper (`vps-deploy`) runs as root and already verifies that `HEAD` is a
signed commit before doing anything else. Decryption is a new step after that
check and before `docker compose pull`:

1. Verify the signed commit (existing).
2. Refuse any file under `secrets/` that git does not track. An untracked file
   is not part of the reviewed commit, so it is never decrypted.
3. Run `vps-secrets-render`, which decrypts every `secrets/**/*.sops` file
   with the server key. Each encrypted file mirrors the path of the file it
   becomes, with `.sops` appended:
   - `secrets/.env.sops` becomes `.env`;
   - `secrets/apps/<app>/.env.sops` becomes `apps/<app>/.env`;
   - `secrets/backup/services/<name>.env.sops` becomes
     `backup/services/<name>.env`.

   Only the env files that the wrapper already locks to `600` may be targets,
   plus the whole files described under "Whole files" below.
   `secrets/recovery.sops` is never rendered, and neither is anything under
   `secrets/host/`: `secrets/host/vars.env.sops` holds the site play's
   secret variables, one Ansible variable per line, and only the play reads
   it (`vps-secrets-render --host-vars`, docs/05 "Where the inventory
   lives"). It is encrypted to the server key as well as the owner and
   recovery keys, because the box runs its own host play. When the repo carries
   `secrets/backup/config.env.sops`, a second render after the declaration
   gate (`vps-release backup-set`, or `--restic-only` on a checkout) installs
   the rendered backup set into `/etc/restic` (root-only, `--restic-dir`) and
   removes a service file there that the repo no longer names, so the
   reviewed commit is the only source of the restic configuration. A copy
   declared in `backbar.yaml` has its `backup.plan` added to its service
   file, and a copy the gate held keeps the file already installed. The
   renderer records each held copy in `/etc/restic/held-copies`, with
   whether it kept the installed file, installed the secrets file alone or
   installed nothing. The
   registry logins under `secrets/registry/` become root's Docker
   configuration in the first step ("Registry logins" below).
4. If any file fails to decrypt or validate, nothing is written and the deploy
   stops before touching any container. A failed decrypt cannot take an app
   down. A file whose content has not changed is left untouched, so its ctime
   does not move and AIDE stays quiet.
5. Continue as today (`compose pull`, the app hooks, `compose up`).

In default mode, `./deploy` runs the same render step through `sudo`, since
only root can read the server key. The automatic deploy always uses the root
wrapper.

The outputs stay gitignored. In checkout mode they keep the deploy user as
owner, mode `600`, because default-mode deploys and some app hooks read them
as that user; under the release tree (docs/15) `vps-release` renders them
root-owned, mode `600`, inside the release. In checkout mode the server key
therefore protects nothing the deploy user cannot already read once rendered;
never encrypt a root-only secret to it.

The render step runs as root inside a checkout the deploy user owns. In
restricted mode that user is not root-equivalent, so the step is built not to
let them write, read or hang anything they could not already
(`vps-secrets-render` lists every rule):

- Encrypted files are read through directory handles that never follow a link
  or block on a FIFO, and handed to sops on stdin. sops never opens a path the
  deploy user could swap for a link to the server key.
- sops runs in an empty root-owned directory with an empty `HOME`, with age as
  its only method, and a file naming any other key source (KMS, Vault, PGP and
  so on) is refused before sops sees it.
- sops' own error messages are never shown, because for a malformed file they
  quote the offending line.
- New files are created under a `.env.` temporary name with
  `O_EXCL | O_NOFOLLOW` and renamed into place; stale temporary files from an
  interrupted run are removed first.
- Decrypted dotenv content that sets a `COMPOSE_*` variable or holds a
  carriage return is refused.

To set or change one value in an app's file, use `scripts/set-app-secret.sh`;
[16-working-on-a-server.md](16-working-on-a-server.md) gives the commands and
how to tell when the deploy has applied it.

## Whole files

Some secrets are not environment variables: Authelia's OIDC signing key and
its user list on one production server are files that the container reads from a mount. A
secrets file whose name does not end in `.env.sops` is a whole file. It is
encrypted with sops' binary type and rendered byte for byte to its mirrored
path, mode `0600`, owned like every rendered file:

```text
secrets/apps/authelia/config/oidc.pem.sops           -> apps/authelia/config/oidc.pem
secrets/apps/authelia/config/users_database.yml.sops -> apps/authelia/config/users_database.yml
```

Four rules apply to a whole file and not to a dotenv file:

- Its rendered path must lie below a subdirectory of an app
  (`apps/<app>/<dir>/.../<file>`). The deploy reads compose files, hooks and
  Caddy snippets from an app's top level, so nothing rendered is ever
  executed or assembled by the deploy itself.
- Its rendered path must not be a file git tracks. The CI check, the wrapper
  and `vps-release` all refuse a secrets file that would replace a reviewed
  file with content no reviewer can read.
- The dotenv checks (the `COMPOSE_*` guard, the carriage-return refusal) do
  not apply; an empty result is refused as a mistake.
- The renderer records the whole files it has written under
  `/var/lib/vps-secrets-render/` (root-only) and removes one whose secrets file
  has since left the repo, so a retired key or user list does not stay in use.
  A dotenv file is not removed: compose reads it by name from the tracked
  compose files, and the wrapper locks the whole set.

The permission pass that makes bind-mounted repo files world-readable skips
the rendered whole files, which stay `0600`. The container must therefore run
as the owner of the rendered files: the deploy account in checkout mode, root
under the release tree. An app whose container runs as another uid cannot
read a whole file rendered this way until phase 2 writes secret files under
`/run/vps-secrets/<app>/` owned by the container's uid.

Encrypt a whole file on the server, outside the checkout, as for a dotenv
file, with the binary type and the final path named so that `.sops.yaml`
picks the recipients:

```bash
f=apps/authelia/config/oidc.pem
out=/root/secrets-import/secrets/$f.sops
mkdir -p "$(dirname "$out")"
sops --encrypt --filename-override "secrets/$f.sops" \
  --input-type binary --output-type binary "$f" > "$out"
```

The result is a small JSON document whose one `data` value is the encrypted
file; `sops secrets/$f.sops` on the laptop opens it for editing as usual. The
CI check accepts exactly that document, with age as its only key source.

## Gateway alert settings

The notify role writes `/etc/vps-scaffold/gateway-alerts.env` (root, mode 0600)
with `NTFY_URL` and a write-only `NTFY_TOKEN` (docs/07, "Operator alerts from
the gateway"). The stack gate refuses an `env_file` outside an app's own
folder, so no compose file names that path. `vps-secrets-render
--gateway-alerts`, which `vps-release` and `vps-deploy` pass, appends the two
settings to the end of each gateway's rendered `apps/<gateway>/.env`, or
creates that file when the gateway has no secrets file. The two settings are a pair: when the
gateway's own `.env.sops` sets either one, neither is added. The step also runs
when the release has no `secrets/` directory. The file is read only when it
is a plain file owned by root with no group or other access and holds nothing
but those two settings; otherwise a warning that quotes no value is printed and
the gateways get none. The rendered `.env` is root-owned and 0600 in the
release, like the other rendered secrets.

In checkout mode the rendered `.env` is owned by the deploy account (0600), like
every other file this step renders there, so the token is as readable as the
other secrets of that layout; the release tree, where it is root-owned, is the
default. When the alerts file later goes or becomes invalid, a `.env` the step
created for a gateway with no secrets file (one holding only the appended pair)
is removed at the next deploy, and a `.env` rendered from `.env.sops` is
rewritten without the pair. A `.env` written by hand is never removed.

## Registry logins

A server pulls its private images (most of ours are on `ghcr.io`) with a
login that lives in the repo like any other secret, one file per registry:

```text
secrets/registry/ghcr.io.env.sops    USERNAME=<account>  TOKEN=<read-only token>
```

The renderer never writes this file into the deploy tree. At every deploy it
writes the logins into root's Docker configuration,
`/root/.docker/config.json` (mode `0600` in a `0700` directory), as Docker's
`auths` and nothing else, before the images are pulled. The repo is the only
source of root's logins: when the repo holds at least one login, the file
holds exactly the repo's logins, and when the repo holds none, a file the
renderer wrote earlier is removed. A live server and a rebuilt one are
therefore configured the same way, and a rebuild can pull its images with
nothing but the recovery set. Before 2026-12-06 the site play copied root's
logins from the deploy account's `~/.docker/config.json`; that copy has gone.

Before writing the file, the deploy offers each login to its registry the
way `docker login` does. When the registry refuses a login, which is what an
expired or revoked token gets, the deploy leaves that login out of the file
and sends one "Registry login refused" alert. Docker would otherwise send the
refused login with every request to that registry, and even a public image
there, the gateway included, would fail to pull. Without the login, public
images still pull and only a private image waits for a new token. A login
that cannot be checked, because the registry is unreachable or answers
something unexpected, is kept. Once a new token is in the repo, the next
deploy uses it.

`provision.sh` and `restore.sh` check at preflight that every image the stack
names can be pulled: a public image anonymously, and a private one with the
login in the repo, which they decrypt on the laptop and try against the
registry. A missing login, or one that cannot read an image, stops the run
before anything touches the box, and the message names the command to run.

**Making the token.** GitHub's container registry accepts only a classic
personal access token, not a fine-grained one. Sign in as the account that
will pull (a machine account with read access to the packages is better than
your own), open Settings, Developer settings, Personal access tokens, Tokens
(classic), and generate a token with the `read:packages` scope and nothing
else. Give it an expiry you will notice, such as a year, and note the date in
the password manager. Copy the token, and leave the page open until the next
step is done.

**Putting it in every server repo.** One command, run once on the laptop,
sets the token in every repo in the fleet list:

```bash
printf '%s' <account> | bash scripts/fleet-set-secret.sh --registry ghcr.io USERNAME
pbpaste | bash scripts/fleet-set-secret.sh --deploy --registry ghcr.io TOKEN
```

`fleet-set-secret.sh` reads the value once, from the pipe or from a hidden
prompt with `--prompt`, and keeps it in memory: it is never shown, never on a
command line and never in a temporary file. For each repo it works in a
temporary worktree of `origin/main`, so your own checkout is never touched,
writes the value encrypted to that repo's recipients, makes a signed commit
marked `[skip ci]` and pushes it to `main`. A repo that already holds the
value is left alone, so a second run does nothing. `--deploy` starts each
server's deploy once its commit is on `main`; without it, a server picks the
token up at its next deploy. The command prints one line per repo (set,
unchanged or failed, with the reason) and exits non-zero if any repo failed,
and a failure in one repo does not stop the others. It works for any setting
`set-app-secret.sh` takes, not only the registry login.

The fleet list is `~/.config/backbar/fleet`, one server per line: the local
path of its repo, the SSH alias that deploys it, and `home` for a server that
deploys with `~/deploy` rather than `auto-deploy.service`:

```text
~/Documents/developer/first-server    first-vps-admin
~/Documents/developer/second-server   second-vps-admin
~/Documents/developer/third-server    third-vps   home
```

A repo whose scaffold does not yet render `secrets/registry/` is refused,
because its server would refuse the file and stop deploying; bump that
repo's scaffold first. Once a server has deployed with the login, delete the
deploy account's old copy: `sudo rm /home/deploy/.docker/config.json`, as
admin.

**Renewing it** is the same `TOKEN` command with the new token. The weekly
image-age check alerts when no first-party image can be read, which is
usually the first sign that the token has expired.

Renew the token before it expires. While root holds a login for `ghcr.io`
that GitHub refuses, Docker sends it with every request to `ghcr.io`, so
the server cannot pull even a public image from there, the scaffold's own
sign-in gateway included. The drill box showed this on 2026-12-06: with a
dummy login in place, a public `ghcr.io` image was refused while images from
Docker Hub pulled normally.

## Guards

- **CI (built):** `scaffold/docker/check-secrets-encrypted.sh` fails if a
  dotenv file under `secrets/` is not SOPS-encrypted with every line
  encrypted, empty or SOPS' age metadata, if a whole file is not the binary
  document sops writes, sits anywhere but below an app's subdirectory, or
  would be rendered over a tracked file, if `secrets/` exists without
  `.sops.yaml`, or if git tracks a plain env file (`.env`, `*.env`, `.env.*`).
  It also warns, without failing, when a file is not encrypted to exactly the
  keys of its rule. Run `sops updatekeys --input-type dotenv <file>` for a
  `.env.sops` file and for `secrets/recovery.sops`, or
  `sops updatekeys --input-type binary <file>` for any other `.sops` file, and
  commit the result. A server repo turns it on with `secrets_sops: true` in its
  `.scaffold-server.yml`; the shared CI (docs/14) then runs the check in its
  static checks, so it adds no minutes. The server's `ci.yml` is a canonical
  copy and is not edited directly.
- **Tracked files only (built):** the wrapper refuses an untracked file under
  `secrets/`.
- **Pre-commit (not built):** the same check as an optional hook for the
  owner's laptop.
- **Smoke test (built):** `post-provision-smoke-test.sh` reports the
  recovery set as held in SOPS when `secrets/recovery.sops` exists, and
  checks with `vps-secrets-render --restic-compare` that `/etc/restic`
  matches what the deploy installs: `secrets/backup/`, each declared copy's
  plan, and for a recorded held copy exactly what the install did. The check
  prints file names only. When the repo holds `.sops` files, it also checks
  that the server key exists with mode `0400`, that `vps-secrets-render --check`
  passes for everything but `secrets/host/`, and that no stray `*.env.bak*` or `*-env.bak-*` files remain in
  `/root`, `/home`, `/opt` or `/etc/restic`. It never prints a value.

## Phase 1: SOPS with the apps unchanged

1. **Scaffold** (`backbar-dev/machine`), built:
   - deploy-user role tasks that install `age` from the Ubuntu archive and the
     pinned, checksum-verified `sops` release, and create the server key on
     first run (printing its public half, also kept in
     `/etc/vps-scaffold/age/key.pub`);
   - `vps-secrets-render` and the decrypt step in `vps-deploy.j2` and
     `deploy.j2`;
   - the CI check and its tests, and this document.
2. **Pilot on one production server:**
   - generate the keys and write `.sops.yaml`;
   - encrypt the current `.env` files, removing dead values (such as the
     Authelia leftovers) at the same time;
   - deploy, then confirm that the outputs match the previous files byte for
     byte, apart from the dead values;
   - run a rebuild drill from the repo and the recovery key alone.
3. **A second production server**, then the other servers, after a week
   without incident on the first.
4. **Clean-up:**
   - delete the `/root/*-env.bak-*` copies and the stray `.env.bak` files;
   - move the inventory (`ansible/hosts`) into `secrets/recovery.sops` and
     the restic configuration into `secrets/backup/` (Decision 2); the
     recovery bundle and its smoke-test check then retire themselves
     (done 2026-11-03; the bundle script, `restore.sh`'s bundle mode and the
     smoke test's bundle check were removed from the scaffold on
     2026-12-06);
   - retire the env-files backup once the drill has passed.

**Decision 2 (made 2026-11-02, layout settled 2026-11-03): the restic
configuration and the inventory move into SOPS.** The recovery bundle used to
carry them. The inventory moves into `secrets/recovery.sops` (dotenv, like
every secrets file; the inventory is one base64 value, `ANSIBLE_HOSTS_B64`),
encrypted to the owner and recovery keys only, not to the server key, which
never needs it. The restic configuration (`config.env` and
`services/*.env`) moves into `secrets/backup/`, encrypted to the server key
as well, because the renderer installs it into `/etc/restic` at every deploy;
the repo is then the only source of what restic backs up, and a retired
service stops being backed up when its file leaves the repo. A rebuild then
needs only the repo and the recovery key, and the recovery bundle is retired.
The price is the backup password living in git as ciphertext, under the key-retirement
rule above.

## Hybrid post-quantum keys

New keys are hybrid post-quantum age keys: ML-KEM-768 combined with X25519,
written `age1pq1…` (about 1,960 characters) with secret keys that start
`AGE-SECRET-KEY-PQ-1`. An attacker would have to break both algorithms, so a
copy of the repository taken today stays unreadable to a future quantum
computer, which is not true of the classical X25519 keys that servers built
earlier use. Making them needs age 1.3.0 or later, and sops reads them from
3.12.0. The server's key is made by the pinned age release that the
deploy-user role installs, because Ubuntu 24.04's archive has age 1.1.1.

The gain is real only when every recipient of a file is hybrid. A file
encrypted to a hybrid server key and a classical owner key can still be read
by breaking the classical one. An existing key is never replaced by a play or
a script: moving a server to hybrid keys is a re-key of every file and a
rotation of every secret, because the old ciphertexts remain in git history
([post-quantum-plan.md](post-quantum-plan.md)).

## Replacing the recovery key

A recovery key is replaced when nobody can find it, or when another person may
have it. The owner's key must still be on your computer, because it opens the
files that have to be encrypted again.

1. In a clean, up-to-date checkout of the server's repository, run
   `bash scripts/setup.sh replace-recovery-key`. The command makes the new key
   and shows where the key file is.
2. Copy the key with the command that is shown, and save the whole of it as a
   secure note in your password manager.
3. At the prompt, type the last eight characters of the public key in the note.
   The command goes on only when they belong to the key that is waiting. If you
   stopped at the prompt, or an assistant ran the command, run
   `bash scripts/setup.sh replace-recovery-key --recovery-key-stored` with the
   same eight characters after it.
4. Push the commit with `git push origin HEAD:main`.

The third step puts the new public key in place of the old one in `.sops.yaml`.
It encrypts every file that the old key could open again, under a new data key.
Before it changes the checkout, it checks that the new recovery key and the
owner's key each open every one of those files, and that each file is encrypted
to exactly the keys of its rule. It then makes one signed commit and deletes
the key file. It lists any other file that still names the old key, such as an
encrypted file that git ignores. If the command is interrupted, run it again.
It never prints the private key.

If GitHub refuses the push, `main` has moved. Run `git fetch origin` and then
`git reset --keep origin/main`, delete the new note, and run the command again.
Do not use `git pull --rebase`, because a secret that another computer pushed
in the meantime would still open with the old recovery key. If the other
computer replaced the recovery key too, its key is the valid one and the note
from this computer is useless: delete the note, and do not run the command
again.

If several servers share the old recovery key, run the command in each
server's repository. Each server then has a recovery key of its own, so put
the server's domain in the name of the note.

### A lost recovery key

If the key file was deleted before anybody saved it, nobody has the old key,
and it can open nothing for anybody. The steps above are enough, and no secret
has to change. Until they are done, only the owner's key can open every file,
so losing your computer would lose the inventory in `secrets/recovery.sops`.
If the old key was saved but cannot be found, somebody else might find it, so
treat it as exposed.

### An exposed recovery key

If another person may have the old key, also replace every secret that it could
open. The old versions of the files stay in git history, and the old key still
opens them there. Follow the steps above first, so that the new values are
encrypted under data keys that the old key cannot open. Then replace every
value under `secrets/` where it was issued, such as at the mail service, and
in the file. `set-app-secret.sh` writes one setting of an env file. A whole
file, such as `oidc.pem.sops`, is replaced with
`sops --input-type binary --output-type binary <file>`. Commit the changes
signed, and push them.
[11-incident-response.md](11-incident-response.md) gives the order of the work
after an incident.

Two values need more, because existing data is encrypted with them:

- When you set a new `DATA_ENCRYPTION_KEY` for the sign-in gateway, keep the
  earlier value in `DATA_ENCRYPTION_KEY_PREVIOUS`
  ([post-quantum-plan.md](post-quantum-plan.md)).
- The restic password opens the backup repository's master key, and
  `restic key passwd` does not change that master key. Anybody who had the
  password and could read the repository can still open its backups, so treat
  the existing backups as exposed too. The full remedy is a new restic
  repository with a new password. Keep the old repository until the new one
  holds the backups that you need, and then delete it.

## A new server

A new server has nothing to adopt: its secrets are encrypted as they are
written, before the server exists.

1. **Keys.** On the laptop, run `bash scripts/setup.sh age-keys --recovery`.
   It creates the owner key at `~/.config/sops/age/keys.txt` (or
   `SOPS_AGE_KEY_FILE`) unless one is already there, and a recovery key in a
   new temporary folder. Set `SOPS_AGE_KEY_FILE` to the owner key's path in
   the shell profile. Store the whole recovery key file in the password
   manager, note its public key, and delete the folder. The owner and recovery
   keys are the same for every server, so `--recovery` is needed only for the
   first one. Both keys are hybrid post-quantum keys (below).
2. **Recipients.** Put the two public keys in `.sops.yaml` in place of the
   placeholders. The server's key does not exist yet; `provision.sh` adds it
   after bootstrap.
3. **Settings.** Write each value with `set-app-secret.sh`, which takes it
   on stdin or at an unseen prompt: `--root DOMAIN` first, then each enabled
   app's settings from its `.env.example`. Generate a secret inside the pipe
   so that nobody sees it:
   `openssl rand -hex 32 | bash scripts/set-app-secret.sh auth SESSION_SECRET`.
   For the sign-in gateway, `bash scripts/setup.sh gateway-keys` does this for
   `SESSION_SECRET` and `DATA_ENCRYPTION_KEY`, each from its own draw, and for
   `AUTH_SIGNING_KEY` on a new gateway
   ([07-auth.md](07-auth.md#signed-identity)). It leaves a key that is already set unchanged, because a new
   `DATA_ENCRYPTION_KEY` makes the gateway's stored secrets unreadable.
   The AWS setup scripts write their keys into `secrets/` the same way.
4. **The server's key.** `provision.sh` reads the server's public key after
   bootstrap, puts it on the secrets rule, re-encrypts every file to it and
   commits, then stops until that commit is on `main`
   ([03-provisioning-a-server.md](03-provisioning-a-server.md)).

## Adopting on a server

Plaintext never leaves the server during adoption. Encrypting needs only
public keys, so the server encrypts its own current files, and only
ciphertext travels to the laptop to be committed.

1. **Keys.** Bump the scaffold and run `site-quick`; it prints the server's
   public key, which is also kept in `/etc/vps-scaffold/age/key.pub`. On the
   laptop, `brew install sops age`, then create the owner key with
   `age-keygen -pq -o ~/.config/sops/age/keys.txt` and set
   `SOPS_AGE_KEY_FILE` to that path in the shell profile. Create the recovery
   key outside the repo with `age-keygen -pq -o "$(mktemp -d)/recovery-key.txt"`,
   store the whole file in the
   password manager, note its public key, and delete the file. The owner and
   recovery keys are the same for every server.
2. **Recipients.** Commit `.sops.yaml` at the server repo root:

   ```yaml
   creation_rules:
     - path_regex: ^secrets/recovery\.sops$
       age: <owner public key>,<recovery public key>
     - path_regex: ^secrets/.*\.sops$
       age: <server public key>,<owner public key>,<recovery public key>
   ```

   Pull it on the server (`./deploy` or the next automatic deploy) before
   step 3, so the server encrypts to the same recipients.
3. **Encrypt on the server, outside the checkout.** The wrapper refuses
   untracked files under `secrets/`, so a deploy during adoption would stop if
   the ciphertext were written into the checkout. For each current env file,
   as root in `/opt/deploy`:

   ```bash
   f=apps/planka/.env
   out=/root/secrets-import/secrets/$f.sops
   mkdir -p "$(dirname "$out")"
   sops --encrypt --filename-override "secrets/$f.sops" \
     --input-type dotenv --output-type dotenv "$f" > "$out"
   ```

   `--filename-override` makes SOPS choose the recipients from `.sops.yaml`
   for the file's final path. Remove dead values first (edit the plaintext
   file, or decrypt, edit and re-encrypt afterwards). Copy
   `/root/secrets-import/secrets/` to the laptop (it is ciphertext), commit it
   signed into the server repo as `secrets/`, then delete
   `/root/secrets-import`.
4. **Check before the switch.** After the commit reaches the server, run
   `sudo vps-secrets-render --check`. Then compare each file without
   printing values; SOPS drops blank lines and ends the file with a newline,
   so the comparison ignores blank lines:

   ```bash
   for e in $(cd secrets && find . -name '*.sops' ! -name recovery.sops | sed 's#^\./##; s#\.sops$##'); do
     if cmp -s <(grep -v '^[[:space:]]*$' "$e") \
         <(SOPS_AGE_KEY_FILE=/etc/vps-scaffold/age/key.txt sops -d --input-type dotenv --output-type dotenv "secrets/$e.sops" | grep -v '^[[:space:]]*$'); then
       echo "same: $e"; else echo "DIFFERENT: $e"; fi
   done
   ```

   Every line should read `same`, apart from files where dead values were
   removed on purpose.
5. **Switch.** Set `secrets_sops: true` in the server repo's
   `.scaffold-server.yml`, so the shared CI runs
   `check-secrets-encrypted.sh`, then deploy. The first deploy reports each
   file as `written` (the blank-line normalisation); later deploys report
   `unchanged`.
6. **From then on,** change a secret with `sops secrets/apps/<app>/.env.sops`
   on the laptop, commit signed and push. Never edit `.env` on the server: the
   next deploy overwrites it.

## Phase 2: Docker secrets for the valuable ones

Compose mounts each listed secret as a read-only file at `/run/secrets/<name>`
in only the containers that list it. Outside a swarm, Docker ignores the uid,
gid and mode options on a secret, so the file keeps its host owner and mode.
The decrypt step therefore writes each secret file owned by its container's
uid, mode `0400`, under `/run/vps-secrets/<app>/`. Two consequences follow:

- `/run` is memory, so decrypted secret files never reach the disk.
- `/run` is empty after a reboot. A `vps-secrets.service` unit, ordered
  before `docker.service`, decrypts at boot so that containers restarting
  under `restart: unless-stopped` find their files.

The secrets that move, in order of value:

| Secret | App | Support today |
|---|---|---|
| database passwords | Postgres containers | `POSTGRES_PASSWORD_FILE`, built in |
| `SESSION_SECRET`, `DATA_ENCRYPTION_KEY` | gateway | needs `*_FILE` support (small change, our code) |
| `GITHUB_APP_PRIVATE_KEY_B64` | cms-auth | needs `*_FILE` support (small change, our code) |
| SMTP and AWS credentials | gateway; backup (AWS only) | gateway: our code; backup: root-run, reads files already |
| gateway shared secrets | Planka, cms-auth, Caddy | Planka: needs checking; Caddy: needs checking |

Third-party images are converted only where they read files natively. A
low-value secret stays in the environment rather than being worked around
with a custom entrypoint.

## What this does not protect against

- **A deploy-user race against the whole deploy, in the checkout layout.** The
  checkout-mode wrapper checks a checkout the deploy user can still write to,
  then uses it. A deploy user who edits the tree during a run gets past the
  clean-tree, tracked-file and signature checks: changing an app hook or a
  compose file after the checks already gives root execution, without any of
  this feature. The render step adds no new way through, because it reads each
  file once through no-follow handles. The release tree (docs/15) closes this
  window: root fetches, verifies and exports each commit into a tree the
  deploy account cannot write, and renders the secrets into it. Restricted
  mode requires the release tree for that reason, and both production servers
  run on it. On a server still in the checkout layout, the window remains.

- Root on a server can read that server's key and every secret in use. That is
  no change, since root could read them from the running containers anyway.
- Losing every private key loses the secrets. The recovery key exists to
  prevent that, and the rebuild drill proves it works.
- Until phase 2 reaches an app, its secrets remain visible to `docker inspect`
  and to its child processes, exactly as today.

## The register of what the secrets are for

A secret that nobody can account for is a risk when the person who made it
leaves. `scripts/server/check-ownership.py` (docs/handover.md) reads the key
names of every `*.sops` file under `secrets/`, without decrypting any, and
warns about a credential-like setting that the server's `vault.yaml` or an
app's `accounts.yaml` does not list. It also warns about each GitHub Actions
secret a workflow uses that `vault.yaml` does not list under
`workflow_secrets`. These are warnings until a server turns on
`--enforce-secret-register`.

## Effort

- Phase 1 scaffold work: about a day, including tests.
- Each server: about two hours, including the rebuild drill.
- Phase 2: about half a day for our own apps' `*_FILE` support, then an hour or
  so per app converted.
