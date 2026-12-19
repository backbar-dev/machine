---
title: "Every server follows Machine releases"
summary: "The decision of 19 December 2026 that every server takes Machine releases 3 days after GitHub publishes them, through one Renovate update to the preset tag, with no setting on the server."
weight: 70
date: 2026-12-19
status: accepted
supersedes: [2026-12-09-the-scaffold-bump-carries-its-own-pins]
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-19
---

## The decision

Every server follows Machine releases, and nothing else. The release tag on the shared preset in a server's Renovate config is the one scaffold update. The shared preset (`renovate/server.json5`) looks the tag up through GitHub releases, waits until the release is 3 days old by GitHub's publication time, the same wait as third-party images, and refuses a release without a publication time. Renovate's own submodule lookup is off. The update's post-upgrade step runs `check-server-files.sh --fix`, which moves the scaffold to exactly the tag's commit and writes the two workflow callers and the shared files from that checkout, in the same pull request. CI fails a server whose scaffold is not at the commit of its preset tag. A server sets nothing, and a person takes no step.

The Release workflow tags only the head of `main`, and the ring branches are gone.

## Alternatives considered

Following `main`, with the callers moved by a custom manager in the same pull request, was the previous decision. Renovate has no date for a commit on `main`, so a server could not wait, and the hosted app could still not write the shared files.

Ring branches that lag `main` by 3 or 7 days gave a wait, but needed a daily workflow that writes branches, a second preset, dedicated runner checks and a choice on each server.

## The reason

The owner's rule of 19 December 2026 asks for one correct path, no decisions, and unattended setup and maintenance. A release tag carries a publication date, so Renovate's own waiting period holds it. Moving the scaffold from the tag keeps the pointer, the callers and the preset at one release by construction, and the gitlink check in CI holds them there.
