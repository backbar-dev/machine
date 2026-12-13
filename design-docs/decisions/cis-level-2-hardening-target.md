---
title: "Host hardening targets CIS Level 2, tailored for Docker, on Ubuntu 24.04"
summary: "The decisions of 6 December 2026 to keep CIS Level 2 as the hardening target, to keep Machine's own roles scored by maintained tooling, and to stay on Ubuntu with UFW."
weight: 29
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner made these decisions about host hardening.

- The target is CIS Level 2 Server, tailored for Docker, and the platform never lowers the level.
- Machine keeps its own hardening roles together with devsec's, and scores them with ComplianceAsCode and OpenSCAP, pinned, as the score of record. Ansible Lockdown is a reference and never a dependency.
- The platform stays on Ubuntu 24.04 and moves to 26.04 only once ComplianceAsCode ships a Level 2 profile for it.
- The current benchmark is Ubuntu 24.04 version 2.0.0. Lockdown's audit scores it, pinned by commit and with one rule switched off, and runs only on local virtual machines and the drill box, never on production. OpenSCAP stays the production and weekly scorer.
- UFW stays, because version 2.0.0 of the benchmark dropped the nftables and iptables sections.
- All 17 gaps against version 2.0.0 are implemented and tested on a local virtual machine first, and the minimum password age is set to one day.
- The weekly CIS scan is a setting that each server chooses, and journal sealing is not used, because the off-server log-chain check and the 15-minute export cover it.
- The quarterly version drill may read old backup versions.

## Alternatives considered

The coordinator proposed Level 1 plus the Docker benchmark, and the owner declined because the servers were already close to Level 2. The replacement of the bespoke baseline by Canonical's USG, by ComplianceAsCode's generated Ansible or by Lockdown was tested in a bake-off, and Machine's own roles already matched the vendor options at Level 2 (414 passes and 9 exceptions). Lockdown has effectively one maintainer and its code would run as root. ComplianceAsCode's Ansible for Ubuntu leaves about 39 rules unfixed.

AlmaLinux was declined because the port would be painful. Flatcar has no CIS benchmark, Bottlerocket is built for orchestrators and Google's container OS is tied to one cloud, so none of them offers a current and independently scored standard on a cheap VPS, and Ubuntu does. A move to nftables was started and stopped when UFW was kept.

## The reason

The owner wants an audited and maintained baseline and wants as much hardening as possible delegated to trusted vendors, while keeping memory use low and the code maintainable. The bake-off showed that Machine's own roles already match the vendors' results, so the decision keeps them and adds an independent score. The platform had first targeted version 1.0.0 of the benchmark after version 2.0.0 was published, and the owner asked for the current version, which is why version 2.0.0 is now scored.
