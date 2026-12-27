#!/usr/bin/env bash
# check-image-provenance.sh — surface (and sanity-check) the git commit each
# first-party image was built from.
#
# Why: a container can pass its healthcheck while running STALE code. That bit
# us once — apps/users was pinned to a digest built from an old commit (the
# newer commits were only ever local, so CI never built them), so the deployed
# portal silently lacked its shared-secret gate. Nothing failed; everything was
# "healthy".
#
# This prints, for every pinned image in a first-party namespace, the
# revision + commit subject it was built from, whether that commit is the source
# repo's main HEAD, and FAILS if the commit is not in the source repo at all (a
# dangling / mis-pinned digest). It makes "exactly what code is deploying"
# visible on every PR, so a wrong-but-healthy image is caught by eye.
#
# It CANNOT detect a source commit that was never pushed — that is source-repo
# discipline, not something the consuming repo can see. It closes the visibility
# gap, not that specific hole.
#
# Since the 2026-11-04 review it also FAILS when the commit is not on the
# source repo's main branch (a branch or pull-request build), and when the CI
# of that commit did not pass. That is the gate that lets first-party
# digests automerge without a minimum release age: a digest reaches the
# server only when its code is on main and its CI passed.
#
# Its CI is the workflow runs that its push to main started:
#   - Every run of that push must have finished and passed, and a publishing job
#     must have passed in one of them. That is a job whose name has the word
#     "publish" or "push", or is "image". One that was skipped is a refusal.
#   - A failure in a later run, started by schedule or by hand, is a warning,
#     because it says nothing new about how the image was built, and it would
#     stop every server's updates.
#   - A later run that built the image is held to the same rule as the push. The
#     image's build record names its run. If the image names none, a failure
#     in any later run that could have published it is a refusal.
#   - A rerun of a run of that push replaces its result, whichever way it goes,
#     because a rerun can publish an image again.
#   - Any other failure is a refusal. That includes a check from another GitHub
#     app, for which GitHub does not say what started it. Such a check never
#     counts as the pass.
#
# An image with no revision label, or whose source repo the token cannot read,
# cannot be checked. These stay warnings so that adopting this check does not
# stall every update; PROVENANCE_STRICT=1 makes them failures.
set -uo pipefail

strict="${PROVENANCE_STRICT:-0}"

summary="${GITHUB_STEP_SUMMARY:-/dev/stdout}"
fail=0

# First-party namespaces: the server's own images, gated by their own repo
# CI. The GitHub owners come from FIRST_PARTY_OWNERS, else from
# first_party_owners in .scaffold-server.yml, else from the owner of this
# repository (a server whose images all live under its own owner needs to set
# nothing). Owners are separated by spaces or commas. Images owned by
# backbar-dev, Backbar's own, are always checked as well as these.
owners="${FIRST_PARTY_OWNERS:-}"
if [[ -z "$owners" && -f .scaffold-server.yml ]]; then
  owners="$(sed -nE 's/^first_party_owners:[[:space:]]*([^#]*).*/\1/p' .scaffold-server.yml | tr -d "'\"" | head -n1)"
fi
if [[ -z "$owners" ]]; then
  owners="${GITHUB_REPOSITORY_OWNER:-$(git remote get-url origin 2>/dev/null | sed -nE 's#.*github\.com[:/]([^/]+)/.*#\1#p')}"
  echo "NOTE: first_party_owners is not set in .scaffold-server.yml, so only images under this repository's owner (${owners:-unknown}) and Backbar's own are checked. If the server runs first-party images from other GitHub owners, list them all there, separated by spaces." >&2
fi
owners="$(tr ',' ' ' <<<"$owners" | xargs)"
if [[ -z "$owners" ]]; then
  echo "FAIL: no first-party GitHub owner is known; set first_party_owners in .scaffold-server.yml (for example: first_party_owners: example-org)." >&2
  exit 1
fi
for o in $owners; do
  if ! [[ "$o" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,38})$ ]]; then
    echo "FAIL: first_party_owners holds '$o', which is not a GitHub owner name; correct it in .scaffold-server.yml." >&2
    exit 1
  fi
