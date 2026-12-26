# Security Model & Evaluation

This document defines **how we evaluate the security of a provisioned VPS** — which
benchmark governs each layer, which tool measures it, and which controls we
deliberately accept as not-applicable. It is the companion to
[06-auditing.md](06-auditing.md), which covers *how to run* each tool.

## What we are protecting

A single, single-tenant **cloud VPS** (~2 GB RAM, single root disk) running
`docker-ce` + a Caddy reverse proxy that fronts a handful of web-app containers.
This is **not** a multi-user enterprise server and **not** bare metal. That shapes
the whole evaluation: the real attack surface is the internet-facing web apps, the
Docker daemon and containers, SSH, and the host OS — in roughly that order. Several
classic CIS controls (separate disk partitions, GRUB console passwords, removable
media) assume hardware and an operating model this host does not have, and are
accepted as exceptions rather than chased.

## The layered model

Each layer has one governing benchmark and one tool that measures it. Nothing is a
"custom script that seems reasonable" — every layer maps to an industry standard.

| Layer | Governing benchmark | Enforced by | Verified by |
|-------|--------------------|-------------|-------------|
| **Host OS** | CIS Ubuntu 24.04 LTS **Level 2 – Server** (v1.0.0), tailored for a Docker host; v2.0.0 as well since 2026-12-06 | `os-hardening`, `ssh-hardening`, `baseline-hardening`, `common`, `firewall` roles (devsec.hardening + custom) | `audit-openscap.yml` (OpenSCAP + SSG + tailoring), the score of record; v2.0.0 by Lockdown's audit under syver in `make cis-scan` |
| **Host (2nd opinion)** | Lynis hardening index (not a benchmark — a drift signal) | same roles | `audit-lynis.yml` |
| **Docker daemon / host** | CIS Docker Benchmark **§1–4** | `docker` + `firewall` + `baseline-hardening` roles | `audit-docker.yml` (docker-bench-security) |
| **Containers (runtime)** | CIS Docker Benchmark **§5** | per-service compose declarations (`caddy.base.yml`, `apps/*/docker-compose.yml`) | `audit-compose.yml` on the host; the server repo's compose smoke test runs the same checker over the declared compose config and again on the containers it starts; KICS lints the scaffold's own compose files in `compliance-audits.yml` |
| **Images (supply chain)** | Trivy CVE policy + Dockle best-practice | digest pins + `vps-image-age` + Renovate bump PRs (self-hosted runner) | servers: the on-box `vuln-scan` (Trivy, daily, every running image); scaffold: Trivy and Dockle on the pinned Caddy in `compliance-audits.yml` |

### Why these tools, and the version reality

- **OpenSCAP + ComplianceAsCode/SSG** is the standard way to get an
  auditor-recognised, SCAP/XCCDF CIS report for free. **Note:** Ubuntu's
  `ssg-debderived` package ships datastreams only up to `ubuntu2204`, so the audit
  uses one pinned **upstream** ComplianceAsCode release for 24.04 (0.1.83, checked
  by SHA-256 before use; `ansible/cis/content.yml`). That release implements
  CIS Ubuntu 24.04 **v1.0.0**, and CIS published **v2.0.0** in June 2026, so
  the OpenSCAP report measures against v1.0.0. State the version in any audit
  record. CI fails when the level or version stated in the table above differs
  from the profile the scans use (`scripts/cis/rule-map.py check`).
- **Lynis** is actively maintained and useful as a *drift detector / second
  opinion* — not a KPI. A high hardening index means "follows common best
  practice", not "is secure"; it does not test the app surface. Read it
  qualitatively; do not over-harden to chase the number.
- **docker-bench-security** still targets **CIS Docker Benchmark v1.6.0** (current
  is v1.9.0, September 2026) and only inspects the **daemon/host**. We keep it for §1–4 and accept
  the version lag, but it does **not** verify per-container controls — which is why
  `audit-compose.yml` exists.
- **devsec.hardening** is our *enforcement* baseline, an independent opinionated
  standard — **not** a CIS implementation. Do not assume a high CIS score just
  because the roles ran; reconcile the roles against the OpenSCAP report, which is
  the measurement of record. For a human-readable CIS reference, see
  `ansible-lockdown/UBUNTU24-CIS`.
- **STIG** is out of scope unless a federal/contractual mandate appears.

## Exceptions register

These are the controls we **accept as not applicable or intentional trade-offs**,
with the rationale.

### The CIS rule map

`ansible/cis/rule-map.tsv` records how the scaffold answers every rule the CIS
Ubuntu 24.04 Level 2 Server profile selects, in the pinned ComplianceAsCode
release (`ansible/cis/profile-rules.tsv`). Each rule has one of five statuses.

- **implemented**: a task in the named role does it, and that task carries the
  tag `cis:<rule>`, so `grep -rn cis:<rule> ansible/roles` finds it.
- **default**: Ubuntu 24.04 meets the rule as installed, and no task changes it.
- **excepted**: the tailoring deselects the rule, for the reason in the section
  below that the map names.
- **notapplicable**: the scanner finds the rule does not apply to these servers,
  with the reason in the map.
- **open**: a known gap, left selected so that the scan keeps reporting it until
  it is fixed or excepted.

CI (`scripts/cis/rule-map.py check`) fails on a selected rule missing from the
map, on a `cis:` tag naming a rule the map does not list or does not mark
implemented, on an implemented rule with no tagged task in its role, and when the
tailoring file or the sections below differ from what the map produces. The
tailoring file (`ansible/files/openscap/ssg-ubuntu2404-tailoring.xml`) and the
sections below are generated: change the map, then run
`python3 scripts/cis/rule-map.py write`. When the ComplianceAsCode pin moves,
first run `python3 scripts/cis/rule-map.py profile <datastream>` to refresh the
profile list, and add or remove map rows until the check passes.

The Level 1 profile in the tailoring deselects the same rules, where Level 1
selects them.

One map serves both benchmark versions. Its fifth column gives the CIS
Ubuntu 24.04 v2.0.0 recommendations each ComplianceAsCode rule answers, or
`-` where v2.0.0 dropped the v1.0.0 recommendation (the nftables and iptables
firewalls, for example). A row named `v2:<number>` stands for a v2.0.0
recommendation that no ComplianceAsCode rule covers, with the same statuses;
an implemented one has a task tagged `cisv2:<number>`.
`ansible/cis/v2-recommendations.tsv` lists all 333 v2.0.0 recommendations by
number, level and type, without their titles, and CI fails when one appears
in no row, when a row names a number v2.0.0 does not have, or when a
`cisv2:` tag and the map disagree. The sections below list both kinds of
number.

### Host OS: the rules the tailoring deselects

<!-- cis-exceptions:begin (generated from ansible/cis/rule-map.tsv by scripts/cis/rule-map.py write; edit the map, not this section) -->

#### Availability over halting on a full audit disk

The benchmark asks auditd to halt the server or drop to single-user mode when the audit disk fills. On a remote server with no console, that takes every site down and locks us out. auditd suspends logging and writes to syslog instead; the logs are rotated, the disk is watched, and the alert goes to ntfy.

ComplianceAsCode rules (CIS v1.0.0): `auditd_data_disk_error_action` (Level 2 only), `auditd_data_disk_full_action` (Level 2 only), `auditd_data_retention_admin_space_left_action` (Level 2 only), `auditd_data_retention_space_left_action` (Level 2 only).

