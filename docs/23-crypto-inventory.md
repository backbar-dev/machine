# Cryptographic inventory

This page lists every place the platform relies on cryptography: the scaffold,
the app kit and the apps built from it, the Block static-site template,
Induction, Monitor, and the services the servers talk to. For each mechanism it
records the algorithm, the library, how long the key lives, and where the
mechanism stands against a future quantum computer. The tables are generated
from `docs/assurance/crypto-inventory.yaml` by
`scripts/assurance/crypto_inventory.py`, and CI fails when the page and the
inventory differ.

The inventory is a record of where the platform stands, not a claim about it.
The platform moves to hybrid post-quantum algorithms where it controls both
ends of a connection, and it keeps the classical algorithm alongside, so a
weakness in the newer algorithm costs nothing. Much of what remains depends on
browsers, GitHub, Ubuntu and the certificate authorities, and those entries say
so.

## How to read the status

Each mechanism carries one of four post-quantum statuses.

- **Vulnerable** mechanisms use public-key cryptography (X25519, Ed25519,
  ECDSA, RSA) that a large quantum computer running Shor's algorithm could
  break. What matters is whether the exposure can be recorded today and broken
  later. Encrypted data that can be copied now, such as the secrets in a git
  repository or traffic captured in transit, is exposed in that way. A
  signature is exposed only while a quantum computer is available to forge
  it, so a vulnerable signature is a smaller and later risk.
- **Hybrid** mechanisms combine a classical algorithm with a post-quantum one,
  such as X25519 with ML-KEM-768. An attacker has to break both.
- **Symmetric** mechanisms are ciphers, MACs and hashes. Shor's algorithm does
  not apply to them, and Grover's algorithm at most halves the security margin,
  which 256-bit keys absorb.
- **Not applicable** entries carry no cryptographic risk of their own.

A second column compares each mechanism with the Australian Signals
Directorate's long-term targets: ML-KEM-1024 for key establishment, ML-DSA-87
for signatures, AES-256 for encryption, and SHA-384 or SHA-512 for hashing.
ASD's guidance in the ISM sets the end of 2030 as the point after which
traditional asymmetric cryptography should no longer be used; that date is
recorded here from the guidance as published in late 2024 and has not been
re-read for this page. Every hybrid on this platform uses ML-KEM-768, because
that is what browsers, Go, OpenSSH and age offer, so each one is marked below
ASD's target even though it is a real improvement on the classical algorithm
alone.

A fact that has not been checked is marked "Not verified" in its entry.

## Summary

<!-- crypto:summary:begin -->
| Exposure | Vulnerable | Hybrid | Symmetric | Not applicable | Below ASD's target |
|---|---|---|---|---|---|
| In transit | 2 | 5 | 1 | 1 | 8 |
| At rest | 1 | 1 | 5 | 0 | 2 |
| Signatures | 8 | 0 | 0 | 0 | 8 |
| Integrity | 0 | 0 | 7 | 1 | 6 |
| **All** | **11** | **6** | **13** | **2** | **24** |
<!-- crypto:summary:end -->

## What this means in practice

The largest exposure is the servers' secrets. Each server repository keeps its
secrets in git, encrypted with SOPS to age keys. Servers built before hybrid
age keys use classical X25519 recipients, and the ciphertexts stay in git
history for ever, so a copy of a repository taken today could be decrypted once
a large quantum computer exists. New installs make hybrid age keys for the
server, the owner and the recovery key (`setup.sh age-keys`, and the
deploy-user role for the server), which protect secrets encrypted to them from
now on; secrets already in git history stay exposed until every
secret is re-keyed and rotated, which
[post-quantum-plan.md](post-quantum-plan.md) describes.

The browser-facing connection to Caddy and SSH to the servers already use
hybrid key exchange, and three checks keep it that way. CI starts the pinned
Caddy image and fails unless it negotiates X25519MLKEM768 with a client that
offers nothing else. The live-state checks fail unless the running sshd offers
a post-quantum hybrid first, and the SSH key exchange list is pinned in
`ansible/group_vars/all.yml`, so that a change to devsec's or the CIS
benchmark's defaults cannot drop the hybrid unnoticed. The post-provision smoke
test probes the public HTTPS endpoint from the laptop with
`scripts/server/check-tls-pq.sh`, because Ubuntu 24.04's OpenSSL cannot offer
the hybrid from the server itself.
Outbound connections from the host's own tools (the log export, alerts and
package downloads) use Ubuntu 24.04's OpenSSL 3.0, which has no ML-KEM; the
move to the next Ubuntu LTS ([10-lts-migration.md](10-lts-migration.md)) is the
fix.

