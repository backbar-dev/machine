# Security Auditing

> **Start with [08-security-model.md](08-security-model.md)** — it defines which
> benchmark governs each layer (host OS, Docker daemon, containers, images), the
> accepted-exceptions register, and how to interpret each tool for *this* kind of
> host. This page covers *how to run* each tool.

On a server in restricted mode the inventory must connect as `admin`
(`ansible_user=admin`), because the deploy account cannot become root; every
audit playbook below needs that, and the `ssh <host> 'sudo …'` commands are
run through the admin alias. In default mode the deploy alias serves.

Complementary tools give you confidence that the server is hardened to an
industry standard — not just "custom scripts that seem reasonable":

- **OpenSCAP** — formal CIS Ubuntu 24.04 L1 Server compliance (with a tailoring
  file for accepted cloud exceptions)
- **Lynis** — host hardening-index drift signal
- **docker-bench-security** — CIS Docker Benchmark §1–4 (daemon/host)
- **audit-compose** — CIS Docker Benchmark §5 (per-container runtime)

---

## Lynis — ongoing hardening checks

**What it is:** CISOfy's open-source security auditing tool. Runs on the server
itself, checks the live system state against CIS Benchmark and other standards,
and produces a hardening index score (0-100) with prioritised findings.

**When to run:** After first provisioning, after any significant change, and
periodically (monthly is reasonable for a production server).

```bash
# From this repo directly
ansible-playbook -i ansible/inventory/myserver ansible/audit-lynis.yml

# From a server repo that includes this as scaffold/
ansible-playbook -i ansible/hosts scaffold/ansible/audit-lynis.yml
```

Reports are saved to the repo-root `reports/lynis-<hostname>-<date>/`
directory in either layout.

### Interpreting the score

| Score | Meaning |
|-------|---------|
| < 60 | Significant gaps — review findings before going live |
| 60–75 | Reasonable baseline — work through suggestions |
| 75–85 | Good hardening — realistic target for a public web server |
| > 85 | Strong hardening — remaining findings are often intentional trade-offs |

A score of ~80 is a realistic and respectable target. Running a public web
server means ports 80 and 443 are open, which Lynis will flag — that's expected
and correct for our use case.

### Reading the report

```bash
# View all warnings (should be addressed)
grep 'warning' reports/lynis-myserver-*/report.dat

# View suggestions (lower priority improvements)
grep 'suggestion' reports/lynis-myserver-*/report.dat

# Look up a specific test ID on Lynis's control reference
# https://cisofy.com/lynis/controls/<TEST-ID>
```

---

## OpenSCAP — formal CIS Benchmark compliance

**What it is:** Implements NIST's SCAP (Security Content Automation Protocol)
standard. The `scap-security-guide` package provides official CIS Benchmark
profiles for Ubuntu and Debian. Produces XCCDF reports — the format accepted
by security auditors and compliance frameworks.

**When to run:** When you need to demonstrate formal compliance (e.g. for a
client, an internal audit, or a regulated environment). Also useful for a
detailed breakdown of exactly which CIS controls pass and fail.

```bash
# From this repo directly
ansible-playbook -i ansible/inventory/myserver ansible/audit-openscap.yml

# From a server repo that includes this as scaffold/
ansible-playbook -i ansible/hosts scaffold/ansible/audit-openscap.yml
```

Reports are saved to the repo-root `reports/openscap-<hostname>-<date>/`
directory in either layout.
Open
`report.html` in a browser for a readable pass/fail view of every CIS rule.

The playbook scans with one pinned ComplianceAsCode release, set by
`openscap_ssg_version` and `openscap_ssg_archive_sha256` in
`ansible/cis/content.yml`, which every CIS scan shares. The server downloads the release from the
project's GitHub page and refuses it unless the SHA-256 matches the pin, so
every audit of every server uses the same rules. Ubuntu's `ssg-debderived`
package carries no 24.04 datastream; `-e openscap_content_source=package`
selects it on a release that has one. Each run writes the release it used to
`reports/openscap-source.json`.