CIS v2.0.0 recommendations: 6.2.2.3, 6.2.2.4.

#### Console-less server

A GRUB password protects against someone at the physical console. A rented server has no console of ours; recovery goes through the provider's console or a rebuild, and a GRUB password would lock that recovery out.

ComplianceAsCode rules (CIS v1.0.0): `grub2_password`, `grub2_uefi_password`.

CIS v2.0.0 recommendations: 1.4.1.

#### Docker host requirements

Docker's overlay2 storage driver needs the overlay module, and published container ports need IPv4 forwarding. Disabling either stops every container. Setting `net.ipv4.ip_forward=1` also sets `net.ipv4.conf.all.forwarding` and `net.ipv4.conf.default.forwarding`, so one setting answers the three v2.0.0 forwarding recommendations, two of them Level 1; the benchmark notes that some hosts need forwarding. IPv6 forwarding stays off.

ComplianceAsCode rules (CIS v1.0.0): `kernel_module_overlayfs_disabled` (Level 2 only), `sysctl_net_ipv4_ip_forward`.

CIS v2.0.0 recommendations: 1.1.1.6, 3.3.1.1, 3.3.1.2, 3.3.1.3.

#### Off-host logs go by log export

The benchmark sends logs off the server through rsyslog, protected by TLS. These servers do not forward through rsyslog: log export ships the journal and the audit log over HTTPS to an Object-Locked bucket with a write-only key, which meets the same need. There is no rsyslog stream to encrypt and no CA to configure; `rsyslog-gnutls` is installed, unused.

CIS v2.0.0 recommendations: 6.1.2.5, 6.1.2.9, 6.1.2.10.

#### Passwordless sudo for deploy and admin

The benchmark asks sudo for a password every time. Two accounts use sudo without one, and the owner accepted both on 2026-12-06. In restricted mode (docs/05) the deploy account may run only the root-owned deploy wrapper, and the app-manage helper where app-manage verbs are configured. The admin account has full passwordless sudo for site plays and break-glass work. Both accounts sign in over SSH with keys only, and restricted mode is in force on every production server. auditd records every sudo call and every change to the sudoers files, log export copies the journal and the audit log to an Object-Locked bucket off the server, and there is a single operator.

ComplianceAsCode rules (CIS v1.0.0): `sudo_require_authentication` (Level 2 only).

CIS v2.0.0 recommendations: 5.2.4.

#### Single-address server

The benchmark asks sshd to listen only on a chosen address. These servers have one public address and no private network, and a rebuilt server (restore.sh) comes up on a new address, so binding sshd to the old one would lock everyone out of the rebuild. SSH accepts keys only, from two named accounts, behind fail2ban and the firewall.

CIS v2.0.0 recommendations: 5.1.24.

#### Single-disk cloud image

A cloud server has one root filesystem, and a separate partition for `/home`, `/var`, `/var/log`, `/var/log/audit` or `/var/tmp` would need the image rebuilt and repartitioned. The benchmark accepts this for cloud images. `/tmp` and `/var/tmp` are size-capped tmpfs mounts with nodev, nosuid and noexec, so their rules pass.

ComplianceAsCode rules (CIS v1.0.0): `partition_for_home` (Level 2 only), `partition_for_var` (Level 2 only), `partition_for_var_log` (Level 2 only), `partition_for_var_log_audit` (Level 2 only), `partition_for_var_tmp` (Level 2 only).

CIS v2.0.0 recommendations: 1.1.2.3.1, 1.1.2.4.1, 1.1.2.5.1, 1.1.2.6.1, 1.1.2.7.1.

#### The firewall is UFW

The firewall is UFW, with Docker-aware filtering in the DOCKER-USER chain. CIS Ubuntu 24.04 v2.0.0 keeps UFW as its only firewall (4.1), and the tailoring tells ComplianceAsCode so (`var_network_filtering_service`, `ansible/cis/tailoring-values.tsv`). UFW writes its rules through iptables-nft, so the kernel holds `ip filter` tables rather than the `inet` table, loopback rules and `/etc/nftables.conf` that these v1.0.0 rules look for. They describe a stand-alone nftables firewall, which the server does not run, and `nftables.service` is masked so that no second ruleset can load beside UFW's.

ComplianceAsCode rules (CIS v1.0.0): `nftables_rules_permanent`, `set_nftables_loopback_traffic`, `set_nftables_table`.

<!-- cis-exceptions:end -->

> **Satisfied, not excepted** (kept selected and driven to *pass* by the roles):
> `/tmp` and `/var/tmp` are size-capped tmpfs mounts (`os-hardening`), which
> satisfies `partition_for_tmp` and the `mount_option_tmp_*` and
> `mount_option_var_tmp_*` rules; the full CIS L2 audit ruleset is loaded and
> locked (`-e 2`); and AIDE is installed, initialised and checked daily.

### Scanner `error` results

No rule reports `error` since 2026-12-06. Until then eleven did, and this
register put the cause down to UFW and the filesystem sweeps. Both claims were
wrong. Every one of the eleven is a ComplianceAsCode SCE rule, a shell script
inside the datastream. oscap unpacks those scripts into `/tmp/oscap.XXXXXX`
(the path is compiled in) without the execute bit, `/tmp` is mounted noexec on
these servers, and oscap then hands each script to a helper named
`oscap-run-sce-script`, which Ubuntu's `openscap-scanner` package does not
ship. The scaffold now installs a small helper of its own
(`ansible/files/openscap/oscap-run-sce-script`), used by `audit-openscap.yml`
and the weekly scan, which runs only a script inside a root-only directory
that oscap made.

Once evaluated, the eleven gave these results on a fresh Lima build
(2026-12-06):

