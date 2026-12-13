---
title: "Unattended operation is a requirement"
summary: "The decision of 7 December 2026 that maintaining an approved system is automatic, that only a change which expands authority needs a person, and that inaction must never leave a server less secure."
weight: 37
date: 2026-12-07
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 7 December 2026 the owner decided that the platform must keep working when nobody is paying attention, and set these rules.

- Maintaining an approved system is automatic. Only a change that expands authority needs a person, and the changes of that kind are new privileges, destructive operations on data, spending, and the authorising of an external account.
- Each step that was marked "do not auto-apply" becomes an executable migration or an automated safeguard. A change to SSH, the firewall or PAM is staged, checked from outside the server and given a timed rollback.
- Human interventions are counted and driven towards zero.
- Inaction is safe. An alert that nobody answers never leaves the system less secure.
- Updates to GitHub Actions become staged and automatic, pinned by commit, held in a 14-day quarantine, then checked for provenance and integration before they merge themselves. This reversed an earlier rule in part.

The first build under this rule is the host transaction, a set of safe host changes with a timed rollback, which was proved on a fresh test server on the same day. Executable migrations come next, then signed release manifests with channels.

## Alternatives considered

The alternative was the arrangement that held until then, in which a person watched alerts and acted on each one. The owner also considered, and kept, a short list of changes that stay person-gated, which are the grants of authority and the trimming of installed packages.

## The reason

The owner applies a twelve-month inaction test to every control, which asks what happens to a server if nobody touches it for a year. Human action is the least preferred control, because a person can be away, and a control that depends on one fails in the same way that the host plays failed.