Moving the pin is a pull request of its own. Take the new version and its
SHA-256 from the release page (the `.zip` asset's digest, which also matches
the release's `.sha512` file), run the scan against a test box with both the
old and the new release, and record in the pull request which rules changed
result. A rule that changes is not always a change in the server: newer
content often fixes a check.

### Profiles

The playbook defaults to the tailored **CIS Level 2 Server** profile, the
scaffold's target, using the same tailoring as every other run.

| Profile | Use case |
|---------|----------|
| `cis_level2_server` | The scaffold's target (default) |
| `cis_level1_server` | The practical baseline, also measured in CI |
| `stig` | US government / DISA compliance |

Tailoring is on by default, and a tailored scan uses
`openscap_tailoring_profile`, so to measure Level 1 pass the tailored L1
profile:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/audit-openscap.yml \
  -e openscap_tailoring_profile=xccdf_org.ssgproject.content_profile_cis_level1_server_cloud_vps
```

`openscap_profile` takes effect only when `openscap_tailoring_file` is set to
an empty string, which scans against the untailored benchmark and reports the
accepted exceptions as failures. Overriding `openscap_profile` alone changes
nothing, and the report it produces is still the tailored Level 2 one.

### Checking a hardening change

`make cis-scan` checks the whole hardening layer from a laptop in about twenty
minutes. It builds a fresh Ubuntu 24.04 VM with Lima (one vCPU and 2 GiB,
Canonical's cloud image pinned by digest), copies in the working tree with any
uncommitted changes, and runs `bootstrap.yml` and `site-first-run.yml` inside
the VM with the same checksum-pinned Ansible and collections a server uses. It
then reboots the VM, scans it with the pinned ComplianceAsCode release and the
tailored Level 2 profile, compares every rule with
`ansible/cis/expected-results.tsv`, and deletes the VM. The command exits
non-zero when any rule differs. Nothing from a server is used: the deploy and
admin keys are generated for the run, and notify, the deadman and log export
are declared absent.

If the first run stops after the SSH socket switch and asks for a reboot (a
fresh 24.04 image can do this; the role's comments say why), the
scan reboots the VM and runs the play again, once, as an operator would.

After the scan, `scripts/cis/live-state.sh` checks what is in force rather
than what the files say. The loaded audit rules are the rules on disk,
compared rule by rule after normalising both forms, and are locked
(`enabled 2`); every sysctl in `/etc/sysctl.d` is what the running kernel
holds; `sshd -T` shows the SSH policy, both for an unnamed connection and for
deploy and admin (`sshd -T -C user=…`), so a `Match` block cannot relax it
for them; a throwaway user's correct password succeeds and four wrong ones
lock the account; a console login session opens and closes and `su` accepts
the password; cron has run a job without a credential failure; the message
of the day is static and names no OS; UFW is active with deny in, out and
routed and accepts none of the traffic the firewall role removes; and every
AppArmor profile is in enforce mode.

On the VM only, the scan also signs in over SSH as admin and as deploy with
the run's own keys and runs their sudo, checks that SSH offers no password
method, and checks that root is refused even with a key that root's own
`authorized_keys` accepts. A failed check fails the run. The post-provision
smoke test runs the same checks on a server, without the throwaway user and
the SSH sign-ins.

The checks fail closed. A check that cannot reach a result (a missing tool,
a command that fails, output that cannot be parsed, a sysctl the kernel does
not show) reports FAIL, never PASS. What the audit check expects follows the
server's own policy, which baseline-hardening writes to
`/etc/vps-scaffold/host-policy.env` from the inventory: without the CIS
Level 2 audit rules (`baseline_cis_l2_audit_rules: false`) it expects the
base set, loaded and enabled, and says so; with auditd off
(`os_auditd_enabled: false`) it expects no auditd. Without the file it
expects the full locked set. `scripts/cis/test_live_state.sh`, run in CI,
gives each check something it cannot evaluate and checks that it fails.

Lima and python3 are the only requirements (`brew install lima`). The report,
the scan results and each step's log are written to `reports/cis-scan-<time>/`.
`scripts/cis/cis-scan.sh --keep` leaves the VM running for a look inside.

A pull request that changes the hardening also updates the expected results,
in the same pull request. Run `make cis-scan-update`, which rewrites the file
for this machine's architecture from the scan, keeping the notes and the other
architecture's rows, then read the diff of `expected-results.tsv`: every line
that changed should be one the pull request meant to change.

#### Expected results

`ansible/cis/expected-results.tsv` lists the result each selected rule should
give on a server: the rule, the result, the architecture the row applies to
(`any`, `x86_64` or `aarch64`) and a note. The servers are x86_64, and a Mac
builds aarch64 VMs. Nine audit rules name syscalls (`open`, `creat`, `chmod`
and others) that exist only in the x86 tables, so the scanner judges them not
applicable on aarch64; their rows name each architecture, and the x86_64 result
comes from the servers' own scans.

`ansible/cis/expected-lima.tsv` lists the few rules where the Lima VM differs
from a server, with the reason: Lima's own login user, Lima reinstalling rsync
at every boot, and no app running on the VM. `make cis-scan` applies those rows;
a server does not.

#### The CIS v2.0.0 scorer

ComplianceAsCode implements CIS Ubuntu 24.04 v1.0.0 only, and CIS published
v2.0.0 in June 2026. Until ComplianceAsCode catches up, `make cis-scan` scores
the same VM a second time, against v2.0.0, with Ansible Lockdown's audit
(`UBUNTU24-CIS-Audit`, branch `benchmark_v2.0.0`) run by syver, a maintained
continuation of goss. It compares the result with
`ansible/cis/expected-results-v2.tsv`, keyed by recommendation number, and
fails the run on any difference, as for OpenSCAP. `--no-v2` skips it.

The audit and syver are pinned in `ansible/cis/content.yml`: the audit by
commit, syver by version and by SHA-256 for each architecture. The laptop
fetches both, checks the SHA-256, and when gpg is installed also checks the
release's signed `SHA256SUMS` against the project key's fingerprint, then
keeps them in `~/.cache/vps-cis-scan`. The VM never fetches them itself.
`ansible/cis/lockdown-v2-overrides.yml` holds the few settings that differ
from the audit's defaults. Among them, recommendation 1.1.1.11 is switched
off, because its check runs a script from `/var` as root.

The audit runs only on `make cis-scan` VMs and on the drill box, never on a
production server. syver is young, has few users and runs as root, and the
servers' score of record remains the OpenSCAP scan. To score the drill box,
run `bash scripts/cis/lockdown-v2.sh remote <drill-box-admin-alias> reports/`
from a laptop. It copies the checked files to the box, runs the audit there
through sudo, brings the report back and removes everything it put on the
box; compare the report with the command it prints.

Lockdown's checks are sometimes stricter than the benchmark's own audit: some
look for a file by a fixed name, or for a value the benchmark gives only as
an example. The benchmark's wording is the standard. Where a check fails a
setting that the benchmark accepts, its row in `expected-results-v2.tsv`
expects `fail` and the note says what the benchmark asks for and why the
setting meets it. `ansible/cis/expected-lima-v2.tsv` lists where the VM
differs from a server.

### The weekly scan on a server

A server can scan itself once a week and compare the result with the same
expected results. Set `notify_cis_scan_enabled: true` for the server in the
inventory and run the site play. The play installs the OpenSCAP scanner, the
pinned ComplianceAsCode release (refused unless its SHA-256 matches), the
tailoring, the expected results and `vps-cis-scan`, and starts
`vps-cis-scan.timer`. The scan runs on Sunday at 18:20 UTC (Monday 05:20 in
Melbourne) at idle CPU and IO priority, in the background slice, and takes
about a minute.

Monday's weekly digest carries one line from the scan: the counts, and the
rules whose result differs from the expected results. A rule that newly fails
or errors, and is not expected to, also raises one ntfy alert; a difference
that persists is not alerted again. The latest results, the differences and
the previous week's are in `/var/lib/vps-notify/cis-scan/`.

The scan is off by default because it holds between 300 and 450 MiB while it
runs (measured on a server with 1.4 GiB; the service limits it to about 450 MiB).
That suits a 2 GB server, but a 1 GB server running apps is better left to
`make cis-scan` and the occasional `audit-openscap.yml`.
The expected results assume the CIS Level 2 audit rules
(`baseline_cis_l2_audit_rules: true`), as the production servers have; on a
server without them, the audit rules show as differences every week. Two rules
are expected to fail on a server, because they ask for an owner of every file:
the files in Docker's volumes belong to the containers' own users and groups,
which have no account on the server.

### The weekly host audit on a server

A server can also run four checks of itself once a week: Lynis, Docker's own
benchmark, the container check of `audit-compose.yml`, and ssh-audit. Set
`notify_host_audit_enabled: true` for the server in the inventory and run the
site play. `vps-host-audit.timer` starts the audit on Wednesday at 18:20 UTC
(Thursday 05:20 in Melbourne), with the same low priority as the CIS scan. In
a test container Lynis and the Docker benchmark took about 40 seconds.

The results are in `/var/lib/vps-notify/host-audit/`: `lynis-report.dat`,
`docker-bench.json`, `container-policy.json` and `ssh-audit.json`. The findings raise no alert, because many of them are
suggestions or accepted choices. Monitor shows the results when its details
are on. If one of the tools gives no result, its last result stays and the job
is recorded as failed. The Docker result counts only when Docker answers before
and after the benchmark, because the benchmark passes many checks when Docker is
silent. Switching the audit off removes its
results, and leaves Lynis installed with Ubuntu's own timer masked.

### The texts beside each check

Monitor explains every check: what it asks for, why, how to correct it, and how
Machine meets it. The texts are in `ansible/cis/catalogue`, one file for each
suite, and ship with a release.

| File | Where the texts come from |
|---|---|
| `cis-host.json` | ComplianceAsCode, the content the scan uses, and the rule map. After a change of either, run `python3 scripts/cis/catalogue.py write <datastream>`. |
| `docker-host.json` | the pinned docker-bench-security, and Machine's own reasons. After a change of the pin, run `python3 scripts/cis/docker_catalogue.py write <checkout>`. |
| `container-policy.json`, `ssh.json` | written by hand |

Some rules are met only with a setting that is off by default, such as the 59
audit rules that need `baseline_cis_l2_audit_rules`. Their texts say so, and
Monitor shows what holds on its own server: set, or not set with the reason.

The container check looks at every container on the server, and takes the
accepted exceptions from `ansible/audit-exceptions.yml` in the server's
repository. A check that could not be carried out, such as one on a stopped
container's processes, is listed as not checked and never as passed.

CI fails when a file no longer matches its source, or when the container check
gains a control without a text. The CIS benchmark's own text is not used, because
its licence does not allow it to be republished.

The sign-in gateway's tests run on GitHub and never on a server. After an update
of the gateway, run `python3 scaffold/scripts/server/gateway-checks.py <commit>`
in the server's repository and commit `evidence/gateway-checks.json`. Monitor
marks the results as tested on GitHub, and shows them only while that commit runs.

Ubuntu's Lynis package comes with a daily timer that has no memory or CPU
limit. The play stops and masks it, and so does `audit-lynis.yml`.

### Interpreting failures

Not every failed rule is a problem. Some CIS controls conflict with running a
public web server. Common intentional failures to understand and document:

| CIS Control | Why we may not apply it |
|-------------|------------------------|
| Disable IPv6 | May be required by your hosting provider or future tooling |
| Restrict `su` to wheel group | Our deploy user uses sudo, not su |
| `/tmp` on separate partition | Requires partitioning at VPS creation time |

auditd is installed and enabled by the `baseline-hardening` role
(`os_auditd_enabled: true`), with the full CIS L2 rule set on hosts that set
`baseline_cis_l2_audit_rules`.

For each failure, decide: fix it, accept the risk (and document why), or note
it as a known trade-off. The HTML report includes the rationale for each rule.

### Audit Mapping For This Scaffold

The most useful way to read the OpenSCAP and Docker Bench reports is to map
each warning to one of three buckets: enforced by the scaffold, enabled via an
explicit maintenance run, or accepted as an intentional exception.

| Audit finding | What the scanner is looking for | Scaffold response |
|---------------|---------------------------------|------------------|
| `aide_build_database` | A built AIDE database present on disk | Run `site-first-run.yml` during a maintenance window |
| `file_permission_user_init_files` | User init files at mode `0740` or stricter | Enforced by `baseline-hardening` on each real-host run |
| `all_apparmor_profiles_in_enforce_complain_mode` | AppArmor profiles loaded in `enforce` or `complain` mode | Enforced by `baseline-hardening` on real hosts |
| `sysctl_net_ipv4_conf_*_log_martians` | Runtime + persistent sysctls set to `1` | Enforced via `baseline_host_sysctls` |
| `sysctl_net_ipv4_conf_*_rp_filter` | Runtime + persistent sysctls set to `1` | Enforced via `baseline_host_sysctls` |
| `set_ufw_default_rule` | Default incoming deny policy | Enforced by the firewall role |
| `set_ufw_loopback_traffic` | Explicit loopback allow + spoofed loopback deny | Enforced by the firewall role |
| `ufw_rules_for_open_ports` | Rules for every open non-loopback port | Enforced by the firewall role, plus Docker-aware `DOCKER-USER` filtering for published container ports |
| Docker Bench `1.1.3`–`1.1.18` | Audit watches on Docker/containerd files, sockets, and service units | Enforced by `baseline-hardening` using the exact host paths Docker Bench flags |
| Docker Bench `2.2` | Restricted traffic between containers on the default bridge | Enforced with Docker daemon `icc: false` |
| Docker Bench `2.16` | `userland-proxy` disabled | Enforced with Docker daemon `userland-proxy: false` |

**Intentional exceptions are tracked in the
[exceptions register in 08-security-model.md](08-security-model.md#exceptions-register)**
— the single source of truth, kept in lock-step with the OpenSCAP tailoring file
(`ansible/files/openscap/ssg-ubuntu2404-tailoring.xml`). It covers the
separate-partition mount options and GRUB passwords (deselected as cloud-N/A), plus
public-web-server and Docker exceptions (`ip_forward`, UFW-over-nftables, the
`deploy` user in the `docker` group in default mode only, ports 80/443, and
Caddy's single retained capability).

> Note: `/tmp` and `/var/tmp` are not exceptions — the `os-hardening` role now
> mounts them as size-capped tmpfs with `nodev,nosuid,noexec`, so the corresponding
> CIS rules pass.

### Full Compliance Run

Use the explicit first-run/compliance playbook for the stronger baseline before auditing:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/site-first-run.yml
```

That gives OpenSCAP the AIDE state it expects while keeping day-to-day runs
faster.

---

## Important: run against a real VPS, not Molecule

Both tools check kernel parameters, mount options, running services, and other
host-level state. Inside a Docker container these checks either fail, report
incorrect values, or are skipped entirely.

**Molecule** validates that the Ansible roles apply correctly to the OS.
**Lynis/OpenSCAP** validates that the resulting system meets security standards.
They're complementary — both are necessary, neither replaces the other.

---

## Docker CIS Benchmark — docker-bench-security

Docker's own official audit tool. Runs the CIS Docker Benchmark controls
against your live daemon and containers.

```bash
# From this repo directly
ansible-playbook -i ansible/inventory/myserver ansible/audit-docker.yml

# From a server repo that includes this as scaffold/
ansible-playbook -i ansible/hosts scaffold/ansible/audit-docker.yml
```

Each output line references a CIS Docker Benchmark section number directly.

The play clones the tool at a pinned commit (`docker_bench_commit` in
`ansible/docker-bench.yml`), because the script runs as root on the host. Renovate
opens a pull request when upstream `master` moves; read the upstream diff
before merging it. The trusted-user list for check 1.1.2 is derived from the
access model: `admin` only where `deploy_allow_direct_docker_for_admin` is
set (it is off by default, and `admin` uses `sudo docker`), and `deploy` only
in the default model.

The scaffold intentionally focuses on the host and daemon controls that can be
applied safely across many Dockerised apps:
- daemon defaults like `icc: false`, `no-new-privileges`, `live-restore`, and
  `userland-proxy: false`
- auditd watches for the host paths Docker Bench checks explicitly
- Docker-aware filtering for published ports via `DOCKER-USER`

Container-specific controls such as non-root users, CPU limits, read-only root
filesystems, and service-level health checks live in each server repo's
`docker-compose.yml` — and are verified by `audit-compose.yml` below.

---

## Container runtime — audit-compose (CIS Docker §5)

`docker-bench-security` checks the daemon (§1–4) but not the per-container runtime
controls the compose files declare. `audit-compose.yml` closes that gap: it
inspects the running stack and fails if any container is missing a required §5
control (non-root user, `cap_drop: ALL`, `no-new-privileges`, read-only rootfs,
memory/pids limits, healthcheck), or sits outside the scaffold's memory tiers
(`memory_tier`: a `cgroup_parent` of some `vps*.slice`; `web_no_swap` for the
Caddy-reachable tier).

```bash
# Run against the real VPS with the production stack up
ansible-playbook -i ansible/inventory/myserver ansible/audit-compose.yml
```

Findings map to the app's `docker-compose.yml` (see
[04-server-repo.md](04-server-repo.md) for the §5 block). Accept a control with
`audit_compose_exceptions` and record it in
[08-security-model.md](08-security-model.md). The same controls are verified
against the live caddy in the server repo's compose smoke test; the
on-box `vuln-scan` scans the running images with Trivy every day. KICS and Dockle run
only in the scaffold's own `compliance-audits.yml`, against the scaffold's
compose files.

