---
title: "A second-tier change merges only on a check that the reviewer's App posts"
summary: "The decision of 9 December 2026 that the independent review of a second-tier change is enforced by a required check, posted by a separate GitHub App on the exact head commit, with each repository listing its second-tier paths in a file."
weight: 56
date: 2026-12-09
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 9 December 2026 the owner approved enforcing the independent review that the charter's second decision tier already requires. Until then the rule rested on the `reviewed` label, and no check enforced it. The enforcement has five parts.

- Each repository lists its second-tier paths in `.backbar/review-tiers`, which names the paths that carry security, sign-in, deploy authority and shared interfaces. A change that touches none of them is first tier.
- The review runs under the reviewer identity that [the identity record](continuous-review-identity.md) set up: a GitHub App made from a manifest, using a Claude subscription token from `claude setup-token`. The runner refuses to start when an API key is present in its environment.
- The runner posts a check called `independent-review` on the exact head commit it reviewed. A first-tier change gets a success at once, and a second-tier change gets the verdict of a fresh review that proved every finding by running it. A new push makes a new commit with no check, so a push always invalidates the earlier result.
- Each repository's ruleset requires the check and restricts its source to the App, so that nothing else can post it.
- After three fix-first rounds on one pull request, the runner stops reviewing and the pull request goes to the owner.

The runner is `review/run-review` in Machine and the procedure is `review/prompt.md`. One poll loop on a box the owner controls reviews every repository, public or private, and nothing runs in GitHub Actions. The cost of a review is capped at 40 model turns and 20 minutes, with at most 30 proofs, and the owner can change each.

The review is three parts separated by privilege. The poster holds the App key and posts the check, and it never runs the model or any pull request code. The reviewer is `claude -p` in a container that holds only the OAuth token, with read-only tools and one tool, `run_proof`. The proof tool runs the reviewer's command in a separate throwaway container with no network, no credential, a fresh copy of the head commit, and time and memory limits. The reviewer holds the token on a file descriptor and not in its environment, its reads are denied the paths that lead into `/proc`, each proof runs in a size-capped memory-backed folder, and the reviewer's only way out is an egress proxy that allows the Anthropic API alone. A commit that already has a completed check is never reviewed again, and the poster counts rounds from the App's own record of the pull request, so a force-push or a reopen does not reset the count.

## Alternatives considered

The `reviewed` label alone was the existing rule, and it depends on an agent behaving, which is the weakest rung of the charter's preference order. A required check from a source that only the App can use makes a missing review impossible to merge past, which is the third rung. A review under the author's own identity would not be independent, as the identity record found, and an API key was rejected there because it bills by use.

Reading the tier file from the pull request's own head was also considered and refused. An author could then remove a path from the list in the same change that touches it. The runner reads the file from the base commit, and it treats a change to the file, to the workflows and to the code owners file as second tier whatever the file says.

A reusable workflow in Actions was the first design, and it was withdrawn on review for two faults. A workflow that runs on `pull_request` uses the branch's own copy, so anyone who can push a branch could edit the workflow, read the App key and the token, and post a passing check, and a caller could also change which reviewer it fetched. And a reviewer that ran the change's tests as the same user could read its parent's environment, and so both credentials. The repositories' own rulesets cannot repair either fault, because the credentials were in the wrong place. The secrets now live only on the runner box, and the code under review runs only where no credential is.

A hostile author is contained by Machine and not by this review, which the procedure states plainly. The proxy's host list could not be confirmed without a real run, so the first run may fail closed and name the host to add.

## The reason

Only an independent reviewer should clear a second-tier change, and a rule that nothing enforces holds only while every agent follows it. A check tied to the commit and to the App's identity makes the rule hold without anyone watching, and it costs the owner nothing beyond one setup session. Capping each review keeps the subscription's weekly limit predictable.