Every signature on the platform is classical: commit signatures, SSH keys,
TLS certificates, the gateway's identity assertion and passkeys. None of these
can be forged from a recording, and each waits on a tool or a standard that
the entry names.

## Inventories kept elsewhere

<!-- crypto:linked:begin -->
- **The sign-in gateway's own inventory**: backbar-dev/interlock `security/policies/crypto-inventory.md`. The gateway keeps the authoritative list of its own mechanisms (AES-256-GCM sealing, its HMAC-SHA256 cookies and hashes, TOTP, the Ed25519 assertion signing key, ES256 passkeys) and its key management in security/policies/key-management.md. The entries below marked "gateway" are the ones that cross into the scaffold or the kit, and each points there for the detail.
<!-- crypto:linked:end -->

## In transit

<!-- crypto:transit:begin -->
#### HTTPS to GitHub and GHCR

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Confidentiality of submodule fetches, image pulls and the web-flow key download. |
| Algorithm | TLS 1.3 with X25519; GitHub did not accept X25519MLKEM768. |
| Key or output size | X25519 |
| Library and version | The box's git, curl and Docker clients. |
| Lifetime and rotation | Ephemeral, per connection. |
| Replacement | Hybrid key exchange, when GitHub offers it. |
| Blocker | GitHub. The content fetched is public or pinned by digest, so the harvest risk is small. |
| Verified | openssl s_client offering X25519MLKEM768 and X25519 got X25519 from github.com and ghcr.io, 2026-12-07. |
| Where | `ansible/roles/deploy-user/tasks/main.yml` |
| Component | external (`https-github`) |

#### Outbound TLS from host tools (log export, alerts, apt)

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Confidentiality of the log export to S3, ntfy alerts and package downloads. |
| Algorithm | Classical ECDHE (X25519 or P-256); the system OpenSSL has no ML-KEM. |
| Key or output size | X25519 |
| Library and version | OpenSSL 3.0.13 (Ubuntu 24.04), used by Python (boto3) and curl. |
| Lifetime and rotation | Ephemeral, per connection. |
| Replacement | OpenSSL 3.5 or later, which offers X25519MLKEM768 by default. |
| Blocker | Ubuntu 24.04 ships OpenSSL 3.0. The exported logs travel in the clear inside this TLS, so recorded traffic could be read later; the LTS migration (docs/10) is the fix. |
| Verified | dpkg-query on a production server reports openssl 3.0.13, 2026-12-07. |
| Not verified | Which group each AWS and ntfy endpoint would pick for a hybrid-capable client; an S3 regional endpoint accepted X25519MLKEM768 from a laptop. |
| Where | `ansible/roles/log-export/files/log-export.sh` |
| Component | scaffold (`tls-host-outbound`) |

#### App outbound HTTPS and SMTP (kit)

| | |
|---|---|
| Post-quantum status | **Hybrid**; ASD's long-term target: below |
| Purpose | Confidentiality of an app's calls to outside services and of mail sent through SES. |
| Algorithm | TLS 1.2 or later with Go's default groups, which put X25519MLKEM768 first. |
| Key or output size | ML-KEM-768 with X25519, where the far end accepts it |
| Library and version | Go 1.27.4 toolchain, crypto/tls (vps-app-kit egress and mail packages). |
| Lifetime and rotation | Ephemeral, per connection. |
| Replacement | ML-KEM-1024 hybrids, once Go offers them. |
| Blocker | The far end. A service without the hybrid gets classical X25519. |
| Verified | Kit at 345f9d3 read; no CurvePreferences or GODEBUG override in the kit, the template or Monitor. |
| Not verified | Whether SES's SMTP endpoint accepts the hybrid. |
| Where | backbar-dev/circuit `egress/egress.go`<br>backbar-dev/circuit `mail/mail.go` |
| Component | kit (`app-egress`) |

#### Git over SSH to GitHub (the box's deploy key)

| | |
|---|---|
| Post-quantum status | **Hybrid**; ASD's long-term target: below |
| Purpose | Confidentiality of the release-tree fetch from GitHub. |
| Algorithm | The box's OpenSSH 9.6 client offers sntrup761x25519-sha512 first; GitHub also offers mlkem768x25519-sha256. |
| Key or output size | NTRU Prime 761 with X25519 |
| Library and version | OpenSSH 9.6p1 client on the box |
| Lifetime and rotation | Ephemeral, per connection. |
| Replacement | mlkem768x25519-sha256, with OpenSSH 9.9 or later on the box. |
| Blocker | Ubuntu 24.04's OpenSSH. |
| Verified | A laptop with OpenSSH 10.3 negotiated mlkem768x25519-sha256 with github.com, 2026-12-07. |
| Not verified | That github.com accepts sntrup761x25519-sha512 from the box's 9.6 client; GitHub announced it in 2025, and this was not tested from the box. |
| Where | `ansible/roles/deploy-user/files/vps-release` |
| Component | external (`ssh-github`) |

