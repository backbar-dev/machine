## 2026-12-22 — restic, SOPS, age, Caddy and nginx update by themselves

Auto-apply: yes

Minor and patch versions of these components now merge in Machine 3 days
after they are published, once CI has checked the publisher's signature and
moved real data from the earlier versions. A server takes them with a Machine
release. Major versions still wait for a person.

The versions and checksums of restic, SOPS and age moved from the roles'
defaults to `pins/host-tools.yml`. The versions are the same, so this
release installs nothing new. The new file is on the list of files that a
server applies by itself only from an official release at least 3 days old.

An inventory that sets `backup_restic_version`,
`deploy_secrets_sops_version` or `deploy_secrets_age_version` keeps its own
version and must keep setting the matching checksums as well.

The Caddy and outbound proxy services now declare that a failed update may
go back to the version before. CI tests going back to every version pinned
in the last 90 days. If a server has gone longer than that without an
update, take a fresh backup and update it by hand.

In a server repository, a minor or patch version of a Docker Hub image
pinned to a version from 1.0 now merges by itself when the app has an update
test, `apps/<app>/test-update.sh`. The Compose Smoke job runs that test when
the app changes. A new version of any other image, and every calendar
version, waits for a person. An app without a test keeps receiving new
digests of its version as before. To keep a tested image with a person as
well, add a rule after the preset in `renovate.json5` that names the image
and sets `"automerge": false`.

When Renovate changes a file under `.github/`, the pull request now merges by
itself only if it moves the pins of the same actions and images there. A
scaffold bump may also bring Machine's own copies of the workflows, from a
newer commit on Machine's `main`. A person merges any other change.
