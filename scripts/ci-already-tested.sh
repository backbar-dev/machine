#!/usr/bin/env bash
# ci-already-tested.sh: has CI already passed on exactly these files?
#
# A pull request's CI tests its branch merged into main. When the branch holds
# the commit that main was at before the merge, that is the branch itself, so a
# merged commit with the same files as the branch needs no second run. This
# writes run=false to $GITHUB_OUTPUT only when all of that is shown:
#   - the commit came from a merged pull request of a branch in this repository,
#   - the branch's files are the commit's files (the same Git tree),
#   - the branch holds the commit's parent, and
#   - the newest CI run for the pull request's last commit passed.
# In every other case, also when GitHub does not answer, it writes run=true.
# A pull request, the nightly run and a run by hand always run.
set -uo pipefail
answer() { echo "run=$1: $2"; echo "run=$1" >>"${GITHUB_OUTPUT:-/dev/null}"; exit 0; }
[[ $GITHUB_EVENT_NAME == push || $GITHUB_WORKFLOW == Release ]] || answer true "this run always tests"
commit=$(git rev-parse HEAD) || answer true "no commit"
head=$(gh api "repos/$GITHUB_REPOSITORY/commits/$commit/pulls" --jq ".[] | select(.merged_at != null
  and .merge_commit_sha == \"$commit\" and .base.ref == \"main\"
  and .head.repo.full_name == \"$GITHUB_REPOSITORY\") | .head.sha") || answer true "GitHub did not name the pull request"
[[ $head =~ ^[0-9a-f]{40}$ ]] || answer true "no pull request of this repository was merged as this commit"
git fetch -q origin "$head" || answer true "the branch's last commit could not be fetched"
[[ $(git rev-parse "$head^{tree}") == "$(git rev-parse "$commit^{tree}")" ]] || answer true "the merged files differ from the branch's"
git merge-base --is-ancestor "$commit^1" "$head" || answer true "main had moved on from the branch"
passed=$(gh api "repos/$GITHUB_REPOSITORY/actions/workflows/ci.yml/runs?event=pull_request&head_sha=$head&per_page=100" \
  --jq "[.workflow_runs[] | select(.head_repository.full_name == \"$GITHUB_REPOSITORY\")] | max_by(.run_number)
    | select(.conclusion == \"success\") | .html_url") || answer true "GitHub did not list the runs"
[[ -n $passed ]] || answer true "the newest run for the branch did not pass"
answer false "the same files passed in $passed"
