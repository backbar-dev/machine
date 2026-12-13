# Essential Eight: a mapping

This page maps the Australian Signals Directorate's Essential Eight onto
Backbar, which is this scaffold together with the sign-in gateway and the app
kit. For each of the eight mitigation strategies it gives the requirements at
Maturity Levels One and Two that bear on a small web-hosting platform, says
what the platform does about each, and points to the evidence: a file, a test
or a timer.

**This is a mapping, not a compliance claim.** Alignment with selected
controls is not an overall maturity level. The maturity model assesses an
organisation, across all of its systems and all eight strategies, and an
organisation reaches a level only when every requirement of that level is met
across its environment. A server built from this scaffold is one system among
many in the organisation that runs it, and several strategies (Office macros
and user application hardening among them) concern the organisation's own
workstations, which the platform never touches. Nothing on this page should be
read as saying that an organisation using the platform is at any maturity
level.

## The source

The requirements come from ASD's *Essential Eight maturity model*, November
2023 edition, as published on cyber.gov.au
(<https://www.cyber.gov.au/business-government/asds-cyber-security-frameworks/essential-eight/essential-eight-maturity-model>,
which now redirects to <https://www.cyber.gov.au/publication/essential-eight-maturity-model>).
The page was fetched on 7 December 2026, when it showed "Published 30 Jun 2017"
and "Last reviewed 27 Nov 2023", and offered the November 2023 PDF as the
current model. The wording below paraphrases Appendices A and B (Maturity Levels
One and Two); read the model itself for the exact text. When ASD publishes a
new edition, this page is reviewed against it and the date above changes.

## How to read the statuses

Each strategy carries one of four statuses.

| Status | Meaning |
|---|---|
| Addressed by the platform | The platform does what the requirements relevant to a server ask, and the evidence is named. The organisation still answers for its other systems. |
| Partly | The platform does some of it. The gap is stated, with what would close it. |
| Organisation's responsibility | The requirements concern systems or processes outside the platform, such as staff accounts at other services or workstations. |
| Out of scope | The strategy concerns software the platform neither runs nor manages. |

## Summary

| Strategy | Status | The main evidence | The main gap |
|---|---|---|---|
| Patch applications | Partly | The daily scan of running images; Renovate digest updates with auto-deploy | The alert for a fixable critical finding waits eight days by default, which is longer than 48 hours |
| Patch operating systems | Addressed by the platform | Unattended upgrades every night, a reboot window, the daily patch check | Workstations and network devices are the organisation's |
| Multi-factor authentication | Partly | A second factor for every administrator; passkeys offered to everyone | Ordinary users may sign in with an emailed code alone |
| Restrict administrative privileges | Partly | Separate deploy and admin accounts, restricted mode, logs shipped to an Object-Locked bucket | No jump server; revalidation and dormancy are a quarterly manual review |
| Application control | Partly | Read-only, digest-pinned containers; image verification; AIDE | No allowlist of executables on the host |
| Restrict Microsoft Office macros | Out of scope | None | Office runs on the organisation's workstations |
| User application hardening | Out of scope | None | Browsers, Office and PDF software run on the organisation's workstations |
| Regular backups | Partly | Hourly restic backups, a weekly check, a monthly restore drill | The server's own key can delete backups; Object Lock on the backup bucket is still in review |

Several Maturity Level Two requirements recur under five of the strategies:
event logs centrally logged and protected, logs from internet-facing servers
analysed promptly, incidents reported to the CISO and to ASD, and the incident
response plan enacted. They are dealt with once, under "Logging and incident
response" at the end.

## Patch applications

**Status: Partly.**

For a web-hosting platform the "applications" are online services: Caddy, the
gateway, each app's image and the images they are built on. The relevant
requirements are these.

- An automated method of asset discovery is used at least fortnightly (ML1).
- A vulnerability scanner with a current database checks online services
  daily (ML1).
- Patches for online services are applied within 48 hours when a vulnerability
  is critical or exploited, and within two weeks otherwise (ML1).
- Online services that the vendor no longer supports are removed (ML1).
- At ML2, other applications are scanned at least fortnightly and patched
  within a month.

What the platform does:

- **The inventory.** The server repo's `docker-compose.yml` and its `apps/`
  folders list every service the server runs, and every image is pinned by
  digest (`scripts/server/check-image-pins.sh`, run in each server's CI). A
  server runs nothing the repository does not name, so the repository is the
  asset list, read at every deploy rather than discovered fortnightly.
- **The daily scan.** The `vuln-scan` role runs Trivy over every image actually
  running on the server each day at 05:41 UTC, keeps a dated report under
  `/var/lib/vuln-scan` for 400 days, and alerts by ntfy when a fixable critical
  finding remains (`ansible/roles/vuln-scan/defaults/main.yml`).
- **The patching path.** Renovate proposes each new image digest, the server
  repo's CI checks it, and a green digest update merges and deploys without a
  person (docs/08 "Unattended updates"). The on-box `vps-image-age` check
  reports an image that has fallen behind, and
  `scripts/server/check-digest-freshness.sh` compares every pin with its tag
  on request.
- **Unsupported services.** Renovate proposes version updates for third-party
  images, and Caddy and the gateway are kept current through the scaffold.

The gaps:

- The alert for a fixable critical finding waits eight days
  (`vuln_scan_alert_grace_days: 8`), because the update pipeline usually clears
  it first. For the 48-hour clock, set the grace to 0 and move the app
  repositories' image rebuilds from weekly to daily; the role's defaults say
  so. Until then the platform can show when a finding was first seen, but not
  that it was fixed within 48 hours.
- No measure yet records, for each finding, the time from its fix being
  released to that fix running on the server. The freshness chain in the work
  queue is meant to supply it.

## Patch operating systems

**Status: Addressed by the platform** for the server's operating system. The
organisation's workstations and network devices are its own.

The relevant requirements are these.

- A vulnerability scanner checks the operating systems of internet-facing
  servers daily (ML1).
- Their patches are applied within 48 hours when critical or exploited, and
  within two weeks otherwise (ML1).
- Operating systems the vendor no longer supports are replaced (ML1).

What the platform does:

- **Nightly updates.** Unattended upgrades install Ubuntu's security and
  stable-update pockets every night at 15:30 UTC, with a random delay of up to
  ten minutes (`common_apt_upgrade_schedule` in
  `ansible/roles/common/defaults/main.yml`).
- **The reboot window.** When an update needs a reboot, the server reboots at
  17:00 UTC, and the boot check reports the outcome by ntfy
  (`common_automatic_reboot_time`).
- **The daily patch check.** `pending-security-updates.service` runs at 06:15
  UTC, alerts when security updates are waiting, and writes a `PATCH-SLA` line
  to the journal either way, which the log export carries off the box. The line
  is the evidence for the 48-hour clock.
- **A supported release.** Servers run Ubuntu 24.04 LTS, and docs/10 covers the
  move to the next LTS release before support ends.

An assessor may ask whether the daily check counts as a "vulnerability
scanner". It asks APT which security updates are pending, against Ubuntu's
security archive, which is the vendor's own record of fixed vulnerabilities;
it does not scan for misconfiguration, which the weekly CIS audit does
(docs/06).

## Multi-factor authentication

**Status: Partly.**

The relevant requirements are these.

- MFA protects users of the organisation's online services that hold its
  sensitive data, and of third-party services that hold it (ML1).
- MFA is something users have plus something they know, or something they have
  that is unlocked by something they know or are (ML1).
- At ML2, MFA protects privileged and unprivileged users of systems, is
  phishing-resistant for online services, and its successes and failures are
  centrally logged.

What the platform does:

- **Administrators.** The gateway's admin pages need, within the last 12
  hours, an authenticator code or an admin passkey as well as the sign-in, and
  `TOTP_ENABLED=true` is the default (docs/07; the gateway's register, V6 and
  V8.4.2).
- **Everyone else.** People sign in with an emailed code, or with a passkey,
  which is phishing-resistant and is offered to every user. Signing in by
  emailed code alone is the owner's deliberate choice for low-risk apps, and the
  gateway's register records it as an exception (V6.3.3).
- **The server.** SSH accepts keys only, never passwords, and restricted mode
  gives the admin account its own key (docs/05). The compliance plan records
  the ISM's reading, in which MFA at the admin entry point and key-only SSH is
  the accepted pattern for servers (docs/compliance-plan-vic-health.md).
- **The log.** The gateway logs every sign-in, successful or not, to its
  journal, and the log export carries it to the Object-Locked bucket.

The gaps:

- An app that holds the organisation's sensitive data, with ordinary users
  signing in by emailed code alone, does not meet ML1. Such an app should
  require a passkey or authenticator for its users. The platform's workload
  scope keeps identifiable clinical records off it, which is why the owner
  accepts the exception for the apps it does run.
- An authenticator code is not phishing-resistant, so at ML2 an administrator
  should use an admin passkey.
- MFA at the third-party services the platform relies on (GitHub, AWS, the
  hosting provider's panel, the email provider) is the organisation's to
  enforce.

## Restrict administrative privileges

**Status: Partly.**

The relevant requirements are these.

- Privileged access is validated when first requested, and privileged users
  have dedicated privileged accounts (ML1).
- Privileged accounts are kept from the internet, email and the web, and work
  in a separate privileged operating environment (ML1).
- At ML2, privileged access lapses after 12 months unless revalidated and
  after 45 days without use; administration goes through jump servers;
  break-glass and service credentials are long, unique and managed; and
  privileged access events and account changes are centrally logged.

What the platform does:

- **Separate accounts.** The `deploy` account runs deploys and nothing else;
  in restricted mode it may run only the deploy wrapper through sudo, with no
  Docker group. The `admin` account, with its own key, is the break-glass
  operator (docs/05, `deploy_restricted_mode`).
- **No root login, no passwords.** SSH refuses root and passwords, and the
  baseline-hardening role removes any drop-in file that would allow them.
- **Central logging.** auditd records privileged commands and changes to
  accounts, sudoers and SSH configuration, alerts on the most sensitive ones in
  real time, and the hourly log export carries the records to an Object-Locked
  bucket through a key that cannot delete (`ansible/roles/log-export`).
- **Review.** docs/05 sets a quarterly access review, in which a key unused for
  45 days is removed and credentials older than 12 months are rotated.
- **The gateway's administrators** are listed in its settings, need a second
  factor, and every administrator's action is recorded in the admin audit and
  emailed to the other administrators.

The gaps:

- There is no jump server; administrators reach the server over SSH from their
  own machines. At this scale the compensating control is the dedicated admin
  key and the audit trail.
- Revalidation and dormancy are a manual review on a quarterly cadence rather
  than an automatic lapse.
- A separate privileged operating environment, and keeping privileged users
  off the web, are matters for the organisation's workstations.

## Application control

**Status: Partly.**

The relevant requirements are these.

- Application control is implemented on workstations and restricts execution
  to an organisation-approved set (ML1).
- At ML2, application control is implemented on internet-facing servers, its
  rulesets are validated annually, and its events are centrally logged.

What the platform does, which comes close without being application control in
ASD's sense:

- **Containers run only what was approved.** Every image is pinned by digest
  and reaches the server only through a signed, reviewed commit (docs/15).
  Every app container runs with a read-only root filesystem, as a non-root
  user, with every capability dropped and no privilege escalation, which 30
  checks enforce before an app merges and again on the server
  (`ansible/files/compose-audit/check-compose-hardening.py`).
- **Apps cannot run other programs.** kitlint refuses any way of running
  another program, or of loading code while the app runs, in an app built on
  the kit.
- **The host.** `/tmp`, `/dev/shm`, `/dev` and `/run` are mounted `noexec`
  (the os-hardening role), AppArmor profiles are managed, the image is verified
  against Ubuntu's archive when the server is built (docs/08 "Image
  verification"), and AIDE checks the host's files every night.

The gap:

- No allowlist restricts which executables may run on the host itself, so the
  ML2 requirement for internet-facing servers is not met. Closing it would mean
  an allowlisting tool such as fapolicyd, with its rules kept in the scaffold
  and validated in CI; that is a design decision for the owner.

## Restrict Microsoft Office macros

**Status: Out of scope.** The platform runs no Microsoft Office and opens no
Office documents. The organisation applies this strategy on its own
workstations.

## User application hardening

**Status: Out of scope.** The requirements concern web browsers, Office and
PDF software on the organisation's workstations, and logging on those
machines. The platform does help the browsers that visit its apps: every app
built on the kit sends a strict content security policy and the other security
headers, and Caddy adds HSTS and the rest to every site (docs/21). That
protects people using the apps; it does not harden their browsers.

## Regular backups

**Status: Partly.**

The relevant requirements are these.

- Backups of data, applications and settings are made and kept according to
  business needs, synchronised to a common point in time, and kept securely
  and resiliently (ML1).
- Restoration to a common point in time is tested in disaster recovery
  exercises (ML1).
- Unprivileged accounts cannot read others' backups or change or delete
  backups (ML1).
- At ML2, privileged accounts other than backup administrators cannot read,
  change or delete backups either.

What the platform does:

- **The backups.** restic backs up each app's data hourly by default
  (`backup_schedule` in `ansible/roles/backup/defaults/main.yml`), encrypted,
  to an S3 bucket with versioning on. Each app's database is dumped as the backup
  runs, so a snapshot holds one consistent copy of each, taken within minutes
  of the others.
- **Applications and settings.** The server repository holds every app's
  configuration and, encrypted with SOPS, its settings, so a server is rebuilt
  from the repository and the latest backup (docs/09).
- **The tests.** `restic check` runs every Sunday, and a restore drill runs on
  the third of each month and records the recovery point and time it achieved
  (`ansible/roles/backup/files/restore-drill.sh`). docs/09 describes the
  rebuild drill a person runs onto a fresh server.
- **Access.** The backup settings live under `/etc/restic`, readable by root
  alone, and no unprivileged account on the server can reach them.

The gaps:

- The key the server holds can delete objects in the backup bucket, because
  restic's weekly prune needs it, so root on the server, or an intruder with
  root, can damage the backups. Versioning keeps deleted objects for 90 days,
  recoverable with account-level credentials (docs/11 §3), and Object Lock on
  the backup bucket is in review (vps-base-template pull request #266). Until
  that lands, the ML2 requirement on privileged accounts is not met.

## Logging and incident response

These Maturity Level Two requirements recur under several strategies.

- **Event logs are centrally logged and protected from change and deletion.**
  The hourly log export ships the journal, the audit log and Caddy's access log
  to an Object-Locked bucket through a write-only key (`ansible/roles/log-export`),
  where the bucket's default retention holds each object for 12 months
  (`scripts/server/aws-logs-setup.py`). The laptop can check the chain of
  exports with `verify-log-chain.py` once that pull request (#268) lands.
- **Logs from internet-facing servers are analysed promptly.** Real-time
  alerts reach the operator by ntfy for the most sensitive audit events, AIDE
  findings, failed units and unhealthy containers, and a weekly digest
  summarises sign-in refusals and new listening sockets (docs/11 §0). There is
  no SIEM; the analysis is the operator's, and that is a deliberate choice at
  this scale.
- **Incidents are reported and the response plan is enacted.** docs/11 is the
  response plan, and docs/22 adds the quarantine of a single app. Reporting to
  the CISO and to ASD is the organisation's duty, and the per-server incident
  runbook (docs/templates/incident-response-runbook.md) holds its contacts.

## Keeping this page current

Review this page when ASD publishes a new edition of the maturity model, when
a strategy's status changes here, and at least once a year. Record the edition
and the date it was read in "The source" above.
