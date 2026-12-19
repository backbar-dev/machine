# The Backbar charter

The owner approved this charter on 8 December 2026, and approved its purpose, six further principles and three further rules later the same day. The charter applies to every Backbar repository, and each repository's `AGENTS.md` or `CLAUDE.md` links here.

Backbar aims to achieve sophisticated engineering outcomes with as little operational and architectural complexity as possible. Agents hold wide autonomy over implementation. The charter sets out the architectural limits on that autonomy, so that many sensible decisions made separately still add up to a simple platform.

## Purpose

Backbar exists so that a small organisation, with few people and changing volunteers, can run secure, accessible and inexpensive software built with an AI assistant, and can keep running that software after the people who set it up have gone.

## Good decisions are already made

Backbar embodies considered, tested and maintained engineering decisions so that its operators do not have to make them again.

The operator concentrates on their organisation, its people, its information and its work. Backbar handles the technical means of achieving those objectives.

Where a decision genuinely depends on the operator's circumstances, Backbar explains it in the language of their domain, recommends a sensible default and asks only what it needs to know.

Human sovereignty means retaining control, not being burdened with every decision.

### The preference order for recurring problems

When a problem recurs, Backbar prefers the earliest rung of the following order that can solve the problem. A change that uses a later rung states why the earlier rungs do not apply. The order is guidance, and the rung a fix uses is recorded in the defect record and in the prediction section of the pull request.

| Rung | Preference | What the rung means |
|---|---|---|
| 1 | Remove the decision | Backbar settles the matter once, so that no agent or operator has to decide it. |
| 2 | Make the API inherently correct | The interface offers only the correct way to do the thing. |
| 3 | Make wrong behaviour impossible | The wrong behaviour is refused by construction, whatever the caller does. |
| 4 | Detect it early | A lint, test or check reports the mistake before the change is merged or deployed. |
| 5 | A retrievable recipe | A short recipe, found when it is needed, shows the right way. |
| 6 | A mandatory instruction | An instruction every agent must carry in its context, used last of all because it costs context on every task and an instruction alone often fails to change behaviour. |

## Principles

The principles are strong presumptions, and a change that departs from a principle states the evidence that justifies the departure.

| Principle | What the principle requires |
|---|---|
| Minimal runtime infrastructure | A new persistent service needs a stated justification. |
| Monolithic by default | A cohesive application is replicated before anyone divides the application into services. |
| Embedded storage by default | An application keeps its data in embedded storage until a measured requirement justifies external storage. |
| Single authoritative security state | Security state has one authoritative copy, and Backbar recovers that copy rather than coordinating several copies. |
| Declarative security | An application declares what the application needs, and the infrastructure grants the privileges. |
| Security by construction | A shared component enforces each security control once, so that applications do not each implement the control again. |
| Bounded resource consumption | Performance and resource budgets are engineering requirements, and every change keeps within them. |
| Prefer elimination to abstraction | Agents remove unnecessary machinery before building a mechanism to manage the machinery. |
| Evidence before claims | Every claim states whether its property has been measured or inferred, or remains unknown. |
| Recoverability by design | Every persistent state has an explicit recovery pathway. |
| Human sovereignty | Operators keep control of their data, infrastructure, credentials and policy. Backbar does the work and makes the routine engineering decisions, and the operator makes the decisions that depend on their circumstances. |
| Operable by a layperson | An interested layperson can set up and sustain a working installation consistently, with minimal clicks and no specialist help. Instructions are necessary, accurate and well ordered, and simulation tests them. |
| No routine human work | Keys, host changes, rotation, deploys and recovery need no human in an installation. A person is needed only for a decision, a payment or an approval that a provider insists on, and any other human step is a fault. A risky change protects itself by reverting automatically, not by waiting for a person. |
| Few, replaceable external dependencies | Each external dependency is registered and justified, and its continuing capability is checked, not just recorded. The order of preference is no dependency, then one that never expires, then one that renews itself, and only then one that a person renews, with a warning well ahead. No commercial service is an irreplaceable prerequisite for recovering, maintaining or extending an installation. |
| Opinionated inside, replaceable outside | Backbar fixes its internal technologies (Ubuntu, Go, SQLite, Caddy, Compose, SOPS and restic) and treats outside providers as replaceable behind standard boundaries. |
| Secure by default | Every installation starts in the secure posture, and a weaker setting needs a declared exception with a reason. |
| Authenticity is not authority | A valid signature proves where a change came from, not that the change may run. Automation can deploy routine changes but never widen its own authority, and code that runs as root reaches an installation only through a hardware-signed upstream release. |

The principles govern Backbar's own components. For an application built on Gas, Backbar warns about a departure from a principle and documents the departure, but does not block the application author's choice.

## Decision tiers

Every change falls into one of three tiers. The tiers replace the earlier rule that sent every doubtful design decision to the owner. Agents decide ordinary engineering themselves, and only third-tier changes go to the owner. When an agent is unsure whether a change belongs in the third tier, the agent treats the change as third tier. When a change matches more than one tier, the higher tier applies.

**First tier: the agent decides.** An agent decides algorithms, implementation details, test coverage, indexing, bug fixes, internal refactoring, documentation, and optimisations within the existing constraints, with no human approval.

