# Post-quantum plan

This page sets out the next stage of the platform's move to post-quantum
cryptography. The first stage is in place: the cryptographic inventory
([23-crypto-inventory.md](23-crypto-inventory.md)), the checks that keep the
web and SSH key exchanges hybrid, and hybrid age keys for new installs. What
follows is design only. Nothing on this page has been built, and each section
ends with the decisions that fall to the owner before work starts.

Four principles run through the plan.

- The cryptography is replaceable. Each mechanism names its algorithm in one
  place, and a change of algorithm is a reviewed change to that place.
- The platform moves first where it controls both ends: its own secrets, its
  own release signatures, the gateway's notes to the apps, and its own hashes.
  Where a browser, GitHub, Ubuntu or a certificate authority holds one end, the
  inventory records the wait.
- ASD's long-term targets are the reference: ML-KEM-1024, ML-DSA-87, AES-256,
  and SHA-384 or SHA-512. Where the tools offer only a smaller parameter set,
  the entry says so.
- A post-quantum algorithm is always added beside a classical one and both
  must hold. The platform never claims to be secure against a quantum computer;
  it records what is hybrid, what is not, and why.

## 1. Moving existing servers' secrets to hybrid keys

### The problem

Every server built before hybrid age keys has its secrets encrypted to
classical X25519 recipients: the server's key, the owner's key and the
recovery key. Each file's values are encrypted with AES-256-GCM under a data
key, and the data key is wrapped to each recipient. Anyone holding a copy of a
server repository today could, with a large quantum computer later, recover
the data key from the X25519 wrapping and read every value. Those ciphertexts
stay in git history, in every clone, and on GitHub, so changing the files now
does not remove the old copies.

Two facts about sops decide the design. They were checked with sops 3.13.3 and
age 1.3.2 on 2026-12-07.

- `sops updatekeys` re-wraps the existing data key to the new recipients and
  leaves every value's ciphertext unchanged. After an update alone, the old
  classical wrapping in git history still opens the data key, and that data
  key still opens the new file.
- `sops rotate` makes a new data key and re-encrypts every value under it.
  The old history then opens only the old values.

So re-keying protects nothing on its own. The values themselves must change,
because the old values can be read from history.

### The steps, for one server

1. **New keys.** The owner makes a hybrid owner key and a hybrid recovery key
   (`setup.sh age-keys --recovery`, with the classical owner key moved aside
   first). The recovery key goes in the password manager. The server's hybrid
   key is added to the box beside the classical one: an age key file may hold
   several identities, and sops tries each, which was checked with a file
   holding one classical and one hybrid identity. A play variable would append
   the hybrid identity and write its public key beside `key.pub`.
2. **Recipients.** `.sops.yaml` names only the three hybrid keys.
   `sops-server-key.py` already accepts hybrid keys; it would gain a mode that
   replaces the owner and recovery keys as well as the server's.
3. **Re-wrap and rotate the data keys.** For every file under `secrets/`,
   `sops updatekeys` and then `sops rotate`, in one signed commit. The box
   decrypts with either identity throughout, so a deploy at any point works.
4. **Rotate every value.** The machine-made secrets are replaced one at a time,
   each verified before the old value is retired. A script to do it,
   `scripts/rotate.sh`, is planned and not built, so today a person does it by
   hand. The list below names the secrets that need more than a new value from
   `scripts/set-app-secret.sh` and a deploy. Credentials issued by
   another service (AWS keys, GitHub tokens, SMTP passwords, ntfy tokens) are
   replaced by hand from a checklist that names each one, because a value that
   is re-encrypted but not replaced is still readable from history.
5. **Retire the classical keys.** Once every file has been rotated and
   deployed, the classical identity is removed from the box's key file, and
   the classical owner and recovery keys are deleted from the laptop and the
   password manager. Keeping them would let anyone who obtains them read the
   old history today, without any quantum computer.

Some secrets need more than a new value.

