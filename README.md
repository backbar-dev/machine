# Machine

> Upgrading an existing instance? Read [UPGRADING.md](UPGRADING.md). The upgrade notes in [upgrading.d/](upgrading.d/) record the operator actions required for each scaffold change.

[![CI](https://github.com/backbar-dev/machine/actions/workflows/ci.yml/badge.svg)](https://github.com/backbar-dev/machine/actions/workflows/ci.yml)

Machine is the component of Backbar that holds the host, the
deploy and the checks. Backbar is a platform that lets small organisations run small, secure and inexpensive apps built largely with AI help, and each server is a
Backbar instance that pins Machine as its `scaffold/` submodule.
[How it fits together](design-docs/how-it-fits-together.md) describes the whole
platform and where each piece belongs.

Machine is the infrastructure base for hardened VPS instances running
Dockerised apps behind Caddy, and each server repository uses it as a git
submodule.

## Two repos, one server

```
machine/               ← this repo — infrastructure, don't edit per-server
server-[name]/         ← your repo — apps, config, Caddyfile, .env
  └── scaffold/        ← submodule pointing here
```

`backbar-dev/machine` provides the Ansible roles, Caddy base compose, and
Molecule test suite. Your server repo (created from
[Theatre](https://github.com/backbar-dev/theatre))
provides everything specific to that VPS.

## What this repo provides

| Path | Purpose |
|------|---------|
| `ansible/roles/common` | Base packages, auto-updates, fail2ban, swap (zram + encrypted file), monitoring, earlyoom |
| `ansible/roles/deploy-user` | The deploy and admin accounts, sudoers, the root-owned wrappers (`vps-deploy`, `vps-release`, `vps-secrets-render`), the server's age key |
| `ansible/roles/ssh-hardening` | Hardens sshd (wraps dev-sec.io) |
| `ansible/roles/os-hardening` | Kernel-level hardening (wraps dev-sec.io) |
| `ansible/roles/baseline-hardening` | auditd and its rule sets, AIDE, AppArmor, sysctls, the CIS closures devsec leaves open |
| `ansible/roles/docker` | Docker CE + compose plugin, memory tier slices, weekly prune timer |
| `ansible/roles/firewall` | UFW + Docker-aware filtering for published ports |
| `ansible/roles/backup` | Hourly PostgreSQL → Restic backups + off-hour weekly verification + monthly restore drill |
| `ansible/roles/vuln-scan` | Daily Trivy scan of the running images, with the fixable-CRITICAL alert |
| `ansible/roles/log-export` | Hourly journal, audit and Caddy log export to an Object-Locked bucket |
| `ansible/roles/trim` | The packages a server does not need, derived from Canonical's signed minimal image manifest: a weekly report, removed where the inventory says so |
| `ansible/roles/notify` | ntfy delivery, dead-man's switch, panic guard, crash record, weekly digest |
| `ansible/image-verify.yml` | Verifies a new server's image against Ubuntu's archive before bootstrap; read-only on an existing server |
| `ansible/bootstrap.yml` | Run once as root — creates the deploy and admin users |
| `ansible/prepare-first-run.yml` | Prepares a bootstrapped server to run its own first site play |
| `ansible/site-first-run.yml` | Heavier first-run/compliance pass — includes safe upgrade + AIDE init |
| `ansible/rebuild-open.yml` | Ends what keeps a rebuilt server from serving the public, before the full site play |
| `ansible/site-quick.yml` | Explicit fast day-to-day apply path |
| `ansible/site-common.yml` | The play both of those run; run one of them, not this file |
| `ansible/audit-*.yml` | `audit-all` (the evidence bundle), OpenSCAP, Lynis, docker-bench, `audit-compose` (CIS Docker §5), `audit-vuln` (Trivy) |
| `scripts/` | Repo tooling, the compliance page renderer |
| `docker/caddy.base.yml` | Base Caddy service — included by server repos |
| `scripts/server/`, `server-files/`, `.github/workflows/server-*.yml` | The server repos' CI checks, operator scripts and reusable workflows; servers carry shims kept in step by `check-server-files.sh` (docs/14) |
| `molecule/default/` | Role deployment tests — Ubuntu 24.04 |
| `molecule/backup/` | Backup role deployment test |
| `backup/tests/integration/` | End-to-end backup + restore script tests |

## Creating a server repo

Use [Theatre](https://github.com/backbar-dev/theatre)
as the starting point for a new server repo. It has this scaffold pre-wired as
a submodule and includes the backup configuration structure.

## Documentation

| Doc | What it covers |
|-----|----------------|
| [docs/01-prerequisites.md](docs/01-prerequisites.md) | Server prerequisites, laptop tools and SSH keys |
| [docs/02-local-testing.md](docs/02-local-testing.md) | Molecule test suite + backup integration tests |
| [docs/03-provisioning-a-server.md](docs/03-provisioning-a-server.md) | Full provisioning walkthrough |
| [docs/04-server-repo.md](docs/04-server-repo.md) | Server repo structure and conventions |
| [docs/05-access-model.md](docs/05-access-model.md) | The deploy and admin access model, restricted mode, and the repo-to-root trust boundary |
| [docs/06-auditing.md](docs/06-auditing.md) | How to run each audit tool (OpenSCAP, Lynis, docker-bench, audit-compose) |
| [docs/07-auth.md](docs/07-auth.md) | Passwordless email one-time-code login for apps, guarded by app role |
| [docs/08-security-model.md](docs/08-security-model.md) | Security model: which benchmark governs each layer + the exceptions register |
| [docs/09-recovery.md](docs/09-recovery.md) | Rebuilding a lost box, the rebuild drill and RTO log, the panic guard and crash record |
| [docs/10-lts-migration.md](docs/10-lts-migration.md) | Moving instances to the next Ubuntu release |
| [docs/11-incident-response.md](docs/11-incident-response.md) | Containment, evidence, notification duties and rebuild after a suspected compromise |
| [docs/12-applying-scaffold-updates.md](docs/12-applying-scaffold-updates.md) | How scaffold changes reach an existing box (the two lanes, the site play) |
| [docs/13-secrets.md](docs/13-secrets.md) | SOPS-encrypted secrets in git, rendered at deploy |
| [docs/14-server-tooling.md](docs/14-server-tooling.md) | The shared server tooling and CI workflows, carried by the pointer |
| [docs/15-release-tree.md](docs/15-release-tree.md) | The release tree: root fetches, verifies and exports each deploy |
| [docs/16-working-on-a-server.md](docs/16-working-on-a-server.md) | Setting an app's settings, knowing a deploy has finished, and one-off commands on a server |
| [docs/17-assurance-matrix.md](docs/17-assurance-matrix.md) | Each component, the standard it is judged against, and where the evidence lives (generated) |
| [docs/20-essential-eight.md](docs/20-essential-eight.md) | How the ASD Essential Eight maps onto the platform: a mapping, not a compliance claim |
| [docs/21-asvs.md](docs/21-asvs.md) | How OWASP ASVS 5.0 applies to the gateway, the kit and the web layer, and the app author's duties (partly generated) |
| [docs/22-quarantine.md](docs/22-quarantine.md) | Quarantining one app, and routine drift against security drift |
| [docs/23-crypto-inventory.md](docs/23-crypto-inventory.md) | Every cryptographic mechanism on the platform and where it stands against a quantum computer (generated) |
| [docs/post-quantum-plan.md](docs/post-quantum-plan.md) | The next stage of the move to post-quantum cryptography: existing secrets, release signatures, restic and the gateway's notes (design only) |
| [docs/handover.md](docs/handover.md) | Handing an estate over: one shared vault, the GitHub organisation, and each app's declared accounts |

New docs are named by topic, not by the next number, and CI refuses a new
numbered doc. Maintainers of the platform will find their docs in
[docs/maintainers/](docs/maintainers/), starting with
[parallel-agents.md](docs/maintainers/parallel-agents.md), which sets out how
to run many agents at once without their changes colliding.

## CI

GitHub Actions runs the jobs that `.github/workflows/ci.yml` defines on pushes to `main` and on pull requests.

A separate `Compliance Audits` workflow runs on GitHub-hosted Ubuntu 24.04,
applies `bootstrap.yml` plus `site-first-run.yml`, then publishes OpenSCAP and
Docker audit reports as workflow artifacts. On `main`, it also publishes a
static report index to GitHub Pages.

Workflow files:
- `.github/workflows/ci.yml`
- `.github/workflows/compliance-audits.yml`

The reusable `.github/workflows/pins-resolve.yml` checks that every pinned
commit, tag, image digest and raw URL in a repository still resolves, and fails
on one that has gone. Machine runs it nightly and on pull requests that touch a
pinned file; a registry outage only raises a warning, and known exceptions go in
`.github/pins-allow.txt` with a reason.

## Repository structure

```
machine/
├── ansible/
│   ├── roles/
│   │   ├── common/          # base packages, auto-updates, fail2ban, swap (zram + encrypted file), monitoring, earlyoom
│   │   ├── deploy-user/     # deploy + admin accounts, sudoers, root-owned wrappers, server age key
│   │   ├── ssh-hardening/   # wraps dev-sec.io ssh_hardening
│   │   ├── os-hardening/    # wraps dev-sec.io os_hardening
│   │   ├── baseline-hardening/  # auditd, AIDE, AppArmor, sysctls, CIS closures
│   │   ├── docker/          # Docker CE + compose plugin, memory tier slices, weekly prune timer
│   │   ├── firewall/        # ufw + Docker-aware published-port filtering
│   │   ├── backup/          # hourly PostgreSQL → Restic backups + weekly verification + restore drill
│   │   ├── vuln-scan/       # daily Trivy scan of running images
│   │   ├── log-export/      # hourly off-host log export (Object-Locked bucket)
│   │   ├── trim/            # packages the server does not need (minimal-manifest derived)
│   │   └── notify/          # ntfy, dead-man's switch, panic guard, crash record, digest
│   ├── bootstrap.yml
│   ├── prepare-first-run.yml
│   ├── site-first-run.yml
│   ├── site-quick.yml
│   ├── rebuild-open.yml
│   ├── site-common.yml
│   ├── audit-all.yml
│   ├── audit-lynis.yml
│   ├── audit-openscap.yml
│   ├── audit-docker.yml
│   ├── audit-compose.yml
│   ├── audit-vuln.yml
│   ├── group_vars/all.yml
│   └── requirements.yml
├── backup/
│   ├── backup.sh            # wrapper → ansible/roles/backup/files/backup.sh
│   ├── restore.sh           # wrapper → ansible/roles/backup/files/restore.sh
│   └── tests/integration/   # end-to-end backup + restore tests (Docker + restic)
├── docker/
│   ├── caddy.base.yml
│   ├── Caddyfile.example
│   └── Caddyfile.local.example
├── molecule/
│   ├── default/             # Ubuntu 24.04 — all roles, restricted mode
│   └── backup/              # Ubuntu 24.04 — backup role deployment
├── scripts/                 # repo tooling; scripts/server/ is the servers' shared tooling (docs/14)
├── server-files/            # canonical copies of what every server repo carries
└── docs/
```