#### SSH key exchange

| | |
|---|---|
| Post-quantum status | **Hybrid**; ASD's long-term target: below |
| Purpose | Confidentiality of administration and site plays over SSH. |
| Algorithm | sntrup761x25519-sha512@openssh.com first, then curve25519-sha256 and diffie-hellman-group-exchange-sha256. |
| Key or output size | Streamlined NTRU Prime 761 with X25519 |
| Library and version | OpenSSH 9.6p1 (Ubuntu 24.04); the list is pinned as ssh_kex in group_vars/all.yml (devsec.hardening 11.0.0's default for OpenSSH 8.5 and later), with mlkem768x25519-sha256 put first where sshd is 9.9 or later. |
| Lifetime and rotation | Ephemeral, per connection. |
| Replacement | mlkem768x25519-sha256 first, once the server runs OpenSSH 9.9 or later (Ubuntu 26.04). |
| Blocker | OpenSSH 9.6 has no ML-KEM key exchange. ASD does not list NTRU Prime, so the hybrid's protection rests on a scheme outside ASD's list. |
| Verified | The live-state sshd check fails unless the running sshd lists a hybrid first, for deploy and admin as well; check-scaffold-invariants.py fails unless the pin starts with one. sshd -T on a production server lists sntrup761x25519-sha512@openssh.com first, 2026-12-07. devsec's vars/main.yml at 11.0.0 read from GitHub. |
| Where | `ansible/roles/ssh-hardening/tasks/main.yml`<br>`ansible/group_vars/all.yml`<br>`scripts/cis/live-state.sh` |
| Component | scaffold (`ssh-kex`) |

#### Backup transport to S3

| | |
|---|---|
| Post-quantum status | **Hybrid**; ASD's long-term target: below |
| Purpose | Confidentiality of the backup upload; the payload is already encrypted by restic. |
| Algorithm | TLS 1.3 from Go's crypto/tls, whose default groups put X25519MLKEM768 first. |
| Key or output size | ML-KEM-768 with X25519 where the endpoint accepts it, otherwise X25519. |
| Library and version | restic 0.20.0, built with Go 1.27.4. |
| Lifetime and rotation | Ephemeral, per connection. |
| Replacement | X25519MLKEM1024 or ML-KEM-1024 alone, once Go offers it. |
| Blocker | Go negotiates ML-KEM-768 only. The risk is small, because the payload is restic ciphertext and SigV4 never sends the secret key. |
| Verified | restic version of the pinned 0.20.0 release build reported go1.27.4, 2026-12-07. Until a server's host play installs the new pin it runs restic 0.17.3 (Go 1.23.3), which offers only the pre-standard Kyber draft. |
| Not verified | The group restic 0.20.0 actually negotiates with S3. |
| Where | `ansible/roles/backup/defaults/main.yml` |
| Component | scaffold (`tls-restic`) |

#### Browser-facing TLS key exchange

| | |
|---|---|
| Post-quantum status | **Hybrid**; ASD's long-term target: below |
| Purpose | Confidentiality of every request and response between a browser and Caddy, including sign-in. |
| Algorithm | TLS 1.3 with X25519MLKEM768 when the client offers it, otherwise X25519 or P-256; TLS 1.2 (ECDHE) is still accepted. |
| Key or output size | ML-KEM-768 with X25519 |
| Library and version | Caddy 2.11.9 (Go crypto/tls), pinned by digest in docker/caddy.base.yml; no curves directive, so Go's defaults apply. |
| Lifetime and rotation | Ephemeral, per connection. |
| Replacement | X25519MLKEM1024 or ML-KEM-1024 alone, once Go and browsers offer it. |
| Blocker | Browsers and Go negotiate ML-KEM-768 only; a client without the hybrid (older browsers, Ubuntu 24.04's OpenSSL 3.0) falls back to classical X25519. |
| Verified | CI probes the pinned Caddy image, and the post-provision smoke test probes the public endpoint, each offering only X25519MLKEM768. Negotiated TLS1.3 group X25519MLKEM768 against a production server with openssl s_client -groups X25519MLKEM768 (OpenSSL 3.5.6), 2026-12-07, on Caddy 2.11.7; the Go probe negotiated X25519MLKEM768 with the 2.11.9 image on 2026-12-07. |
| Where | `docker/caddy.base.yml`<br>`scripts/server/check-tls-pq.sh`<br>`scripts/tls-probe/main.go` |
| Component | scaffold (`tls-web-kex`) |

#### Browser-facing TLS record encryption

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: below |
| Purpose | Encrypts and authenticates the data in each TLS 1.3 connection once the keys are agreed. |
| Algorithm | AES-128-GCM was negotiated with a client that also offers AES-256-GCM and ChaCha20-Poly1305. |
| Key or output size | 128-bit |
| Library and version | Caddy 2.11.9 (Go crypto/tls) |
| Lifetime and rotation | Per connection. |
| Replacement | AES-256-GCM for TLS 1.3. |
| Blocker | Go's crypto/tls chooses the TLS 1.3 cipher suite itself and ignores a configured list for TLS 1.3, so Caddy cannot ask for AES-256 (stated from Go's documentation, not re-read for this entry). |
| Verified | openssl s_client -brief against a production server reported TLS_AES_128_GCM_SHA256, 2026-12-07, on Caddy 2.11.7. |
| Where | `docker/caddy.base.yml` |
| Component | scaffold (`tls-web-record`) |

#### Caddy to app, and app to the gateway's member list

| | |
|---|---|
| Post-quantum status | **Not applicable**; ASD's long-term target: not applicable |
| Purpose | Requests between containers on the same host. |
| Algorithm | None; plain HTTP on a private Docker network that only Caddy and the app share. |
| Key or output size | None |
| Library and version | Docker networking |
| Lifetime and rotation | Not applicable. |
| Replacement | None. |
| Blocker | None. |
| Verified | Caddy's routes and the kit's members client read, 2026-12-07. |
| Where | `docker/render-caddy-routes.sh`<br>backbar-dev/circuit `gateway/members.go` |
| Component | scaffold (`internal-http`) |
<!-- crypto:transit:end -->

## At rest

<!-- crypto:rest:begin -->
#### SOPS data key wrapped to classical age keys (servers built before hybrid keys)

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Wraps each file's data key to the server, owner and recovery keys. |
| Algorithm | age X25519 recipients; each wrapped key is sealed with ChaCha20-Poly1305 under a 128-bit file key. |
| Key or output size | X25519 |
| Library and version | age 1.1.1 (Ubuntu archive) made the server keys; sops embeds filippo.io/age 1.3.1. |
| Lifetime and rotation | Keys live until replaced; ciphertexts stay in git history for ever. |
| Replacement | Hybrid age recipients (mlkem768x25519), then re-encryption and rotation of every secret (docs/post-quantum-plan.md). |
| Blocker | Existing installs must re-key and rotate, because a copy of the repository taken today could be decrypted once a large quantum computer exists. This is the platform's main harvest-now, decrypt-later exposure. |
| Verified | dpkg-query on a production server reports age 1.1.1, 2026-12-07; sops go.mod at v3.13.3 pins filippo.io/age v1.3.1. |
| Where | `ansible/roles/deploy-user/tasks/main.yml`<br>`scripts/server/sops-server-key.py`<br>`docs/13-secrets.md` |
| Component | scaffold (`sops-age-classic`) |

#### SOPS data key wrapped to hybrid age keys (new installs)

| | |
|---|---|
| Post-quantum status | **Hybrid**; ASD's long-term target: below |
| Purpose | As above, for servers and laptops whose keys were made with age-keygen -pq. |
| Algorithm | age mlkem768x25519 recipients (HPKE with the X-Wing style hybrid of ML-KEM-768 and X25519); payload sealed with ChaCha20-Poly1305 under a 128-bit file key. |
| Key or output size | ML-KEM-768 with X25519; 128-bit file key |
| Library and version | age 1.3.2 release, checksum-pinned, makes the server key (deploy-user role); setup.sh age-keys makes the owner and recovery keys with the laptop's age 1.3.0 or later; sops 3.12.0 or later reads them. |
| Lifetime and rotation | As above. |
| Replacement | An ML-KEM-1024 recipient type, and a 256-bit file key, if age adds them. |
| Blocker | age defines only the ML-KEM-768 hybrid, its file key is 128 bits by specification, and ASD does not list ChaCha20. A file encrypted to both a hybrid and a classical recipient is only as strong as the classical one, so every recipient must be hybrid before the gain is real. |
| Verified | test_vps_secrets_render.py round-trips a file encrypted to a hybrid server key and a classical owner key through sops and the render step, and test-restore-rekey.sh re-keys a repository to a hybrid server key, both in CI with the pinned age. age v1.3.0 release notes (post-quantum recipients age1pq1, age-keygen -pq) and sops CHANGELOG 3.12.0 (support hybrid post-quantum identities, getsops/sops#2033); a local round trip with age 1.3.2 and sops 3.13.3, 2026-12-07. |
| Not verified | The 128-bit file key is stated from the age specification (c2sp.org/age) and was not re-read for this entry. |
| Where | `ansible/roles/deploy-user/tasks/main.yml`<br>`ansible/roles/deploy-user/defaults/main.yml`<br>`scripts/server/setup.sh`<br>`docs/13-secrets.md` |
| Component | scaffold (`sops-age-hybrid`) |

#### Gateway sealing of TOTP secrets and card codes

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: met |
| Purpose | Encrypts the gateway's stored second-factor secrets. |
| Algorithm | AES-256-GCM |
| Key or output size | 256-bit |
| Library and version | Go crypto/aes and crypto/cipher |
| Lifetime and rotation | DATA_ENCRYPTION_KEY, with a _PREVIOUS key during rotation (the gateway's key-management policy). |
| Replacement | None. |
| Blocker | None. |
| Verified | The gateway's inventory at 4a165a2. |
| Where | backbar-dev/interlock `security/policies/crypto-inventory.md` |
| Component | gateway (`gateway-at-rest`) |

#### Backup repository encryption

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: met |
| Purpose | Encrypts and authenticates every backup in S3. |
| Algorithm | AES-256-CTR with Poly1305-AES; the master key is unlocked by a password through scrypt; blobs are named by SHA-256. |
| Key or output size | 256-bit AES key, 128-bit Poly1305-AES keys |
| Library and version | restic 0.20.0 |
| Lifetime and rotation | The repository master key lives as long as the repository; the password is in secrets/backup and can be changed with restic key passwd. |
| Replacement | None. |
| Blocker | None. |
| Verified | restic's doc/design.rst at v0.20.0, 2026-12-07. |
| Not verified | That the repositories' 0.17.3-era data uses the same construction; the repository format (version 2) has not changed since, but the older document was not read. |
| Where | `ansible/roles/backup/defaults/main.yml` |
| Component | scaffold (`restic-repo`) |

#### S3 server-side encryption

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: met |
| Purpose | Encrypts the backup and log buckets at AWS. |
| Algorithm | SSE-S3, AES-256 |
| Key or output size | 256-bit |
| Library and version | AWS |
| Lifetime and rotation | Managed by AWS. |
| Replacement | None. |
| Blocker | None. |
| Verified | SSEAlgorithm AES256 in both setup scripts. |
| Where | `scripts/server/aws-backup-setup.py`<br>`scripts/server/aws-logs-setup.py` |
| Component | external (`s3-sse`) |

#### SOPS value encryption

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: met |
| Purpose | Encrypts every secret value committed under secrets/. |
| Algorithm | AES-256-GCM, one data key per file. |
| Key or output size | 256-bit |
| Library and version | sops 3.13.3, checksum-pinned. |
| Lifetime and rotation | The data key changes whenever a file is re-encrypted with sops rotate; old ciphertexts stay in git history. |
| Replacement | None. |
| Blocker | None. |
| Verified | sops_mac and values carry ENC[AES256_GCM,...] in the committed files. |
| Where | `ansible/roles/deploy-user/defaults/main.yml` |
| Component | scaffold (`sops-data`) |

#### Encrypted swap

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: met |
| Purpose | Keeps swapped memory unreadable after power-off. |
| Algorithm | dm-crypt plain, aes-xts-plain64, with a fresh random key at every boot. |
| Key or output size | 512-bit XTS key (two AES-256 keys) |
| Library and version | cryptsetup (Ubuntu 24.04) |
| Lifetime and rotation | One boot. |
| Replacement | None. |
| Blocker | None. |
| Verified | The crypttab line in roles/common. |
| Where | `ansible/roles/common/tasks/main.yml` |
| Component | scaffold (`swap`) |
<!-- crypto:rest:end -->

## Signatures

<!-- crypto:signature:begin -->
#### Package repository signatures (Ubuntu archive, Docker)

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | apt installs only packages signed by the archive's key. |
| Algorithm | OpenPGP, RSA |
| Key or output size | RSA 4096 |
| Library and version | apt and GnuPG (sqv on newer releases) |
| Lifetime and rotation | The vendors'. |
| Replacement | Post-quantum archive signatures from the vendors. |
| Blocker | Canonical and Docker. |
| Verified | Not verified. |
| Not verified | The key sizes of the archive keys on the box were not read for this entry. |
| Where | `ansible/roles/docker/tasks/main.yml` |
| Component | external (`apt-signatures`) |

#### Commit signing and the release-tree check

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | The box deploys only a commit signed by a key in allowed_signers. |
| Algorithm | SSH signatures (Ed25519) checked by git verify-commit against /etc/ssh/allowed_signers. |
| Key or output size | Ed25519 |
| Library and version | git and OpenSSH ssh-keygen -Y on the box. |
| Lifetime and rotation | Each signer's key lives until removed from deploy_allowed_signers. |
| Replacement | A dual signature, classical and post-quantum, both required (docs/post-quantum-plan.md). |
| Blocker | OpenSSH 10.6 can make ssh-mldsa44-ed25519 keys, but the box verifies with 9.6, and whether git's SSH signing works with that key type was not tested. ML-DSA-44 is below ASD's target. A forgery needs a quantum computer at the time of the attack. |
| Verified | vps-release reads gpg.ssh.allowedSignersFile and runs verify-commit. |
| Where | `ansible/roles/deploy-user/files/vps-release`<br>`docs/15-release-tree.md` |
| Component | scaffold (`commit-signing`) |

#### Signed identity assertion (gateway to app)

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | An app accepts a request's identity headers only with a valid assertion signed by the gateway. |
| Algorithm | Compact JWS, EdDSA (Ed25519) only; kid is an RFC 7638 thumbprint (SHA-256). |
| Key or output size | Ed25519; assertions capped at 8 KiB |
| Library and version | Go crypto/ed25519 with filippo.io/edwards25519 1.2.0 (kit gateway package) |
| Lifetime and rotation | Each assertion lives 60 seconds; the signing key is rotated over three deployments (the gateway's key-management policy). |
| Replacement | An ML-DSA-87 note in its own header (the gateway's identity contract version 2), with a per-app policy that names one algorithm and never falls back (docs/post-quantum-plan.md). |
| Blocker | The work, not the library. Go 1.27 added crypto/mldsa with ML-DSA-87 (4,627-byte signatures), and the kit builds with go1.27.4. The gateway's half is in review (vps-scaffold-auth PR 190); the kit must read the second header and key file, accept up to 16 KiB for that note, and take an app's policy. Short lifetimes mean only a live forgery matters. |
| Verified | Kit at 345f9d3 read; AssertionAlg = "EdDSA", maxAssertion = 8 << 10. src/crypto/mldsa exists at go1.27.0 and go1.27.4 but not at go1.26.0 (read from golang/go on GitHub, 2026-12-07). |
| Where | backbar-dev/circuit `gateway/assertion.go`<br>backbar-dev/interlock `security/policies/crypto-inventory.md` |
| Component | kit (`identity-assertion`) |

#### SSH host keys

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Proves the server's identity to an SSH client. |
| Algorithm | Ed25519, with RSA-4096 kept for older clients. |
| Key or output size | Ed25519; RSA 4096 |
| Library and version | OpenSSH 9.6p1 |
| Lifetime and rotation | Made when the server is built; replaced only by a rebuild. |
| Replacement | The hybrid ssh-mldsa44-ed25519 host key, beside Ed25519. |
| Blocker | OpenSSH 10.6 (2026-10-06) enabled ssh-mldsa44-ed25519, but Ubuntu 24.04 ships 9.6. ML-DSA-44 is below ASD's ML-DSA-87 target. An attacker needs a quantum computer at the time of the connection. |
| Verified | ssh_host_key_files in group_vars/all.yml; OpenSSH's release notes for 10.4 (experimental) and 10.6 (enabled), read 2026-12-07. |
| Where | `ansible/group_vars/all.yml` |
| Component | scaffold (`ssh-host-keys`) |

#### SSH user keys (deploy, admin, GitHub deploy key)

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Authenticates the operator and the box's read-only deploy key. |
| Algorithm | Ed25519 |
| Key or output size | Ed25519 |
| Library and version | OpenSSH |
| Lifetime and rotation | Until rotated by hand; rotate.sh covers machine-made secrets only (vps-base-template PR 269, open). |
| Replacement | ssh-mldsa44-ed25519 keys for deploy and admin once the servers run OpenSSH 10.6 or later; for the GitHub deploy key, when GitHub accepts the type. |
| Blocker | Ubuntu 24.04's OpenSSH 9.6 on the servers. Whether GitHub accepts ssh-mldsa44-ed25519 keys was not checked. |
| Verified | Not verified. |
| Not verified | The key type of every operator's key; Ed25519 is what the docs ask for. |
| Where | `ansible/roles/deploy-user/tasks/main.yml` |
| Component | scaffold (`ssh-user-keys`) |

#### Browser-facing TLS certificates

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Proves the server's identity to the browser during the handshake. |
| Algorithm | ECDSA P-256 leaf key; Let's Encrypt chain signed with ECDSA and SHA-384. |
| Key or output size | P-256 |
| Library and version | Caddy's ACME client (certmagic) and Let's Encrypt. |
| Lifetime and rotation | Caddy renews the certificate automatically, well before the 90-day expiry. |
| Replacement | ML-DSA certificates, or Merkle Tree Certificates, from a publicly trusted CA. |
| Blocker | No publicly trusted CA issues post-quantum certificates, and browsers do not accept them. A forged certificate needs a quantum computer at the time of the attack, so recorded traffic is not exposed by this entry. |
| Verified | Leaf key read from a production server's certificate with openssl x509, 2026-12-07. |
| Where | `docker/caddy.base.yml` |
| Component | scaffold (`tls-web-cert`) |

#### GitHub's web-flow key (merge commits made on GitHub)

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Lets the release tree accept merges made in GitHub's web interface and by Renovate. |
| Algorithm | OpenPGP RSA |
| Key or output size | RSA 4096 (968479A1AFF927E37D1A566BB5690EEEBB952194); the RSA 2048 key it replaced expired in January 2024. |
| Library and version | GnuPG on the box |
| Lifetime and rotation | GitHub's; the pinned primary fingerprints limit what a downloaded key file can add. |
| Replacement | A post-quantum OpenPGP key from GitHub, or no web-flow merges. |
| Blocker | GitHub. |
| Verified | gpg --show-keys on github.com/web-flow.gpg, 2026-12-07. |
| Where | `ansible/roles/deploy-user/defaults/main.yml` |
| Component | external (`web-flow-gpg`) |

#### Passkeys (WebAuthn)

| | |
|---|---|
| Post-quantum status | **Vulnerable**; ASD's long-term target: below |
| Purpose | Signs a person in. |
| Algorithm | ES256 (ECDSA P-256 with SHA-256) |
| Key or output size | P-256 |
| Library and version | The gateway's verifier |
| Lifetime and rotation | Until the person removes the passkey. |
| Replacement | A post-quantum COSE algorithm, when browsers and authenticators offer one. |
| Blocker | Browsers and authenticators. |
| Verified | The gateway's inventory at 4a165a2. |
| Where | backbar-dev/interlock `security/policies/crypto-inventory.md` |
| Component | gateway (`webauthn`) |
<!-- crypto:signature:end -->

## Integrity

<!-- crypto:integrity:begin -->
#### AIDE file integrity

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: met |
| Purpose | Detects changes to the host's binaries and configuration. |
| Algorithm | Checksums = H, every hash AIDE was built with, SHA-512 among them. |
| Key or output size | Up to 512-bit output |
| Library and version | aide 0.18.6 (Ubuntu 24.04) |
| Lifetime and rotation | The database is rebuilt after intended changes. |
| Replacement | None. |
| Blocker | None. |
| Verified | /etc/aide/aide.conf on a production server, read-only, 2026-12-07. |
| Where | `ansible/roles/baseline-hardening/tasks/main.yml` |
| Component | scaffold (`aide`) |

#### Content hashes that are not a security control

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: below |
| Purpose | Asset fingerprints, migration checksums, brand pack hashes, Monitor's evidence manifest and the Block template's fingerprints and Subresource Integrity. |
| Algorithm | SHA-256 |
| Key or output size | 256-bit output |
| Library and version | Go crypto/sha256; Hugo's fingerprint function |
| Lifetime and rotation | Changes with the content. |
| Replacement | SHA-384 or SHA-512 for Subresource Integrity in the Block template, which is ours on both ends. |
| Blocker | None. |
| Verified | The kit at 345f9d3, the Block template at ade0323 and the collector at b270942 read. Monitor's manifest is not signed; its integrity rests on file permissions. |
| Where | backbar-dev/circuit `assets/assets.go`<br>backbar-dev/block `layouts/_partials/scripts.html`<br>backbar-dev/monitor-collector `internal/snapshot/write.go` |
| Component | kit (`content-hashes`) |

#### Session cookies, device cookies and keyed hashes

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: below |
| Purpose | The gateway's session cookie and keyed hashes, and the kit's device cookie, cannot be forged without the server's secret. |
| Algorithm | HMAC-SHA256 |
| Key or output size | 256-bit keys |
| Library and version | Go crypto/hmac |
| Lifetime and rotation | The kit's device key revokes every device cookie when changed; the gateway's are in its key-management policy. |
| Replacement | HMAC-SHA-384 or HMAC-SHA-512 if ASD's list requires it. |
| Blocker | None outside the platform. |
| Verified | Kit at 345f9d3 read. |
| Not verified | Whether ASD's long-term list keeps HMAC-SHA-256; it is marked below here because the hash target is SHA-384 or SHA-512. |
| Where | backbar-dev/circuit `device/device.go`<br>backbar-dev/interlock `security/policies/crypto-inventory.md` |
| Component | kit (`hmac-cookies`) |

#### Image digests and pinned download checksums

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: below |
| Purpose | Every image is pulled by digest and every downloaded tool (sops, restic, age, the ComplianceAsCode zip) is checked against a pinned hash. |
| Algorithm | SHA-256 |
| Key or output size | 256-bit output |
| Library and version | Docker and OCI registries; Ansible get_url checksums. |
| Lifetime and rotation | Changes with each pin. |
| Replacement | SHA-512 digests where the format allows; SHA-384 or SHA-512 for the download checksums, which are ours to choose. |
| Blocker | OCI registries and Renovate work in sha256 digests. The download checksums have no blocker, only the work. |
| Verified | check-image-pins.sh requires @sha256 pins. |
| Where | `scripts/server/check-image-pins.sh`<br>`ansible/roles/deploy-user/defaults/main.yml` |
| Component | scaffold (`image-digests`) |

#### Legacy Python cookie reader (kit, read only)

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: below |
| Purpose | Reads an older Flask or Django app's signed cookie once, then rewrites it in the kit's format. |
| Algorithm | itsdangerous HMAC-SHA1 |
| Key or output size | 160-bit output |
| Library and version | Go crypto/hmac and crypto/sha1 |
| Lifetime and rotation | Opt-in, only during a migration. |
| Replacement | Remove once no app migrates from Python. |
| Blocker | None; an app opts in. |
| Verified | Kit at 345f9d3 read. |
| Where | backbar-dev/circuit `device/legacy.go` |
| Component | kit (`legacy-cookie`) |

#### Log export hash chain

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: below |
| Purpose | Makes deletion or editing of an exported log archive detectable. |
| Algorithm | SHA-256 of each archive, chained onto the previous link. |
| Key or output size | 256-bit output |
| Library and version | coreutils sha256sum |
| Lifetime and rotation | The chain runs for the life of the server. |
| Replacement | SHA-384 or SHA-512 links, started as a new chain segment so the old links still verify. |
| Blocker | None outside the platform; the verifier (vps-base-template PR 268, open) must learn the new links first. |
| Verified | log-export.sh lines that compute archive_sha and link_sha. |
| Where | `ansible/roles/log-export/files/log-export.sh` |
| Component | scaffold (`log-chain`) |

#### Inbound webhook signatures

| | |
|---|---|
| Post-quantum status | **Symmetric**; ASD's long-term target: below |
| Purpose | An app or the site orchestrator acts on a webhook only when its HMAC matches. |
| Algorithm | HMAC-SHA256 (Standard Webhooks and GitHub's X-Hub-Signature-256) |
| Key or output size | At least 256-bit secrets |
| Library and version | Go crypto/hmac |
| Lifetime and rotation | One secret, or two during rotation. |
| Replacement | A stronger MAC where the sender offers one. |
| Blocker | GitHub signs with SHA-256 only. |
| Verified | Kit at 345f9d3 read. |
| Where | backbar-dev/circuit `webhook/webhook.go` |
| Component | kit (`webhooks`) |

#### Induction CLI

| | |
|---|---|
| Post-quantum status | **Not applicable**; ASD's long-term target: not applicable |
| Purpose | Checks that the operator's tools and commit signing are set up; it signs and encrypts nothing itself. |
| Algorithm | None of its own; it relies on the commit signing and SSH entries above. |
| Key or output size | None |
| Library and version | The system OpenSSH, git, sops and age. |
| Lifetime and rotation | Not applicable. |
| Replacement | None. |
| Blocker | None. |
| Verified | Induction at 2d4dad8 read. |
| Where | backbar-dev/induction `internal/cli/doctor.go` |
| Component | induction (`induction`) |
<!-- crypto:integrity:end -->

## Keeping the inventory current

Add or change an entry in `docs/assurance/crypto-inventory.yaml`, then run
`python3 scripts/assurance/crypto_inventory.py write` and commit both files.
The check refuses an entry with a missing field, a vulnerable entry without a
replacement and a blocker, an entry that says neither how it was verified nor
what was not, a path that does not exist, and any wording that claims the
platform is safe from a quantum attacker.