## Compromised-app containment — make containment

The section 5 controls say how each container is configured. `make
containment` checks how the platform behaves when an app misbehaves. It
builds a fresh VM as `make cis-scan` does, deploys a deliberately hostile
test app beside ordinary apps, and runs a probe for each thing a compromised
app must not be able to do: read another app's data or secrets, reach other
apps or the host, gain privilege, forge an identity through Caddy, exhaust
the host's resources, or alter backups, the release tree or the logs. The
command fails when any probe is allowed or inconclusive. Run it after a
change to the firewall, the Docker role, the compose rules or the gateway's
snippets. [scripts/containment/README.md](../scripts/containment/README.md)
describes each probe, the results and the open findings.

```bash
make containment
```

---

## Image CVEs — audit-vuln (Trivy) and the daily vuln-scan timer

The CIS tools check *configuration*; they never look at the packages inside the
images. Two Trivy paths close that gap:

- **`ansible/audit-vuln.yml`** — ad-hoc scan of every image actually running on
  the VPS, artifacts fetched to `reports/vuln-<host>-<date>/`.
- **`vuln-scan.timer`** (installed by the `vuln-scan` role, daily) — the same
  scan on-host, with dated evidence accumulating under `/var/lib/vuln-scan/`
  and an urgent ntfy push when a CRITICAL CVE **with an available fix** is
  present. Daily scanning of internet-facing services is the Essential Eight
  ML1 / ISM cadence, and the alert starts the 48-hour patch clock.