| SSG rule(s) | Result | Notes |
|-------------|--------|-------|
| `check_ufw_active`, `set_ufw_default_rule`, `set_ufw_loopback_traffic`, `set_nftables_base_chain` | pass | |
| `ufw_rules_for_open_ports` | pass on a server | The check lists every port listening off loopback and looks for each in `ufw status`. On the Lima VM it fails, because Lima turns on mDNS in systemd-resolved (5353); `expected-lima.tsv` records it. A server whose provider assigns its address by DHCP has systemd-networkd listening on 68, so the firewall role adds a rule for DHCP replies (67 to 68) when the server holds a DHCPv4 lease. ufw's own before.rules already accept those replies, so the rule opens nothing new. |
| `set_nftables_table`, `set_nftables_loopback_traffic` | excepted | They check a stand-alone nftables firewall: [The firewall is UFW](#the-firewall-is-ufw). |
| `file_permissions_unauthorized_world_writable`, `file_permissions_ungroupowned` | pass | |
| `no_files_unowned_by_user` | pass | The first evaluated scan failed on files `make cis-scan` itself had unpacked with the laptop's uid; the scan now unpacks them as root. |
| `audit_rules_privileged_commands` | pass | The first evaluated scan found two setgid binaries with no audit rule, `dotlockfile` and `utempter` (whose path differs off x86). baseline-hardening now adds a rule for every setuid and setgid binary the host has beyond `privileged.rules`. |

| Finding | Why accepted |
|---------|--------------|
| Ports 80/443 open; bound to all interfaces (UFW + KICS) | A public reverse proxy must listen publicly. (Docker Bench 5.8, KICS privileged-ports / host-interface.) |
| `net.ipv4.ip_forward=1` | Docker requires IP forwarding. |
| UFW kept instead of nftables | The scaffold uses UFW with Docker-aware `DOCKER-USER` filtering, and CIS Ubuntu 24.04 v2.0.0 keeps UFW as its only firewall path (4.1). The owner confirmed UFW on 2026-12-06. |
| `deploy` user in the `docker` group (Docker Bench 1.1.2), only under the declared `unrestricted-deploy` exception | One half of a single accepted risk: **with `unrestricted-deploy` declared, `deploy` is root-equivalent** (docker group here + passwordless sudo, see the L2 `sudo_require_authentication` row; same risk, one entry in spirit). Restricted mode is the default and removes both grants, so a server that declares nothing does not carry this risk. Compensating, where a server declares it: key-only SSH, single operator, auditd on sudo/docker paths, quarterly access review. |
| Caddy keeps `cap_add: NET_BIND_SERVICE` | Single retained capability so Caddy binds 80/443 as a non-root user. It still `cap_drop: ALL` first. |
| ufw logging off (`host_ufw_logging`) | Per-packet `[UFW BLOCK]` lines (582 in two hours on a live host, all background internet noise) were the largest single consumer of the journal budget that bounds on-box retention. The rules, their counters (`iptables -nvL`) and the evidence capture (`ufw status verbose`) are unaffected, and fail2ban logs its own bans from sshd. Blocked packets are then recorded nowhere: the auditd rule set does not cover netfilter. Set `"low"` on a host that wants them in the journal and the hourly export. |
| `log_martians` lines from Docker bridges | `net.ipv4.conf.all.log_martians=1` is kept for the benchmark. Containers' gratuitous ARP on the `172.x` bridge networks at start trips it (about 400 lines per boot on a twenty-container host); these are the stack's own interfaces, not spoofed traffic, and are accepted as noise rather than silenced, since the sysctl is per-interface and the bridges are ephemeral. |

### Declared access exceptions

A new server finishes in the secure access posture without anyone changing a
setting: restricted mode (the deploy account has wrapper-only sudo and no
docker group), the release tree, signed deploys, and an admin key that differs
from the deploy key. The playbooks and the inventory preflight
(`scripts/server/check-inventory.sh`) refuse anything weaker unless the
inventory declares a named exception with a reason:

```yaml
deploy_access_exceptions:
  - name: unsigned-deploy
    reason: "Staging box for the signing-key rotation, rebuilt by 2027-01-31."
```

An exception only permits the weaker setting. The setting itself is still
made in the inventory, so the exception and the setting are read together.

| Exception | Permits | What is accepted |
|-----------|---------|------------------|
| `unrestricted-deploy` | `deploy_restricted_mode: false` | The deploy account is root-equivalent (passwordless sudo and the docker group). One stolen deploy key is a host compromise. |
| `unsigned-deploy` | `deploy_verify_signature: false` | Root deploys whatever the deploy branch points at, so a merge that bypassed review runs as root. |
| `checkout-layout` | `deploy_release_tree: false` | Root reads and executes files that the deploy account owns, and that account can steer the checks (docs/15). |
| `shared-admin-key` | `deploy_admin_public_key` equal to `deploy_user_public_key` | One stolen key is passwordless root through the admin account. |

An empty admin key has no exception and is always refused. Each reason needs
at least a short sentence. The server records its declared exceptions in
`/etc/vps-scaffold/access-exceptions`, root-owned, one line for each, so that
the server itself says which weaker settings it was built with. A deployment
records each exception in its own inventory, next to the setting it permits;
this register lists only the names and what each accepts. A deployment that
uses one adds a row for it to its own compliance pack.

### File integrity (AIDE) — deliberate churn exceptions

| Exception | Why accepted |
|-----------|--------------|
| `/var/lib/*` churn subtrees excluded (docker, containerd, apt, aide, systemd/timers+timesync+random-seed, fail2ban, sudo, logrotate, cloud, ubuntu-advantage, update-notifier, vuln-scan, backup-drill, log-export) | Narrowed from a former blanket `/var/lib` exclusion (which blinded the tripwire to `dpkg/info` maintainer scripts). What remains excluded churns by design on its own timers. The evidence state dirs' integrity anchor is the journal + the **off-host Object-Locked copies** (log-export), not AIDE — the local `hash-chain.log` changes nightly and would be pure alert noise. `dpkg`, `polkit-1` and the rest of `/var/lib/systemd` are now monitored. |
| `~/.bash_history` excluded | Churns on every session and is trivially forgeable; auditd execve records (L2 `privileged.rules`) are the authoritative command trail. `.ssh/authorized_keys`, `.bashrc`, `.profile` stay fully monitored. |
| `/opt/deploy` uses `DeployConf` (Full minus mtime/ctime) | Deploys re-chmod the working tree, bumping ctime with no content change. Content hashes, permissions, owner and inode data — the real tripwire — are retained. |
| Auto re-baseline after apt (`baseline_aide_rebaseline_on_apt`) | apt is treated as the trusted change channel (signed packages); whitelisting `/usr/bin` instead would blind the tripwire to backdoored binaries. **Every re-baseline is preceded by a recorded `aide --check`** whose diff goes to the journal (retained ≥12 months off-host via log-export) and is announced via ntfy — a non-package change slipped in between checks leaves a recorded, alerted trace instead of being silently legitimised. Set `false` for manual-acknowledgement posture. |

### Secrets handling (design position)

On a server that has adopted SOPS ([13-secrets.md](13-secrets.md)), which
every production server has, secrets are kept in the server repo as
age-encrypted files and rendered into the `.env` files at deploy by the
root-run wrapper, root-owned under the release tree. The recovery root is the
offline recovery key together with `secrets/recovery.sops`, which holds the
inventory, and `secrets/backup/`, which holds the restic configuration. No
hosted secrets manager is used: SOPS with age gives a reviewed history of
every change, per-server keys, and a rebuild from the repo and one key, which
is what a manager would have been for at this scale. On a server that has not
adopted SOPS, the per-app `.env` files (gitignored, forced to 0600) and the
`env-files` restic backup remain the arrangement. Root-owned configuration
under `/etc/restic` and `/etc/vps-scaffold` is 0600 in both cases.

| Aspect | Treatment |
|--------|-----------|
| In git | Ciphertext only; CI (`check-secrets-encrypted.sh`, switched by `secrets_sops` in `.scaffold-server.yml`) fails on any plaintext env file or any line left unencrypted. The signed-commit gate covers the secrets as it covers every other file. |
| At rest on host | Rendered files 0600, root-owned in a release; the server's age key is root `0400`. Restricted mode confines readers to root/admin. Disk-level encryption is the open B1 register item and is the real at-rest control. Swap is zram first (compressed pages held in RAM, nothing written) with the random-key encrypted swapfile as overflow, so paged-out secrets never persist. |
| In containers | Compose `env_file:` puts values in container env, visible to `docker inspect` / `/proc/*/environ`. **Accepted**: only root/admin (and the daemon) can inspect; apps publish no ports and log via journald (no env dumps). Improvement path (docs/13 phase 2, not built): Compose file-based `secrets:` where images support `*_FILE`. |
| Change detection | A release never changes after its export; `vps-release verify` (daily timer, `OnFailure` alert) checks the live release, rendered secrets included, against the manifest written when it was prepared, and AIDE leaves `/opt/deploy-releases` alone so a deploy no longer forces a whole-host re-baseline. In the checkout layout the deploy tree including the `.env` files is AIDE-monitored with content hashing (`DeployConf`). auditd records writes in both. |
| Off-host / DR | SOPS server: the repository on GitHub plus the recovery key in the password manager rebuild the box (`restore.sh --real`, rehearsed with `restore.sh --drill`); the old server key is treated as exposed after a rebuild, because git history keeps ciphertext it can open, so every value is rotated rather than re-encrypted. Server without SOPS: the `env-files` restic service keeps client-side-encrypted copies, and its repository+passphrase pair is the recovery root in the password manager. In both cases rotated secrets persist in old snapshots until retention prunes them, so rotation must revoke the credential at its issuer, not merely replace the file. |
| Rotation | Quarterly access review (docs/05): rotate anything unexplained or older than 12 months; app-level secrets (SESSION_SECRET etc.) per their app docs. |
| In-app | The auth service envelope-encrypts reversible secrets (AES-256-GCM) rather than trusting file perms alone; AWS credentials are minted least-privilege per function (backup RW-scoped; log export write-only). |

A hosted secrets manager is re-evaluated if an app comes to need dynamic
credentials, or if per-person access to secrets is required; the estate
already has several hosts, and SOPS covers them from one owner key.

### Benchmark version lag (watch items)

| Item | Status |
|------|--------|
| CIS Ubuntu 24.04: the OpenSCAP score of record measures **v1.0.0** (ComplianceAsCode 0.1.83); CIS published **v2.0.0** in June 2026 | Since 2026-12-06 the hardening targets v2.0.0 as well. `make cis-scan` scores v2.0.0 with Ansible Lockdown's audit run by syver, on throwaway VMs and the drill box only (docs/06), and the rule map carries both numberings. Move the score of record to v2.0.0 when ComplianceAsCode ships a v2.0.0 profile for Ubuntu 24.04, and consider contributing it. |
| CIS Docker: docker-bench trails catalogue **v1.9.0** (September 2026) | Adopt when docker-bench-security updates; §5 checks are asserted independently by `audit-compose.yml`. |

### Register verification log

Claims in this register are tied to scans, not intent — record verification
events here:

- **2026-12-06** — The live-state checks now fail closed (docs/06): an outside
  review found that a missing `auditctl`, an unreadable sysctl or a failed
  Python step could count as a pass, and that audit rules were compared by
  count only. The second rebuild drill found that `DisableForwarding` was set
  only with the CIS Level 2 audit rules; every server now has it. On
  a budget provider's test server, the provider's installer had left an inert
  `sshd_config.d` drop-in allowing root and password logins; the
  hardening now removes such drop-ins and the live-state check reports one.
- **2026-12-06** — A fresh Lima build (`make cis-scan`, aarch64) showed that
  the eleven `error` results came from oscap's missing SCE helper, not from
  UFW or the sweeps; with the helper installed every rule evaluates (the
  scanner section above). The same day the summary table was corrected from
  Level 1 to Level 2, the egress section from "cannot make arbitrary outbound
  connections" to a port-only limit, and the unattended-updates section to
  include the nightly host apply.

- **2026-07-02** — full register exercised by the real-VM compliance CI run
  (branch dispatch, then main). Notable: the `/var/tmp` tmpfs "satisfied"
  claim was found to be **false** (devsec silently skips non-mountpoint
  paths) and fixed the same day — the register had overclaimed since the
  entry was written. Lesson: re-verify "satisfied" rows after any change to
  the roles that implement them.
- **2026-11-02** — Swap is zram first with the encrypted file as overflow;
  `vps.slice` caps the whole container estate and `vps-data.slice` holds the
  data tier (`memory_tier` audit control); desktop-era and Ubuntu Pro apt
  hooks masked; ufw logging off and `log_martians` bridge noise accepted
  (rows above); the weekly prune removes unused tagged images by ID.
- **2026-11-03** — Restricted mode on the release tree with the signature
  gate is in force on both production servers; on those hosts the
  docker-group and `sudo_require_authentication` exceptions no longer apply
  to the deploy account. Secrets are SOPS files rendered at deploy on both,
  and the recovery bundle is retired there (and from the scaffold on
  2026-12-06).
- **2026-07-03** — AIDE exceptions narrowed (blanket `/var/lib` removed),
  pre-re-baseline recording added, deploy root-equivalence closure
  (`deploy_restricted_mode`) implemented; restricted posture proven by
  molecule; default-mode path proven by real-VM CI.

## Container CIS Docker §5 controls

Every app container must carry the §5 block (see
[04-server-repo.md](04-server-repo.md)). `audit-compose.yml` inspects the running
stack, and a server's CI compose smoke runs the same checker over every
service in the resolved compose config before merge; either fails if a
non-excepted container is missing any of:

- `5.4` not privileged · `5.3` `cap_drop: ALL` · `5.25` `no-new-privileges`
- `5.12` read-only rootfs · `5.10` memory limit · `5.28` pids limit
- non-root `user:` · `5.26` healthcheck

The daemon also sets `no-new-privileges: true` globally as a backstop, but each
container declares it explicitly so the audit is unambiguous.

Three network assertions ride along with the §5 checks:

- **Per-app proxy isolation** — every Caddy-reachable network must contain
  exactly one app container (the renderer generates one `<app>_proxy` network
  per app; the audit fails if two apps ever share one). This is what makes the
  `Remote-*` identity headers unforgeable from a compromised neighbour app.
- **Declared links only** — two apps share a network only when the app that
  listens declares the link (`scaffold-link-from`, docs/04, "A link between
  two apps"). Each declared pair gets an internal network that holds those two
  web services alone and never Caddy. The deploy check refuses a link network
  that no marker declares, and the audit fails any other network two apps
  share.
- **Database tier separation** (ISM-1269/1270/1271) — database containers
  publish no host ports and sit off all Caddy-reachable networks.

### The stack gate refuses root-equivalent services before a deploy

CI and the audit judge the §5 block after the fact, and a private server repo
often pushes `[skip ci]`, so the box checks the controls that stand between a
compose file and root on the host before it changes anything. The stack gate
(`vps-deploy-stack-gate`, run by the shell wrapper and by `vps-deployd`) runs
`check-compose-hardening.py --only privilege` over the resolved stack and
refuses the deploy, with one alert naming the service, when a service:

- sets `privileged: true`;
- adds a capability outside `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID`,
  `SETUID` and `NET_BIND_SERVICE` (`cap_add: [SYS_ADMIN]`, `[ALL]` and the
  rest);
- maps a host device (`devices:` or `device_cgroup_rules:`);
- runs as uid 0 or `root`, or declares no `user:` while its image's `USER` is
  root or unset (the image is read after the pull);
- sets `seccomp` or `apparmor` to `unconfined`, or turns off labelling;
- lacks `cap_drop: [ALL]`.

A volume-owner init container is root by design, and is held to the
two-capability allow-list and `network_mode: none` instead. The check
recognises one by the shape the scaffold's renderers write, and not by its
label, which anyone can write: root, `cap_drop: [ALL]` with exactly `CHOWN`
and `DAC_OVERRIDE`, `network_mode: none`, a read-only root filesystem,
no-new-privileges, and named volumes only. A service that carries the
`vps-scaffold.audit: init-volume-owner` label but lacks any part of that
shape is held to every control.

The gate also refuses every Compose setting that it does not know, whatever
its mode. docs/04-server-repo.md, "The Compose settings a deploy accepts", lists
the settings and says how a path must be written. The privileges above are
refused in either mode too, apart from the root user, unless an exception below
names their control.
A container that may write to a file that the deploy reads is refused as well.

For a service that runs as root, the gate starts in warn mode
(`deploy_stack_gate: warn`, the default). In warn mode the deploy goes ahead,
and one alert names each such service and the exact `deploy_stack_exceptions` entry
that would excuse it. The alert is sent again only when the findings change.
Once a server's exceptions are committed, `deploy_stack_gate: enforce` makes
the gate refuse the deploy, as described above.

For a rollback that a person runs, a setting or a path is an alert and no
refusal, because that release has already run. Warn mode then applies to every
privilege, and enforce mode refuses them all. A check that cannot run stops a
deploy in either mode.

The check runs from root-owned files only: the script is installed at
`/usr/local/lib/vps-scaffold/check-compose-hardening.py` and the exceptions at
`/etc/vps-scaffold/stack-exceptions.json`. Neither is read from the release
being judged, because a commit that asks for a privileged container must not
be able to excuse itself. An accepted exception is therefore a host variable
in the server's inventory, with the reason beside it. A key is the container
name, then `@`, then the image's repository (no tag, no digest), so a service
that is renamed or given another image does not inherit the exception:

    # ansible/inventory.yml (host vars)
    deploy_stack_exceptions:
      "deploy-jw_redis-1@redis": [non_root]   # the official image starts as root and drops to uid 999 itself

The controls that can be excepted are `privileged`, `cap_drop_all`,
`cap_add_minimal`, `non_root`, `confined`, `no_devices` and `network_none`.
The gate's other refusals have no exception. An exception takes effect when the
host play has applied it on the server, so apply it before you push the change
that needs it.
A change to the inventory that adds an exception makes `vps-host-apply` wait
for a person, so adding an exception is always a person's act. Record the same exception in the
server's `audit_compose_exceptions`, so CI and the audit agree.

## Host firewall

UFW denies incoming, outgoing and routed traffic by default and allows SSH,
HTTP and HTTPS in, and a short list of ports out. UFW's shipped rules files
also accept some traffic ahead of those rules. Since 2026-12-06 the firewall
role comments out the parts a single-homed server does not need: mDNS and
UPnP multicast discovery, and the ICMPv6 types that only a router, a
multicast router, a mobile-IPv6 node or SEND uses
(`firewall_ufw_drop_default_lines`, each with its reason). ICMP errors, echo,
DHCP replies, neighbour discovery, router advertisements and multicast
listener queries stay, because IPv4 and IPv6 need them. The live-state checks
report a server whose loaded rules still accept the removed traffic.

Containers may not open connections to the host itself, except on the ports
the host publishes to the internet, less SSH (by default 80 and 443 over TCP,
and 443 over UDP, which Caddy publishes and an app may reach through the
host's own address). Until 2026-12-06 any container could reach the host's
sshd through its bridge gateway, because UFW's rule for port 22 accepts every
source, the Docker bridges included. The firewall role now refuses TCP and UDP
from `docker0` and `br+` to the host ahead of UFW's user rules
(`firewall_container_to_host_tcp_ports`, `_udp_ports`). Traffic a container
sends to the host never reaches `DOCKER-USER`, which filters only forwarded
traffic, so the rule lives in UFW's own INPUT chain. Containers need nothing
else from the host: Docker's embedded resolver answers DNS inside each
container, and the members networks join containers to containers. `make
cis-scan` proves it from two containers, and the live-state checks report a
server without the rule.

No container may reach a link-local address or a cloud metadata address, on
any port. Until 2026-12-07 the outbound allowlist's port 80 let any container
reach 169.254.169.254, where most cloud providers serve an instance's metadata
and often its credentials. The test provider serves nothing there, but a server moved
to a cloud host would have exposed it. The containment suite found it
(scripts/containment, finding F2). The Docker-aware chain now drops traffic
from the bridges to `169.254.0.0/16`, and over IPv6 to `fe80::/10` and AWS's
`fd00:ec2::254`, ahead of the port rules
(`docker_firewall_blocked_destinations_v4`, `_v6`). Traffic between
containers on one bridge is accepted before this rule and is not affected.
The live-state checks report a server without it.

SSH has no rate limit in UFW. fail2ban bans an address after repeated failed
sign-ins, and SSH accepts keys only. `ufw limit` would refuse an address
that opens six or more connections within 30 seconds, which a site play from
a laptop does, so it is not used.

## Weak dependencies

Since 2026-12-06 apt installs no Recommends or Suggests (CIS v2.0.0 1.2.1.2,
`/etc/apt/apt.conf.d/60-no-weak-dependencies`, written by the common role
before its first install). Every package a role needs is named in that role.
A fresh build compared with one made before the change (both on `make
cis-scan`, 2026-12-06) differs by ten packages. One was needed and is now
named: `cracklib-runtime`, the dictionary `pam_pwquality` reads, without which
every password change is refused. `aide-common` and `logrotate`, which also
arrived as Recommends, were named before the comparison, and CI's container
test showed that `openssh-client` and `ca-certificates` came only through
git's Recommends on a minimal image, so the common role names them too. The other nine are
not needed: `docker-ce-rootless-extras` (rootless Docker), `pigz` (Docker
falls back to gzip), `python3-pyinotify` and `whois` (fail2ban reads the
journal and sends no mail), and `libnsl2`, `libopendbx1-sqlite3`,
`rpm-common`, `ssl-cert` and `wamerican` (libraries and a word list nothing
here uses). An existing
server keeps the recommended packages it already has, because apt still
counts them as important when it autoremoves.

## Container egress policy

The host's outbound policy is default-deny with a port allowlist, and
containers are held to a port allowlist too. The Docker-aware `DOCKER-USER`
chain allows traffic between containers on one bridge (Caddy and its app) and
replies to connections made to them. Traffic a container starts may go only to
the allowlisted destination ports (TCP 53, 80, 443 and 587, and UDP 53 and
123, by default: `docker_firewall_allowed_outbound_*_ports`), and the rest is
dropped. Container SSH is not allowed out, although the host's is.

The allowlist limits ports, not destinations. A compromised container can
still reach any address on 443, so the rule stops odd-port tunnels and direct
SMTP to arbitrary servers, but it does not stop exfiltration or command and
control over HTTPS. Widening the list for one app is a reviewable change to
the inventory. A drill box blocks container egress altogether
(`docker_firewall_block_egress`, docs/09).

## Docker networks

Docker numbers each new network from `10.200.0.0/16`, a /24 for each
network, which holds 256 networks (`docker_default_address_pools`, docker
role). Docker's built-in pools hold about 31, and each app can need a proxy
network, a private network, an egress network and link networks, so a
server with a dozen apps could have run out. The egress networks keep their
own pool, `10.231.0.0/16` by default, and the renderer refuses an
`egress_subnet_pool` that overlaps `10.200.0.0/16`, or the pools a server
sets in its own `docker_default_address_pools` in `ansible/inventory.yml`,
which the renderer reads in place of the default.

A network keeps its subnet until it is removed. A server that was running
before 8 December 2026 keeps its networks in `172.16.0.0/12` and
`192.168.0.0/16`, and only the networks it creates afterwards come from the
new pool. The firewall rules name Docker's bridges by interface (`docker0`
and `br+`), not by address, so they cover both. The default bridge,
`docker0`, keeps `172.17.0.1/16` on a server whose Docker first started
before the pool was set, which includes every server running today. On a
server built or rebuilt with the pool already in `daemon.json`, `docker0`
takes a /24 from the new pool as well, such as `10.200.1.1/24`.

Changing the pool restarts Docker. With `live-restore` the containers keep
running, but requests to a published port can fail for a second or two
while Docker restores its rules. A drill on 8 December 2026 sent five
requests a second to a published port through the restart, and two of 113
failed. The change therefore waits for a person, as every change to the
Docker role does.

Cloud-init's hotplug hook also runs for each interface that Docker makes. It
fails where the provider's metadata does not know that interface, and systemd
then calls the server "degraded", so the host play masks
`cloud-init-hotplugd.socket` where it exists. A network card that you add at the
provider later therefore comes up only after a restart, or when you configure it
by hand.

## Disk use

Docker volumes have no quota. Every volume lives on the host's root file
system, so one app that writes without limit can fill the disk, and a full
disk stops every app, the journal, the log export and the backups. The
containment suite records this as finding F5.

`vps-disk-watch` alerts through ntfy before that happens. Every 15 minutes it
checks each real file system against 80% and 90% (`notify_disk_watch_warn_pct`,
`_crit_pct`). At most once an hour it measures each Docker volume, at the
lowest CPU and I/O priority, and alerts when one volume holds more than 25% or
40% of its file system (`notify_disk_watch_volume_warn_pct`, `_crit_pct`), or
grows by more than 1 GB between two measurements
(`notify_disk_watch_volume_growth_mb`). An app whose data is expected to be
large can be given its own ceiling in `notify_disk_watch_volume_limits_mb`
(volume name to MB), and it then alerts at 80% and 100% of that ceiling. Each
alert is sent once when its level changes, with an all-clear when the volume
shrinks again.

`vps-disk-reclaim` then acts on the part of the problem the server can fix by
itself. Every 15 minutes, in `background.slice` at `Nice` 19 and idle I/O
priority, it reads the use of the root file system and of the file system that
holds Docker's data. Below 80% it does nothing. At or above 80% it runs only
the steps that cannot lose anything, and logs what each one freed:

| Step | What it removes | Why it is safe |
|---|---|---|
| Images | Docker images that no container uses and that no release still kept refers to, then the build cache | Images are removed by ID, never by name, and without force, so Docker refuses one a container uses and the step can never untag it. If Docker cannot list or inspect the containers, the step stops and removes nothing. A reference written with `${NAME}` is resolved from the app's `.env` where it can be, and one that cannot be resolved protects nothing, so a rollback image behind such a reference may be pulled again |
| Releases | Release directories beyond the retention `vps-release prune` already defines | The live release, the previous releases and any a container mounts stay; this is the same command a deploy runs |
| Journal | The journal, vacuumed to the `SystemMaxUse` cap journald already has, and only when the cap is 16 MiB or more | It is the cap journald enforces on itself, and the vacuum waits for a log export that has run in the last three hours with nothing waiting to upload, because it deletes entries the export may not have shipped |
| apt | The apt package cache (`apt-get clean`) | The packages can be downloaded again |
| Logs | Rotated rsyslog copies (`syslog.N`, `auth.log.N` and the like) older than 14 days | Only while the log export has run in the last three hours with nothing waiting to upload, and only a file last written before that run |

The images and releases steps run under the heavy-operation lock, so they never
run beside a deploy, a site play or a backup; when the lock is busy they wait
for the next run. Every Docker call has a time limit of a minute, and the locked
part as a whole is stopped after five minutes, so a Docker that has stopped
answering cannot hold the lock past a backup's wait. The script never touches a named volume, an app's data, the
backups, the restic cache or `/opt/deploy`, and never the audit logs, `wtmp`,
`btmp` or the apt logs, which are not in the journal. Growth inside a volume is
for the app to prune.

If the use is still at or above 85% afterwards, one alert goes through ntfy.
It says what the clean-up freed and names the five largest consumers: each
Docker volume by name, and a fixed set of directories, measured with `du` at
the lowest priority and a time limit. It is repeated at most once every six
hours, and the time of the last alert is kept in `/run` as well as in
`/var/lib/vps-notify`, so a full disk that loses the second copy does not bring
the alert back every 15 minutes. The thresholds are fixed in the script, and an instance has nothing to
tune. `vps-disk-watch` still announces the 90% level on those file systems, as a
last warning, but no longer announces 80%, which the clean-up handles first.

The clean-up removes what is safe to remove; it does not stop a fill. Three
ways of stopping one remain open, for the owner to decide:

| Option | What it stops | Cost |
|---|---|---|
| Docker's data root, volumes included, on a file system of its own (a fixed-size loop file, or a separate block volume, mounted at `/var/lib/docker`) | A full disk stopping the journal, SSH, the log export and the backups; one app can still fill the space the apps share | No meaningful memory; the space is reserved, and resizing it means stopping every app |
| A fixed-size loop file for each volume, mounted through the local volume driver's `type`, `device` and `o` options | One app filling the disk for the others | No meaningful memory; every volume must be sized by hand, and a full volume stops only its app |
| XFS project quotas for the data root (`overlay2.size` and a quota on each volume's directory) | One app filling the disk for the others, with sizes changed in place | Rebuilding the server on XFS; the scaffold's servers use ext4 |

The recommendation is the separate file system at the next rebuild of each
server, and a loop file for a volume only where an app's data needs a hard
limit.

## Container logs

Each container logs to files of its own with Docker's `local` driver: at
most three files of 5 MB (`docker_log_max_file`, `docker_log_max_size`),
compressed when rotated. A container that writes too much rotates out only
its own earlier lines. Until 2026-12-07 every container logged to journald
through dockerd, which journald rate-limits as one unit, `docker.service`,
for each priority. The containment suite showed that one app's flood dropped
another app's next lines, which then never reached the journal or the log
export (scripts/containment, finding F6). Raising journald's limit would not
have helped: the journal's size cap would then let a flood rotate every app's
older lines out before the hourly export read them.

The log export ships each container's lines as files of their own, one
folder for each app (`containers/<project>_<service>/` in the archive), so
centralised logging (docker-bench 2.13, ISM-1988) still holds.
`vps-container-logs` copies each container's lines since its last save,
from `docker logs`, into the export's state directory. The export runs it on
every run, and the deploy wrapper runs it before it recreates containers,
because a container's files go when the container does. A container removed
by anything else loses at most the lines since the last export. The worst
case on disk is about 15 MB for each container before compression, so about
15 MB times the number of containers on the server, beside the journal's own
cap. `docker logs` reads the files as before; `journalctl` no longer shows
container output.

A server with the log export turned off (`log_export_enabled: false`) keeps
each container's lines only in those files: the last 15 MB or so for each
container, gone when the container is recreated, and never in the journal or
off the box. Such a server should turn the log export on, or accept that
retention and record it in its compliance pack.

## Caddy access log

Caddy writes one JSON access log for every site, `access.log` in the
`caddy_logs` volume. The renderer sets how the log rolls
(`docker/render-caddy-routes.sh`). Caddy starts a new file when the current
one reaches 50 MiB, keeps the last 20 rolled files, deletes a rolled file
after 90 days, and leaves rolled files uncompressed.

The log is incident evidence, so the settings keep every entry until the log
export has shipped it. Until 8 December 2026 the log rolled at 20 MiB and
Caddy compressed each rolled file with gzip. A load test found that the
compression ran in the request path and, at the test's rate of one roll every
30 to 40 seconds, stalled requests for up to a second. The log export
compresses what it ships, so compressing on the box saved disk only.

The change costs disk. The worst case is the current file and 20 rolled
files, 21 files of 50 MiB, about 1 GiB in the `caddy_logs` volume, where the
old settings used about 50 MiB. A quiet server reaches the worst case only
after about 1 GiB of traffic in 90 days. Disk watch measures the volume like
any other (see "Disk use" above).

The hourly log export copies every file in the volume written since its last
run, rolled files included, so it ships every entry while the log grows by
less than about 1 GiB an hour. The load test's peak, about 2 GiB an hour, would
delete the oldest rolled files before the export read them if it lasted more
than about half an hour; ordinary traffic on the scaffold's servers is far
below that. The export also copies the current file in full each hour it
changes, so the log bucket holds up to 50 MiB of it, before compression, in
each hourly archive, where it held up to 20 MiB before.

## Least functionality: the trim

The `trim` role removes the Ubuntu packages a server does not need. The
published basis is CIS Ubuntu Linux 24.04, section 2 (services and clients
that are not in use, and only approved services listening on a network
interface), and NIST SP 800-53 Rev. 5 CM-7, Least Functionality: CM-7(a) asks
that a system provide only the capabilities its mission needs, and CM-7(1)(b)
asks that unneeded functions and services be disabled or removed. Most of the
packages concerned have no individual CIS recommendation, so the list is
derived from a published source rather than chosen by hand.

**How the list is derived.** The source is Canonical's Ubuntu 24.04 minimal
cloud image manifest for the server's architecture. `scripts/trim/update-manifest.sh`
downloads it, checks the signature on Canonical's `SHA256SUMS` against the UEC
Image Automatic Signing Key (`D2EB 4462 6FDD C30B 513D 5BB7 1A5D 6C4C 7DB8 7C81`),
checks the manifest against `SHA256SUMS`, and records the manifest and its
SHA-256 in the repository; CI checks both again on every pull request. On
server, `vps-trim` lists every installed package that is absent from the
manifest, then takes off the dependency closure (Depends, Pre-Depends and
Recommends, with every installed alternative and provider) of the following:

- every package the scaffold's Ansible installs, which
  `scripts/trim/role-packages.py` reads from the apt tasks into
  `ansible/roles/trim/files/role-packages.txt`, with CI failing when the file
  is stale;
- the debugging toolbox below, `needrestart`, the Ubuntu Pro client, the
  audit tools the audit plays install, and anything in the server's
  `trim_keep`;
- storage tools that a mounted filesystem or an active device uses.

Every package in the minimal image, every package with Priority required or
important (as the archive records it, since the cloud image's own records
call sudo optional), and every package that booting needs (kernels and their
metapackages, boot loaders, initramfs, microcode and firmware) is kept with
what it depends on, but not with what it only recommends. The kernel's
recommendations alone (bpftrace, bcc, linux-tools and the compiler libraries
behind them) come to several hundred MiB that no server here uses. sudo and
openssh-server are named as keeps as well, because every person reaches the
server through them.

Device firmware (`linux-firmware` and its split packages, about 625 MiB) is a
boot package only on real hardware. When `systemd-detect-virt` names a
hypervisor, the trim does not protect it as one, because a virtual machine
loads no device firmware (`trim_vm_firmware`, on by default). On bare metal,
or when detection fails, it stays protected. Like everything else, it is
still kept whenever a protected package depends on it, and the report names
that package. On one provider's image the kernel metapackage `linux-image-generic`
depends on `linux-firmware`, so the firmware stays there; Canonical's cloud
image uses `linux-virtual`, which installs no firmware at all.

snapd, lxd-installer, lxd-agent-loader, pollinate and apport are listed as
well, although Canonical's minimal image carries them. No snap is used here,
and CIS Level 2 recommends disabling the squashfs module that snaps mount with
(1.1.1.7 in CIS Ubuntu 24.04 v1.0.0); CIS requires automatic error reporting
to be off (1.5.5); the other three serve LXD and seeding the random pool from
Canonical's server, which these servers do not use. The Ubuntu Pro client
stays, because it carries Livepatch and ESM should a server ever be attached,
and removing it also removes the `ubuntu-minimal` metapackage.

Before anything is removed, every protected package is marked as installed
by hand, so that neither the trim's autoremove nor a later one can take it,
and apt simulates the whole transaction, the purge and the autoremove after
it. `vps-trim` refuses the trim, and removes nothing,
when apt's plan would take a protected package that was not already due for
autoremove, or would install anything. The report then says which package was
at stake.

**Report first.** On a running server the role only reports. Each week
`vps-trim report` writes the list to `/var/lib/vps-notify/trim/report.txt`,
Monday's digest carries a one-line summary, and the evidence bundle carries
the full report. A server is trimmed only when its inventory sets
`trim_apply: true`, and an inventory change always waits for a person rather
than being applied overnight. A new manifest changes the list on every
trimmed server; the apply carries it unattended like any other change, and
the next weekly report shows what the new list would remove. `provision.sh` and `restore.sh`
apply the trim to a new server directly. When reading a server's first report, look for a
package that someone installed on purpose, a provider's agent you rely on,
or storage the server uses in a way the checks above did not detect. Add any
of those to `trim_keep` for that server before setting `trim_apply: true`.

**The debugging toolbox.** A small set of tools stays installed so that a
fault can be diagnosed without installing anything during an incident. Each
package was checked on a fresh Ubuntu 24.04 server for setuid or setgid files
(`dpkg -L` with `find -perm /6000`), file capabilities (`getcap`), systemd
units, cron jobs and other hooks, and listening sockets. None adds any of
them, so none was dropped.

| Package | Why it stays | setuid or setgid | Capabilities | Units, cron or hooks | Listens |
|---|---|---|---|---|---|
| curl | HTTP from the server: health checks, certificates, egress tests | none | none | none | no |
| bind9-dnsutils | `dig` and `nslookup`, for DNS faults and certificate issuance | none | none | none | no |
| lsof | Which process holds a file, a port or a deleted file | none | none | none | no |
| strace | What a stuck process is doing | none | none | none | no |
| iproute2 | `ip` and `ss`: addresses, routes and listening sockets | none | none | none (`arpd` is shipped but has no unit and never runs) | no |
| less | Paging through logs and reports | none | none | none | no |
| vim-tiny | An editor that is always present | none | none | none | no |

strace adds no privilege of its own. Ubuntu sets `kernel.yama.ptrace_scope`
to 1, which the CIS benchmark accepts, so an ordinary account can trace only
its own child processes, and attaching to any other process needs root. The
login accounts here reach root only through sudo, which the audit rules
record, so strace gives a person nothing that root does not already have.

## Image verification

A provider's image is the one part of a new server the scaffold did not
build. `ansible/image-verify.yml` checks it before bootstrap, and
`provision.sh` and `restore.sh` run it in full mode on every new server, in
the same `ansible-playbook` call as bootstrap. Full mode does the following,
in order:

1. It keeps only Ubuntu's official APT sources and keys; any other source
   file, key or proxy setting is moved to `/var/lib/vps-image-verify/disabled/`.
2. It purges each provider package that the provider list names, when the
   package is installed and no official source offers it, and records each
   removal as a NOTE line (see below).
3. It upgrades every package and reinstalls every package from the archive.
4. It checks every package file with `dpkg --verify` and `debsums -c`, and
   checks that every installed version is downloadable from an official
   source.
5. It lists the packages beyond Canonical's minimal manifest, and any unknown
   account, password, authorised key, sudoers file, enabled unit, running
   program, setuid file, scheduled job or kernel module that no package owns.
6. It gives the server new SSH host keys and a new machine-id, because every
   copy of a provider's image otherwise shares both. The new public keys
   reach the laptop over the session the old key authenticated, and the play
   pins them in `known_hosts` rather than trusting them on first use.

AIDE takes its first baseline in the site play that follows, so the baseline
records the verified state. A line in the report that starts with FLAG needs
a person; the run stops before bootstrap until `--image-findings-reviewed`.
The report stays on the server in `/var/lib/vps-image-verify/report.txt`,
the evidence bundle carries it, and a copy is written to
`reports/image-verify-<host>-<date>/` on the laptop.

Some providers add a package of their own to every image from outside
Ubuntu's archive, such as Hetzner's `hc-utils`. The provider list,
`ansible/files/image-verify/provider-packages.tsv`, names each such package
with its provider, the reason it is listed and the date of the evidence for
it. Full mode purges a listed package rather than accepting it, so the gate's
claim, that the server holds only packages from the official archive, is
unchanged. The checks in steps 4 and 5 then run in full. They find what a
purge leaves in the places they examine: a changed package file, a diversion
that no installed package holds, a diversion whose holder does not ship the
path while a file is there, an unowned enabled unit outside a drop-in, an
unowned program, setuid file, scheduled job or kernel module, a running
program or interpreter script that has been deleted and that no package owns
at that path, files under `/usr/local` or `/opt`, an account with a uid of
1000 or more, and any account with a password. The checker also records the
purged package's paths before the purge and flags any process still running
from them, whether by its program, its arguments, its working directory or an
open file. A listed
package that cannot be purged, or that another package depends on, is a
finding too, and any package from outside the archive that the list does not
name still stops the run. The checker reads the list only from the file that
`image-verify.yml` copies beside it, so no inventory setting, argument or
environment variable can add to it. Adding an entry is a reviewed change to
Machine, and its evidence is a drill server that reboots and answers after the
purge.

The checks have known blind spots, which predate the provider list and apply
equally to an image with no provider package. Image verification does not
flag a systemd drop-in on a packaged unit, a file in `/etc/ssh/sshd_config.d`,
an APT hook in `/etc/apt/apt.conf.d` other than a proxy setting, a line added
to a file in `/etc/pam.d`, a script in `/etc/profile.d`, or a changed
configuration file of another package, which it records only as a NOTE line. A
system account (uid below 1000) with a login shell and an `authorized_keys`
file is likewise recorded only as a NOTE line. Several running processes also
escape the checks:

- a process running a deleted file at a path that a package owns again, such
  as a planted program that was then replaced by the genuine one, because a
  program an upgrade replaced looks the same;
- an interpreter that reads its script from standard input or an inline
  argument, or that is not one of the interpreters the checker knows;
- an interpreter running a script that still exists outside `/usr/local` and
  `/opt` but that no package owns, for instance one started by a unit that is
  running but not enabled, or by a transient unit made with `systemd-run`,
  since the enabled-unit check does not list either kind of unit.

Checks for these places are left for a later change, because they may flag
stock provider images and need a drill to calibrate.

The scaffold never reinstalls a running server or changes its host keys. On
an existing server, `image-verify.yml` without `image_verify_mode=full` runs
the same checks read-only and leaves nothing behind. On a built server the
scaffold's own units, scripts under `/usr/local` and sudoers files are
recorded as NOTE lines rather than flagged, because AIDE already watches them.
The docker role refuses a Docker apt key whose fingerprint is not Docker's
published one (`docker_apt_key_fingerprint`), and verify mode checks the same.

## Unattended updates (change-management position)

Two sanctioned unattended-change channels exist, both modelled on the
`unattended-upgrades` pattern Essential Eight mandates for OS packages:
(1) security patches via unattended-upgrades, and (2) container digest bumps
via Renovate automerge + the `auto-deploy` timer — every change is proposed
by a bot, validated by repo CI (compose smoke, image-pin enforcement,
container security scans), merged only on green, applied at a scheduled
window, announced via ntfy, and reversible via git.

The host layer (the Ansible roles) has a third channel. Since December 2026
each server applies a deployed scaffold's host changes itself, in the nightly
window, through `vps-host-apply` (docs/12). It waits for a person instead
whenever an upgrade note (`upgrading.d/`) in the range says `Auto-apply: no`.
A change that could lock everyone out of SSH or sudo (sshd, sudoers, the
accounts, the firewall's SSH rule) lands unattended under the access guard,
which restores what it needs if the box cannot prove that people can still
get in; it never restores authority (docs/12, "The access guard"). A change
the guard cannot see (PAM password logins, ufw's `before.rules`, the Docker
chains), and one that adds access, waits for a person.
`ansible/host-apply-needs-person.tsv` is empty.

A change to the files that enforce the deploy boundary also applies by itself,
provided the server confirms that it comes from an official Machine release
published at least 3 days earlier (docs/12, "Changes to the deploy boundary").
The owner accepted the risk on 22 December 2026: a compromised Machine release
process, or anyone else who can write to Machine, could reach every server
without a person seeing the change. The wait
and the upgrade test reduce that risk but do not remove it. A server that
should not carry it sets `host_auto_apply: false`.

## How to read a result

1. **Run the audits** (see [06-auditing.md](06-auditing.md)): `audit-openscap.yml`,
   `audit-docker.yml`, `audit-compose.yml`, `audit-lynis.yml`.
2. **OpenSCAP:** `notselected` = accepted exception (above). `fail` = a real
   residual gap — fix it in a role or the inventory, or, if it is genuinely not
   applicable, mark it `excepted` in `ansible/cis/rule-map.tsv` and regenerate.
3. **Docker §1–4 / §5:** daemon findings → scaffold roles; per-container findings →
   the app's `docker-compose.yml`.
4. **Images:** Trivy HIGH/CRITICAL → bump the digest (freshness issue / Renovate PR) or rebuild;
   report-only in CI so an unfixable upstream CVE does not block deploys.
5. **Lynis:** read qualitatively; investigate large regressions, don't chase 100.

### Regenerating the tailoring file

The tailoring file is generated from the CIS rule map
([The CIS rule map](#the-cis-rule-map)); never edit it by hand.
