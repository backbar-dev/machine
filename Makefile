# make cis-scan: build a fresh Ubuntu 24.04 VM with Lima, apply this scaffold
# (the working tree, uncommitted changes included), scan it with the pinned
# CIS content, compare every rule with ansible/cis/expected-results.tsv, and
# delete the VM. Exits non-zero on any difference. docs/06, "Checking a
# hardening change".
#
# make cis-scan-update does the same and first rewrites the expected results
# for this machine's architecture from the scan.
#
# make containment: build a fresh VM the same way, deploy a deliberately
# hostile test app beside ordinary apps, and check that every probe is
# denied (scripts/containment/README.md). Exits non-zero on any finding.
#
# make drill-rebuild: make a fresh Hetzner Cloud server for this run only
# (scripts/drillbox), harden it from nothing with this scaffold, run the
# live-state checks, the smoke test and the containment suite on it, delete
# it, and write report.json and report.md (docs/maintainers/drill-boxes.md). Needs a
# Hetzner Cloud token (scripts/drillbox/drillbox store-token).
# make containment-drillbox runs the containment suite alone on such a box,
# and make drillbox ARGS="list" (or "reap --dry-run", "down --name RUN")
# runs the drill box tool itself. Maintainer tooling only: nothing that
# commissions or runs a server uses it.
#
# make security-lab: start the security lab on this computer's Docker, a
# disposable copy of the whole sign-in and access boundary for an outside
# reviewer, and print its addresses and seeded identities
# (docs/security-lab.md). make security-lab-status prints them again, and
# make security-lab-down stops the lab and deletes it.

.PHONY: cis-scan cis-scan-update containment containment-drillbox drill-rebuild drillbox security-lab security-lab-status security-lab-down

cis-scan:
	bash scripts/cis/cis-scan.sh

cis-scan-update:
	bash scripts/cis/cis-scan.sh --update-expected

containment:
	bash scripts/containment/run.sh --lima

containment-drillbox:
	bash scripts/containment/run.sh --drillbox

drill-rebuild:
	bash scripts/drillbox/drill-rebuild.sh

drillbox:
	bash scripts/drillbox/drillbox $(ARGS)

security-lab:
	bash scripts/security-lab/lab.sh up

security-lab-status:
	bash scripts/security-lab/lab.sh status

security-lab-down:
	bash scripts/security-lab/lab.sh down