Both are report-only — an unfixable upstream CVE must never block operations.
The `common` role's `pending-security-updates.timer` is the OS-package
counterpart: a daily `PATCH-SLA` journal line, plus an alert if security
updates sit unapplied despite unattended-upgrades.

```bash
# Ad-hoc, with artifacts fetched into reports/
ansible-playbook -i ansible/inventory/myserver ansible/audit-vuln.yml

# Evidence trail on the host (through the admin alias in restricted mode)
ssh <host> 'ls /var/lib/vuln-scan/ && cat /var/lib/vuln-scan/$(date -u +%F)/summary.txt'
journalctl -u pending-security-updates --grep PATCH-SLA
```

---

## Backups that provably restore — restore-drill.timer

By default, `backup-verify.timer` checks repository integrity weekly and
`restore-drill.timer` tests recovery monthly. The drill restores database
dumps through `restore.sh` into temporary databases. It restores files
into a scratch directory, and puts each SQLite database there in the place
where a restore would put it for the app to open. It then compares the tables
and numbers of rows with the backup's, and the report row gives their totals.
It starts no app. Each component can have a different snapshot.
Its report row gives the snapshot ID prefix, age at selection (RPO) and
restore duration (RTO) when available. The default age limit is 26 hours.

**Match the report to the run.** The start message names a dated report in
`/var/lib/backup-drill/`. Compare its UTC timestamp with the run you are
checking. Check each expected component and the final `RESULT:` line.
A missing row leaves that component unconfirmed. If the drill stops
early, `latest.txt` can still show an earlier pass. When
`restore-drill.service` fails, systemd triggers the configured
`OnFailure` notification.

