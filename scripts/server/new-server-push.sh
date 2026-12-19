#!/usr/bin/env bash
# new-server-push.sh <owner/repo> <host alias> <sha> — puts new-server's
# settings commit, and any commits provision made after it, on origin/main.
#
# Internal to scripts/server/new-server. It uses provision's own guard and
# push (lib/orchestrate.sh): every commit between origin/main and HEAD must be
# one of the run's own, signed, verified against deploy_allowed_signers and
# changing only the files its kind of commit changes; a protected main goes
# through the pinned pull-request path. <sha> is the commit new-server made,
# which must be HEAD or an ancestor of it.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091  # lives beside this file in scaffold/scripts/server/lib
# shellcheck source=lib/orchestrate.sh
source "$SCRIPT_DIR/lib/orchestrate.sh"
cd "${SERVER_ROOT:-$SCRIPT_DIR/../../..}"
(($# == 3)) || die "usage: new-server-push.sh <owner/repo> <host alias> <sha>"
HOST_ALIAS="$2"
if [[ "$1" == --target ]]; then
  rekey_target "$3"
  exit
fi
DRY_RUN=0
export HOST_ALIAS DRY_RUN
[[ "$(git symbolic-ref -q --short HEAD || true)" == main ]] \
  || die "this clone is not on main, so new-server has not pushed. Check out main, then re-run the same command."
git merge-base --is-ancestor "$3" HEAD \
  || die "the commit new-server made ($3) is not on this clone's main, so new-server has not pushed. Re-run the same command; new-server makes its commit again."
push_rekey_commit "$1"
