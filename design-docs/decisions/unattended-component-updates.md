---
title: "Minor and patch updates of outside components merge by themselves"
summary: "The decision of 22 December 2026 that minor and patch versions of restic, SOPS, age, Caddy, nginx, ntfy and other tested Docker Hub images merge after 3 days once the tests pass, and that major versions stay with a person."
weight: 60
date: 2026-12-22
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-22
---

## The decision

On 22 December 2026 the owner approved automatic minor and patch updates for the components that Backbar takes from other publishers. Renovate proposes a version 3 days after its publication date, and the pull request merges once CI passes. A major version opens a pull request that a person merges.

| Component | What merges without a person | What CI proves first |
|---|---|---|
| restic | Minor and patch versions. restic is at 0.x, where a minor version may break, and the owner accepted minor versions on the strength of the restore test. | The publisher signed the checksum. A repository made by the version pinned before is read in full, restored, added to and pruned by the new one. |
| SOPS and age | Minor and patch versions. | The publisher signed the checksum. Files and keys made by the versions pinned before are read and changed by the new ones. |
| Caddy | Minor and patch versions. | The new version keeps the certificates of each version a server could be running, and each of those starts again on the data the new one wrote. |
| nginx, the outbound proxy | Minor and patch versions of the stable branch, whose minor number is even. | The proxy passes a granted host and refuses another at the new version and at each earlier one a server could be running, and it keeps no data. |
| ntfy, and other images on Docker Hub | Minor and patch versions of an image pinned to a version from 1.0, when the app has an update test. | The app's own `test-update.sh`, which the required Compose Smoke job runs. For ntfy it moves the message cache and accounts from each earlier version to the new one and back. |

The checksums of restic, SOPS and age are now in `pins/host-tools.yml`, which holds nothing else. `scripts/host-tools.py` replaces the two download scripts that CI had, and checks each checksum against what the publisher signed. The publishers offer different things:

- restic signs a list of checksums with an OpenPGP key. The key is in `pins/keys/restic.asc`.
- SOPS signs a list of checksums through Sigstore, with the identity of its own release workflow. There is no key to keep, so the check pins that identity.
- age publishes no list of checksums. Each file has a proof in a public Sigsum log, made with one of two keys that age publishes. The keys are in `pins/keys/age.pub`. A proof covers a file's checksum and neither its name nor its version, so the check also reads the version and the architecture that Go recorded in each program.

**What judges a pin.** The three tools run as root, so a pull request must not be able to move a pin and weaken its check. CI takes the checker and the keys from the commit that the pull request starts from. It refuses a version below the one pinned there. The merge gate runs from `main` and merges a pull request that changes the pins only if it changes nothing else but an upgrade note, because any other file could change how CI runs the check. A pull request whose base branch was changed also waits, because CI may have judged its pins against another branch. A person merges any change to the checker or the keys. A new key, a changed checker or a new form of the pins file therefore takes a pull request of its own, before the one that needs it. Going back to an older version also takes a change to the checker first. The pull request that adds the pins file has no earlier checker, so its pins must equal those in the roles' defaults at the commit it starts from.

**What Renovate may change in a workflow.** The checks run from the workflows, so a change there could switch one off before a pin moves. When Renovate changes a file under `.github/`, the merge gate accepts only a new pin for the same action (a full commit and a version) or the same image (a version and a digest). These keep their 14-day wait in Machine. A runner version such as `ubuntu-26.04` has no digest that fixes what it runs, so a person merges it.

A server's scaffold bump must still merge by itself. The gate therefore also accepts a workflow that is exactly the copy in Machine's `server-files/` at the new scaffold commit, and it reads that copy from Machine's public repository. The new commit must be on Machine's `main` and come after the old one. The gate checks this itself, because the server's CI runs the workflow of the new commit and cannot vouch for it. If the copy or the commit cannot be read, the bump waits for a person. None of this applies to pull requests that people open.

`pins/host-tools.yml` is in `TRUST_FILES`. A server therefore applies a change to it by itself only from an official Machine release that is at least 3 days old. The roles refuse a version or checksum of the wrong form before they build an address from it.

An image that has no update test waits for a person, whichever registry holds it. The merge gate looks for `test-update.sh` beside the Compose file that changes, so the rule applies to an app and not to each of its images. A pull request that changes the test as well as a version waits for a person. A calendar version such as 2026.12 or 24.10 also waits, because its minor number says nothing about risk. A first number of 20 or more is read as a year.

Four things do not change. Postgres majors are never proposed. The sign-in gateway keeps its reviewed, hand-made pin. A new release of a GitHub Action still waits 14 days and then merges. An image on a registry that gives no date for a version, such as GitHub's, waits for a person, because a 3-day wait cannot be measured there.

## How far back a server can go

A server rolls back to the version it ran before, which need not be the version pinned before, because a server can skip releases. The tests for Caddy, nginx and ntfy therefore go through every version pinned in the last 90 days and the one in force when they began. The public repositories begin on 14 December 2026. Until their history covers the 90 days, the versions that each publisher released before that date are tested too. A failure in any of them fails a required check, and the update waits for a person.

The window is 90 days for two reasons. A server that works takes a release within days, and one that cannot raises an alert after five nights, so a server 90 days behind has had an unanswered alert for most of a season. Each version also adds up to a minute to a required check.

**A server further behind than 90 days is not covered.** It still takes the update by itself. If the update then fails, the server still tries to go back, because the service declares `compatible` and the server does not compare versions. The earlier version may refuse to start on the newer data. The service then stays down, and the server reports that the rollback did not come up and needs a person. Bring such a server up to date by hand, with a fresh backup.

ntfy has one known limit inside the window. ntfy 2.31.0, which 2.31.1 replaced on 17 October 2026, and every version before it refuse the data that 2.38 writes. The public repositories have pinned nothing older than 2.38.3. A server that still runs one of those versions is in the position described above.

## Alternatives considered

- **Keep the pins in the roles' defaults.** A server applies a change under `ansible/` by itself only when an upgrade note says that it may, and Renovate writes no note. An update merged by itself would still have stopped at each server. The new file is outside `ansible/`, so its changes need no note, and the roles read only versions and checksums from it. It is on the same list, so the release conditions still apply to it.
- **Let Renovate run a command that updates the checksums.** The runner allows one command, named in another repository. Renovate can find a release file by its checksum and take the same file from the new release, so no command is needed.
- **Trust the checksum that Renovate finds.** A release replaced on GitHub would carry its own matching checksum. The signature check refuses it.
- **Teach the server which versions it may go back to.** The server could compare its running version with a tested range and refuse to go back outside it. That is a new rule in both deploy engines for a server that has already missed 90 days of alerts.
- **Declare every image's rollback as safe.** A server rolls a failed update back only when each changed service declares that the version before can read the data. A wrong declaration would start an old version on data it cannot read, so Caddy and ntfy declare it only with a test that runs on every new version.

## The reason

Security fixes in these components wait for a person today, although a person reading the pull request has little to go on. The tests check what a reader could not: that the backups still restore, the secrets still decrypt, and a failed update can go back. A major version can change what the tests assume, so a person reads it.