```bash
# On demand (all services, or one). On a restricted-mode server run these
# through the admin alias: the deploy account cannot use sudo for them, and
# /var/lib/backup-drill is mode 0750, so it cannot read the reports either.
ssh <admin-alias> 'sudo /opt/backup/restore-drill.sh'
ssh <admin-alias> 'sudo /opt/backup/restore-drill.sh --service myapp'

# Last completed report. Check its date and the services it covers.
ssh <admin-alias> 'sudo cat /var/lib/backup-drill/latest.txt'
```

---

## Manual cross-reference sources

If you want to read the controls rather than just run them:

| Resource | What it is | URL |
|----------|-----------|-----|
| `ansible-lockdown/UBUNTU24-CIS` | 198 CIS controls as Ansible tasks — best human-readable reference for what each control does and how it's implemented | `github.com/ansible-lockdown/UBUNTU24-CIS` |
| `ComplianceAsCode/content` | Source YAML for the OpenSCAP profiles we run — look here to understand what a specific rule ID is checking | `github.com/ComplianceAsCode/content` |
| `dev-sec/cis-docker-benchmark` | CIS Docker Benchmark as InSpec tests — readable control descriptions | `github.com/dev-sec/cis-docker-benchmark` |

The `ansible-lockdown/UBUNTU24-CIS` `defaults/main.yml` is particularly useful:
every control has a variable you can toggle, each tagged with its CIS rule ID.
Compare it against our `group_vars/all.yml` to see what we cover and what we don't.

