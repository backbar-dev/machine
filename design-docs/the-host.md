---
title: The host
summary: How the scaffold hardens the operating system, who can log in, how memory and processor time are shared on a small server, how the server raises the alarm, and how it is audited.
weight: 4
lastmod: 2026-12-06
---

## What the scaffold protects

Each server is a single rented virtual machine with about two gigabytes of
memory, one processor and one disk, running Ubuntu with Docker and Caddy.
The scaffold's documents rank the attack surface in this order: the web
tools that face the internet, the Docker daemon and its containers, SSH, and
the operating system. Controls that assume hardware the server does not
have, such as separate disk partitions or a console password, are recorded
as exceptions rather than pursued.

## Hardening

The scaffold's Ansible roles apply the hardening, and each layer is measured
against one published benchmark.

| Layer | Benchmark | What the scaffold applies |
|---|---|---|
| Operating system | CIS Ubuntu 24.04 Level 1 Server | The dev-sec hardening roles for the kernel and SSH, plus the scaffold's own closures: auditd with its rule sets, AIDE file-integrity checks, AppArmor, kernel settings, fail2ban and a firewall that also filters Docker's published ports. SSH accepts keys only, and root cannot log in. |
| Docker daemon | CIS Docker sections 1 to 4 | Docker's own settings, its firewall rules and the audit rules on its files. |
| Containers | CIS Docker section 5 | The block every container carries, which the server's CI and the on-server audit both check. |
| Images | Trivy's vulnerability findings | Every image is pinned by digest, Renovate proposes each new digest, and a daily scan on the server reports what the running images contain. |

A new server is trimmed to what it needs. Every installed package that is
absent from Canonical's signed minimal image and that nothing in the
scaffold depends on is removed, apart from a small debugging toolbox; on a
running server the same list is a weekly report until the owner switches
the trim on for that server (CIS Ubuntu 24.04 section 2, NIST SP 800-53
CM-7).

Security patches install themselves through unattended upgrades, and the
server reboots at a set hour when a patch needs it. After any reboot, a
check waits for the containers to come back healthy and reports the result
either way, so a patch reboot that fails is announced.

## Who can log in

Each server has two accounts. The deploy account is for routine work, and
the admin account, with its own key, is for repair and incident response.
In the restricted mode that the department servers use, the deploy account
can run only the deploy wrapper and two narrow helpers, and it is not in the
Docker group, so the account people use most often cannot act as root. The
admin account keeps full rights and runs the site plays. In the simpler
mode the deploy account can act as root. A new server starts in whichever
mode its inventory names, and every new server deploys from the release
tree.

auditd records the arguments of every command run on the server, and the
records leave the server within the hour. For that reason no password or
token is ever typed on a command line there.

## Memory and processor time

A small server must decide in advance who waits when memory runs short. The
scaffold places every container in one of three systemd slices beneath one
shared ceiling, and a container that names no slice is reported by the
audit.

| Slice | Who goes there | Swap allowed |
|---|---|---|
| The no-swap tier | Every container a visitor waits on, with Caddy and the gateway in a front slice of their own | No |
| The batch tier | Work nobody is waiting on, such as site builds | Yes |
| The data tier | Databases, caches and any app recorded as an exception | Yes |

A page that a visitor is waiting for is never swapped out, because on this
hardware swap is encrypted and slow to read back, and an idle tool would
otherwise keep its next visitor waiting for seconds. Swap itself is
compressed memory first and an encrypted file second, and the file is given
a new key at every boot. When the shared ceiling is reached, the kernel
stops a container inside the estate and compose restarts it, rather than
the whole server slowing to a halt.

The same slices set the order in which work gets the processor. Caddy and
the gateway come first, the apps next, site builds behind them, and the
host's own scheduled jobs, such as backups, file-integrity checks and log
export, last. Backups are also limited to a fixed rate of disk reading and
writing, so an hourly backup cannot hold up a page.

## Alerts

Every alert is sent through the server's ntfy service. An alert that
cannot be delivered is kept on the server and sent again later.

| What is watched | When an alert is sent |
|---|---|
| Whether the server is alive | An outside monitor alarms when the server's regular ping stops arriving. |
| Containers | A container stays unhealthy or keeps restarting after a deploy. |
| Disk space | A filesystem crosses the warning or the critical level, and again when it recovers. |
| SQLite files | A database file in any volume fails its integrity check. |
| Changes to sensitive files | auditd records a write to SSH, sudo or account files. |
| Backups | A backup fails, a service has not been backed up recently, or the restore drill fails. |
| Images | A daily scan finds a fixable critical vulnerability that has outlasted the grace period, or a newer first-party image has not reached the server. |
| Deploys | A deploy fails, rolls back or applies a change. |
| The scaffold | The host play needs a person, the server's own host apply failed, the conformance check found a gap, or the scaffold pointer is behind. |
| Crashes | The kernel crashed and the server rebooted itself. |

A weekly digest summarises SSH abuse, bans, sudo use, new listening
sockets, container and disk state, patch status and refused sign-ins. The
digest is the regular review of the logs.

## When the kernel stops

A crashed kernel would otherwise sit at the crash until someone reached the
provider's panel. The panic guard lets the server reboot itself once after a
crash, then disarms until the server has run for thirty minutes, so a server
that crashes on every boot stays down with its evidence intact. A region of
memory reserved for the purpose keeps the kernel's last messages across that
reboot, and the next boot archives them and ships them with the logs. A
power cycle or a reset from the provider's side never preserves that
memory, so such a stop still leaves no record on the server.

## Keeping the host current

The server applies the scaffold's host layer itself. Each night in a set
window it runs the site play against itself from the verified release it is
running, with a pinned copy of Ansible whose every file is checked against
a recorded checksum. The play runs in a unit with its own memory ceiling
and a low priority, so the apps keep the processor. It runs only when the
deployed scaffold is newer than the one last applied, and only when no
upgrade note between them asks a person to act first; otherwise one alert
names what is waiting. The play takes the same lock as a play started from
a laptop, so two plays never run at once. An owner who wants the host layer
left to a person can turn this off for a server, or pause it with a hold
file.

A weekly conformance check, which also runs after each apply, asks the
server whether every scheduled job the scaffold expects is installed,
enabled and has run on time: backups within two hours, the backup
verification within eight days, the restore drill within thirty-five days,
and so on. The list of expectations is one file in the scaffold, and the
scaffold's CI refuses a role that adds a scheduled job without adding it to
that list.

## Audits

The scaffold carries one playbook that gathers the whole evidence bundle:
OpenSCAP against the CIS benchmark, Lynis as a second opinion, the Docker
benchmark for the daemon, the scaffold's own audit of every running
container, and a vulnerability scan of the running images. The scaffold's
security-model document holds the register of accepted exceptions, each
with its reason, and each server records its own container exceptions in
its repository. The [server's section](../server/_index.md) holds the
results for that server.
