---
title: "Administrator access stays as key-only SSH and passwordless sudo, as a documented exception"
summary: "The decision of 6 December 2026 to accept the current administrator access model as a documented exception with compensating controls."
weight: 25
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner accepted the current administrator access model, which is passwordless sudo for the admin account and SSH by key only, as a documented exception to the CIS benchmark, with compensating controls. The platform does not require a hardware-bound key or a sudo password for the administrator.

## Alternatives considered

A key held in a secure enclave and a sudo password were both considered, and each would have closed the exception.

## The reason

The platform has a single operator for each server, and the compensating controls are that auditd records every sudo call and every change to the sudoers files, and that log export copies the journal and the audit log to an Object-Locked bucket off the server. The exception is written into the accepted-exceptions register in `docs/08-security-model.md`.