---

## One command: audit-all.yml (evidence bundle)

`audit-all.yml` produces the full dated evidence pack in one run: host
captures first (swap/crypttab, ufw, AppArmor, effective sshd config, timers,
patch-SLA trail, latest vuln-scan/restore-drill/log-export state — each tagged
with the control-matrix rows it evidences in
`reports/evidence-<host>-<date>/INDEX.md`), then OpenSCAP, Lynis,
docker-bench, the compose audit, and the Trivy scan.

```bash
ansible-playbook -i ansible/inventory/myserver ansible/audit-all.yml

# Level 1 run
ansible-playbook -i ansible/inventory/myserver ansible/audit-all.yml \
  -e openscap_tailoring_profile=xccdf_org.ssgproject.content_profile_cis_level1_server_cloud_vps
```

Run `audit-all.yml` before a review or attestation. Give the reviewer the
dated reports and the server's completed `compliance/` records.

The captures include the trim report (`trim-report.txt`, the packages the
server does not need) and the image verification record made when the server
was built (`image-verification.txt`); docs/08 explains both. To check an
existing server's image again, run the read-only verification, which changes
nothing on the server and writes its report to `reports/image-verify-<host>-<date>/`:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/image-verify.yml
```

---

## Recommended audit workflow

```bash
# 1. Provision a fresh VPS
ansible-playbook -i ansible/inventory/myserver ansible/bootstrap.yml
ansible-playbook -i ansible/inventory/myserver ansible/site-first-run.yml

