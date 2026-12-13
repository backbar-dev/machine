#!/usr/bin/env bash
# Run a Molecule scenario on a drill test box, the way CI does:
#
#   scripts/drillbox/drillbox test . -- bash scripts/drillbox/molecule-on-box.sh [SCENARIO]
#
# SCENARIO is default, backup, ssh-socket or check-fresh. The check-fresh
# scenario is CI's "first dry run": create, prepare, then converge --check.
set -euo pipefail
scenario=${1:-default}
# The versions CI installs (the ansible-core pin is in .github/workflows/ci.yml).
core=$(grep -m1 -o 'ansible-core==[0-9.]*' .github/workflows/ci.yml || echo ansible-core)
pip install -q "$core"
pip install -q -r requirements.txt
ansible-galaxy collection install -r ansible/requirements.yml >/dev/null
export ANSIBLE_HOME=/tmp/ansible XDG_CACHE_HOME=/tmp/.cache
if [[ $scenario == check-fresh ]]; then
  trap 'molecule destroy -s check-fresh' EXIT
  molecule create -s check-fresh
  molecule prepare -s check-fresh
  molecule converge -s check-fresh -- --check
else
  molecule test -s "$scenario"
fi