done
[[ " $owners " == *" backbar-dev "* ]] || owners="$owners backbar-dev"
first_party_re="ghcr\.io/($(tr ' ' '|' <<<"$owners"))/"
is_first_party_owner() { [[ " $owners " == *" $1 "* ]]; }

{
  echo "## Image provenance (first-party)"
  echo ""
  echo "| image | revision | commit | vs source main | in source? |"
  echo "|---|---|---|---|---|"
} >> "$summary"

refs=()
while IFS= read -r r; do
  [[ -n "$r" ]] && refs+=("$r")
done < <(grep -rhoE 'image:[[:space:]]*\S+' apps/*/docker-compose.yml 2>/dev/null \
  | awk '{print $2}' | grep -E "$first_party_re" | sort -u)

if [[ ${#refs[@]} -eq 0 ]]; then
  echo "| _(none pinned)_ | | | | |" >> "$summary"
  echo "No first-party images pinned — nothing to check."
  exit 0
fi

label() { # ref, label-key -> first non-empty value across platforms
  # A multi-platform index exposes .Image as a per-platform map; a plain
  # single-platform manifest exposes one image, so fall back to that form.
  { docker buildx imagetools inspect "$1" \
      --format "{{ range \$p,\$i := .Image }}{{ index \$i.Config.Labels \"$2\" }}{{ \"\n\" }}{{ end }}" 2>/dev/null \
    || docker buildx imagetools inspect "$1" \
      --format "{{ index .Image.Config.Labels \"$2\" }}" 2>/dev/null; } \
    | grep -v '^$' | sort -u | head -1
}

# judge: reads the workflow runs of a commit and then its check runs, one a
# line. "built" has the ids of the runs that the image names as its build, with
# a space around each. Prints PASS, or a FAIL line for each reason to refuse the image, and a
# WARN line for each failure that is no reason to.
judge() {
  awk -F'\t' -v built="$1" '
    function failed(c) { return c != "success" && c != "skipped" && c != "neutral" }
    function publishes(job) {
      sub(/^.* \/ /, "", job); job = tolower(job)
      return job == "image" || job ~ /(^|[^a-z])(publish|push)([^a-z]|$)/
    }
    function refuse(why) { if (!(why in said)) print "FAIL " why; said[why] = refused = 1 }
    function started(suite) { return suite in kind ? kind[suite] : "unknown" }
    function tell(what, suite, conclusion) {
      if (started(suite) == "push") refuse(what " did not pass in the push to main (" conclusion ").")
      else if (started(suite) == "built") refuse(what " did not pass in the run that built the image, started " how[suite] " (" conclusion ").")
      else if (started(suite) == "later" && !named && suite in could)
        refuse(what " did not pass in a run started " how[suite] " (" conclusion "). That run could have published the image, and the image does not name the run that built it.")
      else if (started(suite) == "later") {
        why = what " did not pass later, in a run started " how[suite] " (" conclusion "). The image is not refused for this, but look at the failure."
        if (!(why in said)) print "WARN " why
        said[why] = 1
      } else if (started(suite) == "other") refuse(what " did not pass (" conclusion ") in a run that was started by the event " how[suite] ".")
      else refuse(what " did not pass (" conclusion "). GitHub does not say what started this check, so it counts against the image.")
    }
    $1 == "run" {
      kind[$2] = "other"; how[$2] = $3
      if ($3 == "push" && $4 == "main") { kind[$2] = "push"; pushes++ }
      else if ($3 == "schedule") { kind[$2] = "later"; how[$2] = "by schedule" }
      else if ($3 == "workflow_dispatch") { kind[$2] = "later"; how[$2] = "by hand" }
      if (index(built, " " $8 " ")) { named = 1; if (kind[$2] == "later") kind[$2] = "built" }
      if ($5 != "completed") {
        if (kind[$2] == "push") refuse("The workflow \"" $7 "\" of the push to main has not finished. Run this check again when it has.")
        if (kind[$2] == "built") refuse("The workflow \"" $7 "\", which built the image, has not finished. Run this check again when it has.")
      } else if (failed($6)) result[$2] = $6
      title[$2] = $7
    }
    $1 == "check" {
      suite = $3 == "github-actions" ? $2 : "app " $3
      if ($5 == "completed" && failed($6)) { bad[++n] = $7; in_suite[n] = suite; ended[n] = $6; told[suite] = 1 }
      if (publishes($7) && $6 != "skipped") could[suite] = 1
      if (started(suite) == "push" && publishes($7)) {
        if ($6 == "success") published++
        if ($6 == "skipped") refuse("The publishing job \"" $7 "\" was skipped in the push to main.")
      }
    }
    END {
      for (i = 1; i <= n; i++) tell("The check \"" bad[i] "\"", in_suite[i], ended[i])
      # A run can fail with no failed check, for example when it never started.
      for (suite in result) if (!(suite in told)) tell("The workflow \"" title[suite] "\"", suite, result[suite])
      if (!pushes) refuse("GitHub has no workflow run for its push to main.")
      else if (!published && !refused) refuse("No publishing job ran in its push to main. Its name must have the word \"publish\" or \"push\", or be \"image\".")
      if (!refused) print "PASS"
    }'
}

for ref in "${refs[@]}"; do
  name="${ref%@*}"
  # A private package the token cannot pull reads as "no labels"; say so
  # instead, because the fix is access, not the image's build.
  if ! docker buildx imagetools inspect "$ref" >/dev/null 2>&1; then
    echo "| \`$name\` | — | (image unreadable) | — | ⚠️ unverifiable |" >> "$summary"
    echo "WARN: cannot read $name from the registry (a private package this token cannot pull?). Grant this repository read access to the package, or log in to ghcr.io before this check." >&2
    [[ "$strict" == 1 ]] && fail=1
    continue
  fi
  rev="$(label "$ref" org.opencontainers.image.revision)"
  src="$(label "$ref" org.opencontainers.image.source)"

  if [[ -z "$rev" ]]; then
    echo "| \`$name\` | — | (no revision label) | — | ⚠️ unverifiable |" >> "$summary"
    echo "WARN: $name carries no revision label — build it with docker/metadata-action so provenance is traceable." >&2
    [[ "$strict" == 1 ]] && fail=1
    continue
  fi

  # Derive the source repo from the image PATH (the trust anchor — we only reach
  # this loop for images in a first-party namespace). The
  # image's own source label is attacker-influenceable, so only honour it when
  # its owner is still first-party (it can then name the exact repo but can't
  # redirect verification to an external one).
  slug="$(sed -E 's#^ghcr\.io/([^/]+)/([^:@]+).*#\1/\2#' <<<"$name")"
  if [[ "$src" =~ github\.com/([^/]+)/([^/[:space:]]+) ]]; then
    owner="${BASH_REMATCH[1]}"; repo="${BASH_REMATCH[2]%.git}"
    is_first_party_owner "$owner" && slug="$owner/$repo"
  fi

  short="${rev:0:9}"

  # Is the source repo reachable to us? (public always; private needs a token
  # with cross-repo read — absent that we warn rather than fail.)
  if ! gh api "repos/$slug" --jq .full_name >/dev/null 2>&1; then
    echo "| \`$name\` | \`$short\` | — | — | ⚠️ $slug unreachable |" >> "$summary"
    echo "WARN: cannot reach source repo $slug to verify $name@$short (private / no token?)." >&2
    [[ "$strict" == 1 ]] && fail=1
    continue
  fi

  # Verify the revision is a real commit in the source repo. Key off gh's EXIT
  # CODE, not output emptiness: on a 404/422 gh prints the error JSON to stdout
  # (non-empty) and exits non-zero, so an emptiness test would let a dangling
  # pin pass. pipefail propagates gh's status through the `head` pipe.
  if ! subject="$(gh api "repos/$slug/commits/$rev" --jq '.commit.message' 2>/dev/null | head -1)" \
       || [[ -z "$subject" ]]; then
    echo "| \`$name\` | \`$short\` | — | — | ❌ NOT in $slug |" >> "$summary"
    echo "FAIL: $name is pinned to a digest built from $short, which is not a commit in $slug (dangling / mis-pinned)." >&2
    fail=1
    continue
  fi

  # The commit must be on main: compare main...rev reports "identical" or
  # "behind" exactly when rev is main or one of its ancestors.
  if ! cmp="$(gh api "repos/$slug/compare/main...$rev" --jq '"\(.status) \(.behind_by)"' 2>/dev/null)" || [[ -z "$cmp" ]]; then
    echo "| \`$name\` | \`$short\` | — | — | ❌ cannot compare with main |" >> "$summary"
    echo "FAIL: cannot compare $short with main in $slug." >&2
    fail=1
    continue
  fi
  case "${cmp%% *}" in
    identical) vsmain="= main HEAD" ;;
    behind) vsmain="behind main by ${cmp#* }" ;;
    *)
      echo "| \`$name\` | \`$short\` | — | not on main | ❌ not on main |" >> "$summary"
      echo "FAIL: $name was built from $short, which is not on $slug's main branch (${cmp%% *}): a branch or pull-request build." >&2
      fail=1
      continue
      ;;
  esac

  # Its CI must have passed. A check run does not say what started it, but the
  # workflow run of the same check suite does. Paged, because a busy commit has
  # more than one page of either.
  if ! runs="$(gh api --paginate "repos/$slug/actions/runs?head_sha=$rev&per_page=100" --jq '.workflow_runs[]
                 | ["run", .check_suite_id, .event, .head_branch, .status, .conclusion, .name, .id] | map(. // "-") | @tsv' 2>/dev/null)" \
       || ! checks="$(gh api --paginate "repos/$slug/commits/$rev/check-runs?per_page=100" --jq '.check_runs[]
                 | ["check", .check_suite.id, .app.slug, "-", .status, .conclusion, .name] | map(. // "-") | @tsv' 2>/dev/null)"; then
    echo "| \`$name\` | \`$short\` | — | ${vsmain} | ❌ checks unreadable |" >> "$summary"
    echo "FAIL: cannot read the workflow runs and check runs on $short in $slug." >&2
    fail=1
    continue
  fi
  # The build record that BuildKit keeps beside the image names the workflow run.
  built=" $(docker buildx imagetools inspect "$ref" --format '{{json .Provenance}}' 2>/dev/null \
    | grep -oE 'https://github\.com/[^/"]+/[^/"]+/actions/runs/[0-9]+' | sed 's#.*/##' | sort -u | tr '\n' ' ')"
  verdict="$(judge "$built" <<<"$runs"$'\n'"$checks")"
  later="$(sed -n 's/^WARN //p' <<<"$verdict")"
  if [[ -n "$later" ]]; then
    while IFS= read -r why; do
      echo "WARN: $name was built from $short in $slug. $why" >&2
    done <<<"$later"
  fi
  if ! grep -q '^PASS$' <<<"$verdict"; then
    echo "| \`$name\` | \`$short\` | — | ${vsmain} | ❌ CI did not pass |" >> "$summary"
    while IFS= read -r why; do
      echo "FAIL: $name was built from $short in $slug. $why" >&2
    done < <(sed -n 's/^FAIL //p' <<<"$verdict" | grep . || echo "Its CI could not be judged.")
    fail=1
    continue
  fi

  subject="${subject//|/\\|}"
  echo "| \`$name\` | \`$short\` | ${subject} | ${vsmain} | ✅ in $slug${later:+, ⚠️ a later check failed} |" >> "$summary"
  echo "OK: $name ← $short \"$subject\" ($vsmain)"
done

if [[ "$fail" -ne 0 ]]; then
  echo "Image provenance check FAILED — a pinned first-party image was not built from a commit on its source repo's main whose CI passed." >&2
  exit 1
fi
echo "Image provenance check passed."