# 2. Run Lynis for a quick overall score
ansible-playbook -i ansible/inventory/myserver ansible/audit-lynis.yml

# 3. Run OpenSCAP for formal CIS Benchmark compliance (OS)
ansible-playbook -i ansible/inventory/myserver ansible/audit-openscap.yml

# 4. Run docker-bench-security for Docker CIS Benchmark (daemon, §1-4)
ansible-playbook -i ansible/inventory/myserver ansible/audit-docker.yml

# 5. Run audit-compose for the container runtime controls (§5)
ansible-playbook -i ansible/inventory/myserver ansible/audit-compose.yml

# 6. Fix host-level gaps in inventory vars or Ansible roles
# 7. Fix container-level Docker findings in your app compose files
# 8. Re-apply the fast path
ansible-playbook -i ansible/inventory/myserver ansible/site-quick.yml

# 9. Re-run the audits until findings are resolved or formally accepted
```

### CIS feedback loop

Use this loop for OpenSCAP/CIS findings:

1. Run `site-first-run.yml`.
2. Run `audit-openscap.yml`.
3. Classify each failed rule as:
   expected platform exception, host-hardening gap, or app/container gap.
4. Fix host gaps in Ansible or inventory.
5. Re-run `site-quick.yml`.
6. Re-run `audit-openscap.yml`.
7. Repeat until the remaining failures are intentional and documented.

### Docker feedback loop

Use this loop for Docker CIS findings:

1. Run `audit-docker.yml` against the real VPS.
2. Separate findings into:
   daemon-level controls, host integration controls, and per-container controls.
3. Fix daemon/host controls in scaffold roles and inventory.
4. Fix per-container controls in downstream `apps/*/docker-compose.yml`.
5. Re-run `site-quick.yml` if host settings changed.
6. Redeploy the apps.
7. Re-run `audit-docker.yml`.

### GitHub Actions regression loop

This repo also supports a GitHub Actions regression workflow for the base
scaffold:

1. Start from a fresh `ubuntu-24.04` GitHub-hosted runner.
2. Run `bootstrap.yml`.
3. Run `site-first-run.yml`.
4. Run `audit-openscap.yml` and `audit-docker.yml`.
5. Upload the resulting `reports/` directory as a workflow artifact.
6. Optionally publish the generated report index to GitHub Pages from `main`.

Treat that CI workflow as a regression signal for the scaffold itself, not as a
replacement for auditing a real VPS with the actual downstream app stack.
