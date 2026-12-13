---
title: "The host is trimmed from Canonical's minimal manifest, report first"
summary: "The decisions of 6 December 2026 about slimming the host image, applying the trim, verifying the image and deferring a smaller profile."
weight: 30
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner made these decisions about the size of the host.

- The trim derives from Canonical's signed minimal manifest. It also removes snapd, lxd-installer, the agent, pollinate and apport, and it keeps the ubuntu-pro-client.
- A small toolbox stays (curl, dig, lsof, strace, iproute2, less and an editor), unless a tool unacceptably increases the attack surface. Each package is checked for setuid and setgid bits, capabilities and services.
- An existing server first reports what the trim would remove, and the owner sets `trim_apply: true` for that server. A new server applies the trim directly.
- Image verification is provisioning step 0 for new servers only, and it regenerates the machine ID and the SSH host keys. An existing server gets a read-only verify mode.
- The owner keeps the unattended-upgrades shutdown helper, atop and fail2ban on normal servers of one to two gigabytes.
- A `host_profile: small` for 512 MB servers is deferred.

## Alternatives considered

A smaller profile that drops the helper and atop, narrows AIDE to weekly and tightens the container limits was designed and deferred. A container-oriented operating system was considered and declined, as [Host hardening targets CIS Level 2](cis-level-2-hardening-target.md) records.

## The reason

A smaller host has a smaller attack surface and leaves more memory for apps, and the platform's 512 MB goal needs both. Reporting before removing lets the owner see the effect of the trim on a running server before it changes anything.