**Second tier: an independent agent reviews.** A change to authentication, a database migration, recovery logic, a shared API, deployment enforcement, the interpretation of security policy, or backwards compatibility needs a review by an agent that did not build the change. The reviewer applies the `reviewed` label, and the builder never applies the label to its own work, as the owner's rule of 7 December 2026 for the label already requires. As at 8 December 2026, the owner has not decided which identities may apply `reviewed`, and no check enforces the label.

**Third tier: the owner approves.** The owner approves a new runtime service, a new trust relationship or a changed trust boundary (including an authentication change that moves a trust boundary), a weakened security guarantee, a new external dependency, an irreversible data-format change or migration, a significant expansion of supported scope, and a substantial ongoing cost. The agent sets out the options, their trade-offs and a recommendation, labels the pull request `hold`, and waits for the owner's choice. That procedure carries forward the owner's earlier rule that an announcement of intent is not approval, and that an approval covers only the decision the owner was shown.

The owner's standing authorisations of 7 December 2026 continue to apply within the tiers:

- An agent merges a pull request in a public platform repository once every check passes and the change's tier is satisfied. A second-tier change also needs the `reviewed` label, and a third-tier change needs the owner's recorded approval.
- Production changes, anything that grants authority, spending above the agreed cap, new accounts, the deletion of real data, and wording that end users read remain the owner's decision every time, whatever the tier.
- Documentation is first tier, but the owner approves the wording that end users read, and a voice-check agent approves maintainer documentation.

## The standing instruction to agents

Agents have substantial autonomy over implementation decisions, and should exercise that autonomy rather than seek approval for routine choices. Agents follow these twelve rules:

- Agents prefer eliminating complexity to introducing mechanisms that manage complexity.
- Agents prefer extending existing components to introducing new persistent services.
- Agents prefer measured evidence to speculative requirements.
- Agents prefer established primitives to bespoke equivalents, unless a bespoke equivalent has a demonstrated architectural benefit.
- Agents prefer vertical scaling and the replication of cohesive applications to distributed decomposition.
- Agents preserve declarative security, least privilege, bounded resource consumption, recoverability and operator sovereignty.
- Agents never weaken an existing security property to satisfy a test, improve performance or enable a feature.
- Agents distinguish implementation, test evidence, operational evidence and independent verification whenever they report work.
- Agents treat deleting code, rejecting proposals and concluding that no change is necessary as valid outcomes.
- Agents make routine operations deterministic commands and on-server services, never ad hoc actions by an assistant.
- Agents classify every human step they introduce as a decision, a payment or a provider-required approval, and remove any step that is none of these.
- Agents prove changes to hosts on a disposable drill box before any production server takes them.

Agents do not optimise for commit volume, feature count, test count or apparent velocity. Agents optimise for the long-term quality, simplicity, correctness and usefulness of the whole platform.

## Before a substantial architectural change

An agent that proposes a substantial architectural change answers six questions in the proposal:

1. The proposal names the concrete problem.
2. The proposal gives the evidence that establishes the problem's significance.
3. The proposal says whether the existing architecture can address the problem.
4. The proposal describes the simplest adequate solution.
5. The proposal lists the permanent operational, security and maintenance obligations that the change would introduce.
6. The proposal says how the improvement will be verified, and how the change could be reversed.

## The complexity budget

Backbar measures complexity without arbitrary limits. The budget has ten measures: persistent runtime services, direct and transitive dependencies, security-critical lines of code, configuration options, cross-repository contracts, privileged executables, required external services, operator interventions, recovery steps, and backwards-compatibility modes. Machine's complexity ledger (`scripts/complexity-ledger.py`) counts the measures that a static read can count reliably, names the measures it leaves uncounted with the reason, and comments on each pull request that changes a count. The ledger gives the answer to the fifth question a number wherever a number exists.

## Stable releases

Agents develop continuously. An integration candidate of compatible component versions then goes through whole-platform verification of security, performance, recovery and upgrades, and becomes a stable Backbar release. Production servers follow the stable release. The releases build on the version manifest that each server writes ([`docs/12-applying-scaffold-updates.md`](12-applying-scaffold-updates.md)), and a server that should wait takes a release only once it is some days old ([release-age wait](12-applying-scaffold-updates.md#waiting-before-taking-a-release)).

## The subtractive review

A periodic subtractive review looks for components that could be eliminated, features that cost more to maintain than they return, stale abstractions, duplicated mechanisms, unnecessary configuration, upstream functionality that Backbar could use instead, external dependencies and watchdogs that no longer justify their cost, and drift from the principles. The review is never measured by how many changes the review makes.

## Valid outcomes

Deleting code, rejecting a proposal, keeping an existing implementation, showing that an anticipated problem does not matter, documenting a limitation instead of building a workaround, and concluding that no change is needed are all valid outcomes of a piece of work. Deleting code does not include deleting real data. The owner decides every deletion of real data, as the standing authorisations of 7 December 2026 already require.

## The owner's role

The owner decides which problems are worth solving, which trade-offs are acceptable, and what Backbar should deliberately never become.

In Backbar's own repositories, the owner is Backbar's owner. In a server or an app created from a Backbar template, the owner is the person who runs that server or app, and that person holds the approvals the charter gives to the owner.

Machine's [`docs/08-security-model.md`](08-security-model.md) names the benchmark that governs each layer and keeps the register of accepted exceptions, and the charter does not repeat either.
