#!/usr/bin/env bash
# check-card-roles.sh -- compare break-glass card roles with a base commit.
#
# A card role opens the paths it guards to every ordinary role of its app
# (docs/07). One snippet cannot show whether those paths were private a
# moment ago: "admin" guarding /admin/* looks just like "emergency" guarding
# /c/*. History can, and what matters is who decides each path, not what a
# role is called. This compares every gateway's app-roles manifest
# (.generated/caddy/app-roles.tsv and .generated/caddy/*/app-roles.tsv), all
# taken together per app so that moving an app between gateways changes
# nothing, at the base commit and in the working tree:
#
#   - a path that a card role decides now, which at the base was decided by
#     an ordinary role other than user (or lies under or over such a path),
#     is refused: those pages would open to every ordinary role. Private
#     paths are matched by app and by host, so this covers flipping a role,
#     renaming one, moving a section under an existing card role, renaming
#     the app, and another app on the same host taking the paths. A section that user decided may move to a card role, since
#     every ordinary role still reaches it;
#   - every path a card role decides now that no card role decided at the
#     base is reported, for a reviewer: a new card role, or an existing one
#     gaining a section (a user section may move to a card role, but that
#     still lets cards read it);
#   - a card role removed is fine: cards holding it then open nothing.
#
#   bash scripts/check-card-roles.sh <base-commit>
#
# Prints "::error" and "::warning" lines for GitHub Actions; exits 1 on a
# refused change. Server CI runs it on pull requests; a direct push to main
# skips it, so server repos should take changes through pull requests.
set -euo pipefail

ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$ROOT_DIR"
base="${1:?usage: check-card-roles.sh <base-commit>}"

if ! git cat-file -e "${base}^{commit}" 2>/dev/null; then
  echo "::error title=Card role check::The base commit ${base} is not in this checkout, so card roles cannot be compared with it. Check out with full history (fetch-depth: 0)."
  exit 1
fi
# A server adopting the gateway has no manifest at the base: nothing was
# private, so every card role is new and only warns.
manifests_at_base() {
  local files f
  files="$(git ls-tree -r --name-only "$base" -- .generated/caddy | grep -E '^\.generated/caddy/([^/]+/)?app-roles\.tsv$' || true)"
  while IFS= read -r f; do
    [[ -n "$f" ]] || continue
    git show "$base:$f"; echo
  done <<<"$files"
}
manifests_now() {
  shopt -s nullglob
  local f
  for f in .generated/caddy/app-roles.tsv .generated/caddy/*/app-roles.tsv; do cat "$f"; echo; done
}

base_text="$(manifests_at_base)"
head_text="$(manifests_now)"

BASE_TEXT="$base_text" HEAD_TEXT="$head_text" python3 -I - <<'PY'
import os, sys

def parse(text):
    """Per app: roles declared, card roles, (pattern, role) decisions, and hosts."""
    declared, cards, paths, hosts = {}, {}, {}, {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        f = line.split("\t")
        if f[0] == "@card-role" and len(f) == 3:
            cards.setdefault(f[1], set()).add(f[2])
        elif f[0] == "@path" and len(f) == 4:
            for p in f[2].split(" "):
                if p:
                    paths.setdefault(f[1], []).append((p, f[3]))
        elif not f[0].startswith("@") and len(f) >= 2:
            declared.setdefault(f[0], set()).add(f[1])
            if len(f) >= 4:
                hosts.setdefault(f[0], set()).update(h.strip().lower() for h in f[3].split(",") if h.strip())
    return declared, cards, paths, hosts

def overlap(a, b):
    """Whether two manifest patterns can match a common path (as the renderer
    and the gateway read them): "*" matches everything; a trailing * is a
    prefix; otherwise exact. Case is ignored, as Caddy's path matcher does."""
    if a == "*" or b == "*":
        return True
    a, b = a.lower(), b.lower()
    pa = a[:-1] if a.endswith("*") else None
    pb = b[:-1] if b.endswith("*") else None
    if pa is None and pb is None:
        return a == b
    if pa is None:
        return a.startswith(pb)
    if pb is None:
        return b.startswith(pa)
    return pa.startswith(pb) or pb.startswith(pa)

_, base_cards, base_paths, base_hosts = parse(os.environ["BASE_TEXT"])
_, head_cards, head_paths, head_hosts = parse(os.environ["HEAD_TEXT"])

# Every pattern private at the base: decided by a role other than user that
# was not a card role. Kept with its app and that app's hosts, so a renamed
# app or another app on the same host cannot take it over.
private_at_base = [
    (app, base_hosts.get(app, set()), p, r)
    for app, decided in base_paths.items()
    for (p, r) in decided
    if r != "user" and r not in base_cards.get(app, set())
]

refused = False
for app, decided in sorted(head_paths.items()):
    cards = head_cards.get(app, set())
    if not cards:
        continue
    mine = head_hosts.get(app, set())
    private = [(bapp, p, r) for (bapp, bhosts, p, r) in private_at_base
               if bapp == app or (mine & bhosts)]
    for pattern, role in decided:
        if role not in cards:
            continue
        hits = sorted({f"{p} ({r}" + ("" if bapp == app else f" of app {bapp} on the same host") + ")"
                       for (bapp, p, r) in private if overlap(pattern, p)})
        if hits:
            refused = True
            print(f"::error title=Private pages opened to every role::app {app}: path {pattern} "
                  f"is now decided by card role {role}, but at the base it was private to "
                  f"{', '.join(hits)}. A card role opens its paths to every ordinary role of the "
                  f"app. Keep those pages under their role, and give the card its own pages.")
    # Every path a card role decides now that no card role decided at the
    # base widens who can read it, to cards: shown every time, whether the
    # role is new or not, so a reviewer weighs it. (A user path moving to a
    # card role is allowed: every ordinary role still reaches it.)
    base_card_patterns = {p for (p, r) in base_paths.get(app, [])
                          if r in base_cards.get(app, set())}
    widened = {}
    for pattern, role in decided:
        if role in cards and pattern not in base_card_patterns:
            widened.setdefault(role, set()).add(pattern)
    for role in sorted(cards):
        new_role = role not in base_cards.get(app, set())
        if role in widened:
            what = "gains the card role" if new_role else "widens the card role"
            print(f"::warning title=Card role widened::app {app} {what} {role}, which now also "
                  f"decides {' '.join(sorted(widened[role]))}. Every path it guards is readable by "
                  f"everyone who holds any ordinary role in {app}, User included, and by its cards. "
                  f"Check that each is a page a break-glass card should reach.")
        elif new_role:
            print(f"::warning title=Card role added::app {app} gains the card role {role}, which "
                  f"decides no paths yet.")
if refused:
    sys.exit(1)
PY
echo "Card roles checked against ${base:0:12}."
