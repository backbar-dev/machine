#!/usr/bin/env bash
# release-tag.sh -- decide whether a commit on main needs a release, and write
# its notes. Used by .github/workflows/release.yml; safe to run by hand.
#
#   bash scripts/release-tag.sh <commit> <notes-file>
#
# Prints the tag to create (vYYYY.MM.DD, or vYYYY.MM.DD.N for the N-th release
# that day) and writes the release notes to <notes-file>, or prints nothing
# when nothing shipped has changed since the last release tag. "Shipped" is
# every path except docs/, design-docs/ and Markdown files. The notes list the
# upgrade notes (upgrading.d/) added since the last tag, each with its
# Auto-apply line, so a server that follows releases sees the operator actions
# in one place.
# The date is the commit's own (UTC), so a re-run names the same tag.
set -euo pipefail

commit="${1:?usage: release-tag.sh <commit> <notes-file>}"
notes="${2:?usage: release-tag.sh <commit> <notes-file>}"
commit="$(git rev-parse --verify "$commit^{commit}")"
TAG_RE='^v[0-9]{4}\.[0-9]{2}\.[0-9]{2}(\.[0-9]+)?$'

# The newest release tag reachable from the commit.
last=""
while IFS= read -r t; do
  [[ "$t" =~ $TAG_RE ]] && { last="$t"; break; }
done < <(git tag --merged "$commit" --sort=-creatordate)

if [[ -n "$last" ]]; then
  [[ "$(git rev-parse "$last^{commit}")" == "$commit" ]] && exit 0
  changed="$(git diff --name-only "$last" "$commit" -- . ':(exclude)docs/**' ':(exclude)design-docs/**' ':(exclude)*.md')"
  [[ -n "$changed" ]] || exit 0
fi

day="$(TZ=UTC git show -s --format=%cd --date=format-local:%Y.%m.%d "$commit")"
tag="v$day"; n=1
while git rev-parse -q --verify "refs/tags/$tag" >/dev/null; do
  n=$((n + 1)); tag="v$day.$n"
done

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
# The last tag may predate upgrading.d/; the script reads either layout.
python3 "$(dirname "$0")/upgrading-notes.py" new "${last:--}" "$commit" > "$tmp/new.json"
python3 - "$tmp/new.json" "$last" "$commit" > "$notes" <<'PY'
import json, sys
entries, last, commit = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
print(f"Scaffold release at {commit[:12]}" + (f", after {last}." if last else "."))
print()
if not entries:
    print("No new upgrade notes: no operator action, and servers apply the host layer themselves.")
else:
    flagged = [e for e in entries if not e["auto_apply"]]
    if flagged:
        print("A person must act before the host layer is applied:")
        print()
        for e in flagged:
            print(f"- **{e['heading']}**: {e['action']}")
        print()
    print("Upgrade notes in this release:")
    print()
    for e in entries:
        print(f"- {e['heading']} (Auto-apply: {'yes' if e['auto_apply'] else 'no'})")
PY
echo "$tag"
