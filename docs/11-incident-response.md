# Incident Response

What to do when an alert (or a gut feeling) says the box is compromised or
data may have been exposed. The scaffold gives you detection, evidence, and a
rebuild path; this runbook sequences them and adds the notification duties
that apply to Victorian health workloads. Read it once now — during an
incident you should be following it, not discovering it.

**Companion docs:** [09-recovery.md](09-recovery.md) (rebuild),
[05-access-model.md](05-access-model.md) (break-glass access, repo-to-root
boundary), [08-security-model.md](08-security-model.md) (what's controlled),
[22-quarantine.md](22-quarantine.md) (taking one app out of service).

## 0. Detection — where incidents announce themselves

All of these arrive via ntfy; know what each means before you need to:

| Signal | Source | Typical meaning |
|---|---|---|
| AIDE integrity change / `dailyaidecheck` failure | AIDE sweep | Host file tampering (or an unrecorded legitimate change) |
| Real-time audit event | auditd → ntfy bridge | Crown-jewel config touched (sshd_config, sudoers, passwd) NOW |
| Container unhealthy / restart-looping | vps-container-watch | App compromise, resource exhaustion, or plain crash |
| SQLite database corrupt | vps-sqlite-watch (daily) | Storage fault or unclean stop; requests reading the damaged pages fail. Rebuild a cache, restore real data from restic |
| Unit failure (ssh, docker, fail2ban, backup…) | OnFailure hooks | Service-level failure — also how tampering often first surfaces |
| Auth-denial spike / new listening socket | weekly digest | Probing of the login wall; unexpected service exposure |
| Silence (external monitor alarms) | dead-man's switch | Host down — outage or takeover |

A **quiet channel plus a failed monthly self-test** is itself an incident:
your detection layer is broken.

## 1. Triage (first 15 minutes)

1. Do not touch the box yet. From your laptop, note the time (UTC) and start
   an incident log — a dated text file; every action and timestamp goes in it.
   It becomes the notification-report backbone later.
2. Corroborate: does the alert have a boring explanation (a deploy you just
   ran, a Renovate automerge, the patch-window reboot)? Check the repo's
   recent merges and the auto-deploy timer schedule first.
3. Classify. **A** operational (crash, disk, cert) → fix forward, no IR.
   **B** suspected host/app compromise → continue below.
   **C** confirmed or likely exposure of health information → continue below
   AND start the notification clock (§4) immediately, in parallel.

### When the box stopped without explaining itself

A hard wedge or kernel panic writes nothing to disk: the journal simply ends
mid-sentence. Three places hold evidence.

- **The crash record.** The notify role reserves a region of RAM for
  `ramoops`, so a panic (including the hung-task panic the panic guard raises
  on purpose) is kept across the guest's own reboot and archived to
  `/var/lib/systemd/pstore` at the next boot, from where the hourly log export
  ships it. The boot sends "Crash record captured" over ntfy when there is one.
  See docs/09 §"The crash record" for reading it and for what the record
  cannot survive (a power cycle or a provider-side reset).
- **The provider's console viewer.** The scaffold puts the kernel console on
  the serial port (`baseline_enable_serial_console`), so while the box is still
  sitting at the panic the message is on the console even when the filesystem
  is unreachable. Open it in the provider panel and screenshot whatever is on
  screen before rebooting, because the reboot clears the screen.
- **Anything that samples independently of journald** — `atop` records every
  ten minutes under `/var/log/atop/`, `sar` under `/var/log/sysstat/`, and the
  Caddy access log lives in its own volume. Comparing the last entry in each
  pins the moment the box stopped far more precisely than the journal alone,
  and distinguishes "userspace died" from "the whole machine stopped".

Remember the journal's own tail is lost up to `SyncIntervalSec` (30s by
default here), so the last logged line is a lower bound on the failure time,
not the failure time.

## 2. Contain

Order matters: preserve evidence before destroying state, cut exposure before
investigating at leisure.

If the signs point at one app alone, and nothing suggests the host, Caddy, the
gateway or the deploy path is involved, quarantine that app instead of
containing the whole server: docs/22 sets out the steps, and
`bash scaffold/scripts/server/quarantine-plan.sh <app>` prints them with every
command filled in. Its first steps are the same as below (freeze deploys,
preserve evidence before anything changes), applied to the one app. If the
picture widens at any point, return here.

1. **Snapshot first** — take a provider-console disk snapshot of the running
   box. This is your forensic image; everything after this step mutates state.
2. **Cut inbound exposure** at the provider firewall/console (all ports, or
   all but your own IP for SSH). Prefer the provider layer: it works even if
   the host firewall is attacker-controlled.
3. **Freeze the deploy chain** — the repo is a root-execution path. As
   `admin`, run `sudo systemctl stop auto-deploy.timer deploy-trigger.service`
   and `sudo systemctl mask auto-deploy.service`, so that neither the timer
   nor a push ping from the server repo's workflow can start a deploy
   (`deploy-trigger` starts `auto-deploy.service` on every ping, so stopping
   the timer alone is not a freeze). Then disable Renovate automerge, or lock
   `main`, until the incident is closed. If GitHub account compromise is
   plausible, rotate its credentials and review recent merges NOW.