- The restic password unlocks a key file in the repository, and the
  repository's master key does not change. Until `rotate.sh` is built, a person
  takes these steps for each service, in this order:
  1. Add a key with the new password to the service's repository, with
     `restic key add`.
  2. Set the same password with
     `scripts/set-app-secret.sh --backup <service> RESTIC_PASSWORD`, commit it
     signed and push. The server receives the new password only when that
     commit is deployed.
  3. After the deploy, run a backup, and read an older snapshot with the new
     password.
  4. Remove the old key with `restic key remove`, only after both the backup
     and the read have succeeded.

  The removed key file survives for 90 days as an older object version, because
  the backup bucket is versioned, so the old password stops mattering only once
  that version has expired. The bucket does not have Object Lock yet. When
  another person may have had the password and could read the repository, the
  remedy is a new repository
  ([13-secrets.md](13-secrets.md#an-exposed-recovery-key)).
- The gateway's `DATA_ENCRYPTION_KEY` seals stored second-factor secrets. Its
  own procedure re-seals them under a new key with the old one as
  `DATA_ENCRYPTION_KEY_PREVIOUS` (the gateway's README, "Rotating the data
  key"). The old key is kept for as long as backups made with it are kept.
- The gateway's `AUTH_SIGNING_KEY` has a public line in `signing-keys.pub`. The
  gateway's README gives the three commits that replace the pair
  ([07-auth.md](07-auth.md#signed-identity)).
- A database password is stored in the database as well as in the app's
  settings. PostgreSQL's official image uses `POSTGRES_PASSWORD` only when it
  starts with an empty data directory
  ([the image's documentation](https://hub.docker.com/_/postgres)), so the
  password must also be changed in the database itself.
- A token that two parties hold must change for both. An app's
  `GATEWAY_MEMBERS_TOKEN` is the gateway's `MEMBER_READER_TOKEN_<APP>`
  ([04-server-repo.md](04-server-repo.md)). The host's alert token is in ntfy's
  `NTFY_AUTH_TOKENS` and in `notify_ntfy_token`, which the site play installs.
- `NTFY_ADMIN_PASSWORD` has a hash in `NTFY_AUTH_USERS`, and both must change.
- An app's own secret needs more when the app encrypts stored data with it. The
  app's documentation says whether it does.

A new value alone is enough for the gateway's `SESSION_SECRET`, once the gateway
has started with a `DATA_ENCRYPTION_KEY` of its own. Everyone then signs in
again. A sign-in code that a person has not yet used stops working, and the
gateway may send people a notice about a new browser when they next sign in. A
backup from before the gateway had its own `DATA_ENCRYPTION_KEY` is sealed with
a key derived from the old `SESSION_SECRET`, so keep the old `SESSION_SECRET`
for as long as such backups are kept. Before you restore such a backup, set the
old `SESSION_SECRET` and deploy it, because the restore starts the gateway
itself, and the gateway seals those secrets again only at that first start. Once
the gateway has started, the `SESSION_SECRET` can be replaced again.

### Order and proof

The drill box goes first, with a restore drill after the move to show that the
recovery key alone still rebuilds the server. Each production server then
follows on its own day, with the smoke test and a restore drill afterwards.

### Decisions for the owner

- Whether to move all four servers, or only those holding identifiable health
  information first.
- Whether the classical owner and recovery keys are destroyed at the end, or
  kept offline for a stated period in case an old backup of the repository
  must be read.
- Whether credentials from other services are replaced in the same window or
  at their next scheduled rotation.

## 2. Post-quantum release signatures

### Where things stand

The box deploys only a commit whose signature it can verify. People sign with
SSH Ed25519 keys, which `vps-release` checks with `git verify-commit` against
`/etc/ssh/allowed_signers`. Merges made on GitHub carry GitHub's web-flow
signature, RSA 4096 in OpenPGP. Both are classical. A forged signature needs a
quantum computer at the moment of the attack, so this is a later risk than the
secrets, but the fix takes longer to put in place.

The policy for any change is that a release must carry **both** a classical
and a post-quantum signature, and the box refuses a release that lacks either.
Accepting either one alone would let an attacker choose the weaker.

### The state of the tools (checked 2026-12-07)

- OpenSSH 10.4 (2026-07-06) added an experimental composite signature that
  combines ML-DSA-44 and Ed25519, and OpenSSH 10.6 (2026-10-06) enabled it as
  `ssh-mldsa44-ed25519` (OpenSSH release notes). A composite signature is valid
  only if both parts verify, so one signature meets the "both" rule. ML-DSA-44
  is below ASD's ML-DSA-87 target. Ubuntu 24.04 ships OpenSSH 9.6, which
  cannot verify it. Whether git's SSH signing works with this key type, and
  whether GitHub shows such signatures as verified, was not tested.
- Go 1.27 added `crypto/mldsa`, with ML-DSA-87 (4,627-byte signatures), read
  from the Go source at go1.27.0 and go1.27.4.
- GnuPG's support for post-quantum signatures was not checked for this page.
  GitHub's web-flow key is RSA, and GitHub offers no post-quantum alternative.

### The options

**Option A: OpenSSH's composite key.** Signers move to `ssh-mldsa44-ed25519`
keys once the boxes run OpenSSH 10.6 or later. Nothing new is written: git and
`vps-release` keep working as they do. The costs are ML-DSA-44 rather than
ML-DSA-87, and the wait for an Ubuntu release with OpenSSH 10.6 or a pinned
OpenSSH build on 24.04, which the platform does not otherwise carry.

**Option B: a second, detached ML-DSA-87 signature.** The signer keeps the
Ed25519 commit signature and adds an ML-DSA-87 signature over the commit
identifier, made by a small Go tool and stored as a git note or a signed tag.
`vps-release` checks both. This meets ASD's target and works on Ubuntu 24.04,
but the verifier is a new binary on the box, and it must be built
reproducibly and pinned by checksum, because it becomes part of the trust
anchor.

Either option leaves GitHub's web-flow merges unable to carry a post-quantum
signature. Under the "both" rule, a merge made on GitHub, including a Renovate
automerge, would not deploy until a person adds the post-quantum signature.
The alternatives are to merge locally and push signed commits, or to accept
web-flow merges as classical only, which breaks the rule.

### Decisions for the owner

- Option A, option B, or option A now with B later for ASD's target.
- How web-flow merges are treated: a person adds the second signature, merges
  are made locally, or web-flow merges stay classical as a recorded exception.

## 3. restic

restic needs little. Its repository is encrypted with AES-256-CTR and
authenticated with Poly1305-AES, with the master key unlocked by a password
through scrypt (restic's `doc/design.rst`). None of that is public-key
cryptography, so a quantum computer does not open the repository. Three points
remain.

- The password lives in `secrets/backup/` and is protected by whatever
  protects the SOPS files; section 1 covers it.
- The upload to S3 uses Go's TLS. The pinned restic 0.20.0 was built with
  Go 1.27.4, which offers X25519MLKEM768 first, and an S3 regional endpoint
  accepted the hybrid from a laptop. A server runs the older restic 0.17.3,
  built with Go 1.23.3 and offering no hybrid, until its host play installs the
  new pin; `restic version` on the box shows the Go it was built with. The
  payload is already restic ciphertext, so the gain is small.
- Blobs are named by SHA-256, below ASD's hash target. That is restic's
  repository format and is not the platform's to change.

### Decision for the owner

- Whether to bump restic now for the hybrid transport, or with the next routine
  update.

## 4. The kit's side of the gateway's ML-DSA-87 identity notes

### Where things stand

The gateway signs a short note with each signed-in request, and the app checks
it before trusting the identity headers. The kit's checker accepts only EdDSA
(Ed25519), refuses a note over 8 KiB before decoding it, and reads the
gateway's public keys from `/etc/vps-auth/signing-keys.pub`, one `kid` and key
per line (`gateway/assertion.go` at kit 345f9d3).

The gateway's half is in review as version 2 of its app identity contract
(`backbar-dev/interlock` PR 190, `security/app-identity-contract.md`,
"Version 2: the ML-DSA-87 assertion"). The kit follows that contract rather
than defining its own, and this section records only what the kit must do.

### What the contract asks of the kit

- **A second header and a second key file.** The ML-DSA-87 note arrives in
  `Remote-Assertion-ML-DSA-87`, a compact JWS with the same claims as
  `Remote-Assertion` and the header `{"alg":"ML-DSA-87","typ":"JWT","kid":…}`.
  Its keys are in `signing-keys-ml-dsa-87.pub`, beside the Ed25519 file. Each
  line is a `kid` and a 2,592-byte public key in base64url, and the `kid` is
  the RFC 7638 thumbprint of the key as an AKP JWK (RFC 9964). The kit refuses
  a line whose key is the wrong length or whose `kid` is not its thumbprint.
- **A larger cap for that header.** The signature is 4,627 bytes and the
  header value about 6.5 KB, so the kit accepts up to 16 KiB for the ML-DSA-87
  note, still checked before any decoding. The 8 KiB cap stays for the Ed25519
  note.
- **One algorithm per app, with no downgrade.** Each app names the one
  algorithm it accepts, `EdDSA` (the default) or `ML-DSA-87`. An app on
  `ML-DSA-87` reads only the ML-DSA-87 header and key file, pins `alg`, and
  refuses a request whose ML-DSA-87 note is missing, empty, the proxy's
  placeholder text or invalid, whatever `Remote-Assertion` holds. There is no
  setting that accepts either algorithm, so stripping one header can never make
  the app fall back to the other.
- **Notes are reused, so `jti` is not a replay check.** The gateway sends one
  note for up to 45 seconds of its 60 to every admission with the same
  audience, subject, roles and reader, because ML-DSA-87 signing is costly.
  The kit already does not check `jti` for replay, and must not start.
- **Verification once per note.** The gateway measured ML-DSA-87 verification
  at about 2.2 ms against well under a millisecond for Ed25519 (its
  `docs/benchmarks.md`). The kit keeps a bounded cache of notes it has
  verified, keyed by the SHA-256 of the exact note and held until the note's
  expiry, and skips only the signature check for a note it has seen. Every
  other check, including the binding of `sub` and `roles` to the identity
  headers, still runs on every request.
- **Moving an app.** The gateway signs both notes while any app is moving. An
  app moves to `ML-DSA-87` in warn mode, then in enforce mode. The kit's test
  signer, testkit and kitgate gain ML-DSA-87 keys, so every app's tests
  exercise the new path. The kit's `go.mod` declares Go 1.26.0 and must declare
  1.27, the first release with `crypto/mldsa`; the kit already builds with
  go1.27.4.
- **Header size through the stack.** Caddy copies the ML-DSA-87 header from
  the gateway's answer to the app. Go's default limit on request headers is
  1 MiB; Caddy's own limit was not checked for this page, and an integration
  test should send a full-size note through the real stack.

### Decided: one algorithm per app for sign-in notes (2026-12-07)

Release signatures (section 2) must carry both a classical and a
post-quantum signature. Sign-in notes follow a different rule, which the owner
confirmed on 2026-12-07: each app accepts one algorithm, as the gateway's
contract says, so an app that has moved to `ML-DSA-87` relies on ML-DSA-87
alone. Two reasons support the difference. A note lives for a minute, so a
weakness found in ML-DSA-87 can be met by moving apps back to `EdDSA` while
the gateway still signs both, whereas a release signature protects a commit
for as long as it is deployed. NSA's CNSA 2.0 suite also accepts pure
ML-DSA-87 for signatures, without a classical partner.

## 5. Smaller steps where the platform holds both ends

Each of these is a change to the platform's own code, with no outside party to
wait for.

- The log export's hash chain moves to SHA-384 or SHA-512, starting a new
  segment so that the old links still verify. The verifier (PR 268) must learn
  the new links first.
- The Block template's Subresource Integrity and fingerprints move to SHA-384
  or SHA-512, which Hugo's `fingerprint` function accepts.
- The download checksums the scaffold pins move to SHA-512 where the projects
  publish one.
- After the move to the next Ubuntu LTS ([10-lts-migration.md](10-lts-migration.md)),
  sshd puts `mlkem768x25519-sha256` first (the ssh-hardening role already does
  this for OpenSSH 9.9 and later), the host's tools gain OpenSSL with ML-KEM,
  and the SSH keys can move to `ssh-mldsa44-ed25519`.

TLS certificates and passkeys wait on certificate authorities, browsers and
authenticators, and the inventory records each one.