4. **Break-glass access** is the `admin` account (docs/05). Assume `deploy`
   and any app-level identity are burned. If the admin key is the same as the
   deploy key (the `shared-admin-key` exception, or a server built before
   2026-12-08), treat `admin` as burned too and work from the
   provider console.
5. If health information exposure is possible, treat containment steps as
   evidence too — screenshot provider console actions into the incident log.

## 3. Investigate on the evidence, not the box

The scaffold ships evidence off-host precisely so you don't have to trust a
compromised machine's own story:

- **Object-Locked S3 log bucket** (log-export role) — journal/auth/audit logs,
  tamper-evident, up to the last export. This is your primary timeline source.
- **AIDE report** — which files changed, against the last known-good baseline.
- **The provider snapshot** from §2 — mount read-only on a clean machine if
  deeper forensics is needed.
- **Restic snapshots** — use to establish when data last looked right, and as
  the clean-restore source. Note the backup bucket is **versioned, not
  Object-Locked** (restic's weekly `forget --prune` requires delete rights, so
  the on-box IAM key can delete/overwrite objects). Treat on-box restic history
  as *potentially tampered* during a live compromise: cross-check against the
  Object-Locked **log** bucket (which the box cannot rewrite), and recover
  deleted/overwritten snapshots via the 90-day noncurrent-version window using
  **account-level** credentials, not the box's key.
- The **access log's `user` field** (injected by the route renderer) gives
  per-authenticated-user request attribution for scoping what was viewed.

Questions to answer, in order: initial access vector → time window → what ran
as root → what data was reachable in that window (per-app networks bound the
blast radius: one app's compromise reaches its own backend + whatever Caddy
exposed to that user population).

## 4. Notify — Victorian health obligations

Get legal/governance advice early; this section is a map, not advice. The
**per-instance runbook** built from
[templates/incident-response-runbook.md](templates/incident-response-runbook.md)
carries the live contact table — keep it filled in and current; during an
incident use that, not this.

- **Engaged by a health service** (the usual posture for this platform): the
  health service's own incident pathway comes first — their CISO/privacy
  officer, per your agreement — and the Department of Health expects
  significant cyber incidents reported to the **eHealth Incident Management
  Team within the hour** (1300 598 686 /
  Digital.Health.Incident.Notification@health.vic.gov.au). One hour means the
  §1 incident log and the health-service call happen in parallel, not in
  sequence. They own onward reporting (OVIC where applicable). Your
  deliverable is the incident log + timeline from §1–3, fast.
- **Health Records Act**: exposure of identifiable health information can
  ground complaints to the **Health Complaints Commissioner** — the health
  service decides notification posture; give them accurate scope (whose
  records, what fields, what window).
- **Private-practice apps** (Privacy Act entities): the Commonwealth
  **Notifiable Data Breaches** scheme applies — "eligible data breach"
  assessment within 30 days, OAIC + affected-individual notification if
  serious harm is likely. The 30-day clock starts at *awareness*, which is §1.
- **SOCI-designated assets**: mandatory ACSC reporting timelines (12/72 h)
  apply — this should already be recorded in the instance's scope
  determination (compliance plan C3).

## 5. Eradicate and recover

Do not disinfect in place — **rebuild** (docs/09): fresh VPS, provision from
the repo, restore data from a restic snapshot that predates the incident.
Before cutover:

1. Rotate **everything in the recovery set** (inventory tokens, `.env`
   secrets, backup credentials, SMTP, ntfy tokens) and the auth service's
   `SESSION_SECRET` (invalidates all sessions). On a SOPS server, change each
   value with `sops` on the laptop and commit signed; `restore.sh --real`
   puts the rebuilt box's new server key on `.sops.yaml` and re-encrypts the
   files to it, and that commit must be on `main` before the first deploy.
   Treat the old server's age key as exposed: git history still holds
   ciphertext it can open, which is why every value is rotated rather than
   re-encrypted (docs/13).
2. Rotate SSH keys and GitHub credentials if the vector is unclear.
3. Repoint the dead-man's switch and ntfy at the new box before DNS cutover.
4. Close the vector: the fix lands as a PR (scaffold or instance), with the
   incident log reference in the commit message.

## 6. Close out

- Write the post-incident note: vector, window, data scope, notifications
  made, fix. Store it with the instance's compliance evidence.
- Record the recovery time in docs/09's RTO log — real incidents are the
  drill nobody wanted.
- Re-enable the deploy chain once `main` is trusted again: as `admin`,
  `sudo systemctl unmask auto-deploy.service` and
  `sudo systemctl start auto-deploy.timer deploy-trigger.service`, then turn
  Renovate automerge back on.
- If any control failed silently (an alert that should have fired and
  didn't), that's a scaffold bug — fix it upstream so every instance gets it.
- A quarantined app returns only by the reversal in docs/22 §6, through a
  signed commit with new secrets and a fixed image.
