#!/usr/bin/env bash
# Checks for the two GitHub steps provision.sh takes by itself (stages 4 and
# 5), run by CI and by hand:
#
#   bash scripts/tests/test-provision-github.sh
#
# push_rekey_commit runs against a bare local repository and a fake gh on
# PATH: a clean fast-forward is pushed; a stray, unsigned or overreaching
# commit, or a main that has moved on, is refused with nothing pushed; a
# protected main gets a pull request that the fake squash-merges, or a stop
# that names the pull request or the branch. ensure_deploy_key runs with a
# stub ssh as the box: the key is registered read-only and confirmed, a key
# that GitHub reports as able to write is refused and removed, and without
# gh (or without administrator rights) the run stops with the command that
# registers the key. Needs git, ssh-keygen, python3 and jq. No network.
# ok_ and bad always succeed, so 'test && ok_ || bad' cannot run both. Each
# case sets its settings in its own subshell, on purpose.
# shellcheck disable=SC2015,SC2030,SC2031
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
lib="$here/scripts/server/lib/orchestrate.sh"
failures=0
ok_() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }
command -v jq >/dev/null || { echo "FAIL: this test needs jq (the fake gh applies --jq with it)"; exit 1; }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
stubs="$work/bin" state="$work/gh"
mkdir -p "$stubs" "$state"
ssh-keygen -q -t ed25519 -N '' -C signer -f "$work/sign"
printf '[servers]\nclinic ansible_host=192.0.2.10\n\n[servers:vars]\ndeploy_repo_url=git@github.com:test-org/clinic.git\n' > "$work/hosts"

# --- the fake gh ---------------------------------------------------------------
# Logs every call to $state/log. Deploy keys live in $state/keys.json, pull
# requests in $state/prs.json. An own pull request's head is read live from
# the bare origin's branch. --jq is applied with jq -r, as gh does. Settings:
#   FAKE_GH_MISSING=1       gh does not run (exit 127)
#   FAKE_GH_ADMIN=false     the signed-in account is not a repository administrator
#   FAKE_GH_WRITABLE=1      GitHub stores a new key with write access whatever was asked
#   FAKE_GH_POST_FAIL=1     GitHub refuses to add a key
#   FAKE_GH_READBACK_FAIL=1 reading one key back fails (an API error)
#   FAKE_GH_MERGE=1         pr merge squash-merges the branch into main in $FAKE_BARE
#   FAKE_GH_MERGE_EXTRA=1   ... and the squash carries one more file than the branch
#   FAKE_GH_HEAD_OID=<sha>  GitHub reports this head for the own pull request
cat > "$stubs/gh" <<'EOF'
#!/usr/bin/env python3
import json, os, subprocess, sys, tempfile
state = os.environ["FAKE_GH_STATE"]
args = sys.argv[1:]
env = os.environ.get
with open(os.path.join(state, "log"), "a") as f:
    f.write(" ".join(args) + "\n")
if env("FAKE_GH_MISSING") == "1":
    sys.exit(127)
def opt(name):
    return args[args.index(name) + 1] if name in args else None
def out(obj):
    text = json.dumps(obj)
    jq = opt("--jq")
    if jq:
        sys.stdout.write(subprocess.run(["jq", "-r", jq], input=text, text=True, capture_output=True, check=True).stdout)
    else:
        print(text)
def load(name, default):
    p = os.path.join(state, name)
    return json.load(open(p)) if os.path.exists(p) else default
def save(name, obj):
    json.dump(obj, open(os.path.join(state, name), "w"))
def git(*a, **kw):
    return subprocess.run(["git", "--git-dir", env("FAKE_BARE")] + list(a), capture_output=True, text=True, check=True, **kw).stdout.strip()
def view(pr):
    v = dict(pr)
    v["baseRefName"] = env("FAKE_GH_BASE", "main")
    decision = env("FAKE_GH_REVIEW", "")
    if decision != "missing":
        v["reviewDecision"] = decision or None
    if not pr["isCrossRepository"]:
        v["headRefOid"] = env("FAKE_GH_HEAD_OID") or pr.get("headRefOid") or git("rev-parse", "refs/heads/" + pr["headRefName"])
    return v
keys = load("keys.json", [])
prs = load("prs.json", [])
if args[0] == "--version":
    print("gh version 0.0.0 (fake)")
elif args[0] == "api":
    method = opt("-X") or "GET"
    path = next(a for a in args[1:] if a.startswith("repos/"))
    parts = path.split("/")
    fields = {}
    for i, a in enumerate(args):
        if a in ("-f", "-F"):
            k, v = args[i + 1].split("=", 1)
            fields[k] = v
    if parts[3:] == ["branches", "main"]:
        if env("FAKE_GH_UNKNOWN"):
            sys.exit(1)
        out({"protected": bool(env("FAKE_GH_PROTECTED")) or os.path.exists(os.path.join(state, "protected"))})
    elif len(parts) == 3:
        out({"full_name": "/".join(parts[1:]), "permissions": {"admin": env("FAKE_GH_ADMIN", "true") == "true"}})
    elif len(parts) == 4 and method == "POST":
        if env("FAKE_GH_POST_FAIL") == "1":
            print('{"message": "key is already in use"}', file=sys.stderr); sys.exit(1)
        ro = fields.get("read_only") == "true" and env("FAKE_GH_WRITABLE") != "1"
        k = {"id": 100 + len(keys), "key": fields["key"], "title": fields["title"], "read_only": ro}
        keys.append(k); save("keys.json", keys); out(k)
    elif len(parts) == 4:
        out(keys)
    else:
        match = [k for k in keys if str(k["id"]) == parts[4]]
        if not match or (method == "GET" and env("FAKE_GH_READBACK_FAIL") == "1"):
            print('{"message": "Server Error"}', file=sys.stderr); sys.exit(1)
        if method == "DELETE":
            keys.remove(match[0]); save("keys.json", keys)
        else:
            out(match[0])
elif args[:2] == ["pr", "list"]:
    out([view(p) for p in prs if p["headRefName"] == opt("--head") and p["state"] == opt("--state").upper()])
elif args[:2] == ["pr", "create"]:
    url = "https://github.com/test-org/clinic/pull/%d" % (7 + len(prs))
    prs.append({"url": url, "headRefName": opt("--head"), "isCrossRepository": False,
                "headRepositoryOwner": {"login": "test-org"}, "state": "OPEN", "title": opt("--title")})
    save("prs.json", prs); print(url)
elif args[:2] in (["pr", "merge"], ["pr", "view"]):
    pr = next(p for p in prs if p["url"] == args[2])
    if args[1] == "view":
        out(view(pr)); sys.exit(0)
    if "--disable-auto" in args:
        sys.exit(0)
    if opt("--match-head-commit") != view(pr)["headRefOid"]:
        print("head commit mismatch", file=sys.stderr); sys.exit(1)
    if env("FAKE_GH_MERGE") == "refused":
        print("merge refused", file=sys.stderr); sys.exit(1)
    if env("FAKE_GH_MERGE") == "1":
        tree = git("rev-parse", "refs/heads/" + pr["headRefName"] + "^{tree}")
        if env("FAKE_GH_MERGE_EXTRA") == "1":
            idx = tempfile.mktemp()
            e = dict(os.environ, GIT_INDEX_FILE=idx)
            git("read-tree", tree, env=e)
            blob = git("hash-object", "-w", "--stdin", input="extra\n")
            git("update-index", "--add", "--cacheinfo", "100644," + blob + ",apps/extra.txt", env=e)
            tree = git("write-tree", env=e)
            os.unlink(idx)
        e = dict(os.environ, GIT_AUTHOR_NAME="GitHub", GIT_AUTHOR_EMAIL="noreply@github.com",
                 GIT_COMMITTER_NAME="GitHub", GIT_COMMITTER_EMAIL="noreply@github.com")
        new = git("commit-tree", tree, "-p", "refs/heads/main", "-m", "squash", env=e)
        git("update-ref", "refs/heads/main", new)
        if env("FAKE_GH_DELETE") and "--delete-branch" in args:
            pr["headRefOid"] = view(pr)["headRefOid"]
            git("update-ref", "-d", "refs/heads/" + pr["headRefName"])
        pr["mergeCommit"] = {"oid": new}
        pr["state"] = "MERGED"; save("prs.json", prs)
else:
    print("fake gh: unhandled " + " ".join(args), file=sys.stderr); sys.exit(1)
EOF
chmod +x "$stubs/gh"
export PATH="$stubs:$PATH" FAKE_GH_STATE="$state"
gh_reset() { rm -f "$state"/*; }

# --- a server repo with a bare origin -----------------------------------------
# fresh: a new bare origin and a clone on main with one commit, signing on.
fresh() {
  rm -rf "$work/origin.git" "$work/clone" "$work/other"
  git init -q --bare -b main "$work/origin.git"
  git init -q -b main "$work/clone"
  (
    cd "$work/clone"
    git config user.email op@example.test; git config user.name Op
    git config gpg.format ssh; git config user.signingkey "$work/sign.pub"; git config commit.gpgsign true
    mkdir -p secrets/host; echo 'creation_rules: []' > .sops.yaml; echo 'A=1' > secrets/.env.sops; echo x > README.md
    git add -A; git commit -q -m init
    git remote add origin "$work/origin.git"; git push -q origin main
    git fetch -q origin
  )
  export FAKE_BARE="$work/origin.git"
  gh_reset
}
rekey_commit() {  # rekey_commit [extra file] — the run's re-key commit
  ( cd "$work/clone"
    echo "# age1server" >> .sops.yaml; echo "B=$RANDOM" >> secrets/.env.sops
    [[ -z "${1:-}" ]] || echo y >> "$1"
    git add -A; git commit -q -m "secrets: encrypt to the server's age key (clinic) [skip ci]" )
}
origin_main() { git --git-dir="$work/origin.git" rev-parse refs/heads/main; }
push() {  # push -> sets out and rc
  rc=0
  out="$(cd "$work/clone" && set -euo pipefail && export HOST_ALIAS=clinic DRY_RUN=0 INVENTORY_FILE="${INV:-$work/hosts}" REKEY_PR_POLL=0 REKEY_PR_WAIT="${REKEY_PR_WAIT:-0}" \
    && { # shellcheck source=/dev/null
         source "$lib"; } && push_rekey_commit "${1:-test-org/clinic}" 2>&1)" || rc=$?
}

# --- 1. a clean fast-forward of the run's own commits ---------------------------
fresh
( cd "$work/clone"; echo 'notify_heartbeat_cloudwatch: true' > ansible-inventory.tmp
  mkdir -p ansible; mv ansible-inventory.tmp ansible/inventory.yml
  git add ansible/inventory.yml; git commit -q -m "heartbeat: CloudWatch dead-man for clinic" )
rekey_commit
push
[[ $rc -eq 0 && "$(origin_main)" == "$(git -C "$work/clone" rev-parse HEAD)" ]] \
  && ok_ "the heartbeat and re-key commits are pushed to main as a fast-forward" || bad "a clean fast-forward is pushed (rc $rc): $out"
push
[[ $rc -eq 0 ]] && ok_ "a second push with nothing new succeeds" || bad "a second push with nothing new (rc $rc): $out"

# --- 2. a stray local commit stops the push -----------------------------------
fresh; before="$(origin_main)"
( cd "$work/clone"; echo z >> README.md; git commit -q -am "fix the readme" )
rekey_commit
push
[[ $rc -eq 1 && "$(origin_main)" == "$before" && "$out" == *"fix the readme"*"not one this run writes"* ]] \
  && ok_ "a stray local commit stops the push, and main is unchanged" || bad "a stray local commit stops the push (rc $rc): $out"

# --- 3. a re-key commit that changes another file stops the push ---------------
fresh; before="$(origin_main)"
rekey_commit docker-compose.yml
push
[[ $rc -eq 1 && "$(origin_main)" == "$before" && "$out" == *"changes docker-compose.yml"* ]] \
  && ok_ "a re-key commit that changes a file outside secrets/ is refused" || bad "a re-key commit outside secrets/ (rc $rc): $out"

# --- 4. an unsigned re-key commit stops the push -------------------------------
fresh; before="$(origin_main)"
( cd "$work/clone"; git config commit.gpgsign false )
rekey_commit
push
[[ $rc -eq 1 && "$(origin_main)" == "$before" && "$out" == *"is not signed"* ]] \
  && ok_ "an unsigned re-key commit is refused" || bad "an unsigned re-key commit (rc $rc): $out"

# --- 5. a commit by someone else with the re-key subject ------------------------
fresh; before="$(origin_main)"
( cd "$work/clone"; git config user.email intruder@example.test )
rekey_commit
( cd "$work/clone"; git config user.email op@example.test )
push
[[ $rc -eq 1 && "$(origin_main)" == "$before" && "$out" == *"intruder@example.test"* ]] \
  && ok_ "a re-key commit by another committer is refused" || bad "a re-key commit by another committer (rc $rc): $out"

# --- 6. a main that has moved on is not a fast-forward ---------------------------
fresh
git clone -q "$work/origin.git" "$work/other"
( cd "$work/other"; git -c commit.gpgsign=false -c user.email=a@b -c user.name=A commit -q --allow-empty -m "someone else's change"; git push -q origin main )
moved="$(origin_main)"
rekey_commit
push
[[ $rc -eq 1 && "$(origin_main)" == "$moved" && "$out" == *"origin/main has commits"* ]] \
  && ok_ "a main that has moved on stops the push, with nothing forced" || bad "a non-fast-forward stops the push (rc $rc): $out"

# --- 7. main moves between the check and the push ---------------------------------
fresh
git clone -q "$work/origin.git" "$work/other"
# The clone's pre-push hook pushes another change to main first, so the
# ancestry check passes and git's own push is refused.
cat > "$work/clone/.git/hooks/pre-push" <<EOF
#!/usr/bin/env bash
cd "$work/other" && git -c commit.gpgsign=false -c user.email=a@b -c user.name=A commit -q --allow-empty -m race && git push -q origin main
EOF
chmod +x "$work/clone/.git/hooks/pre-push"
rekey_commit
push
raced="$(origin_main)"
[[ $rc -eq 1 && "$(git --git-dir="$work/origin.git" log -1 --format=%s "$raced")" == race && "$out" == *"origin/main has commits"* ]] \
  && ok_ "a main that moves during the push is refused as not a fast-forward" || bad "a race with another push (rc $rc): $out"
rm -f "$work/clone/.git/hooks/pre-push"

# Even an account that can push through a rule must take the review path.
# No hook rejects a direct push here. Only the API reports the protection.
fresh
rekey_commit
before="$(origin_main)"
FAKE_GH_UNKNOWN=1 push
[[ $rc != 0 && "$(origin_main)" == "$before" ]] && ! grep -q "^pr " "$state/log" \
  && ok_ "an unreadable protection state stops before a push" || bad "an unreadable protection state (rc $rc)"

fresh
rekey_commit
before="$(origin_main)"
for review in REVIEW_REQUIRED CHANGES_REQUESTED missing; do
  FAKE_GH_PROTECTED=1 FAKE_GH_REVIEW="$review" FAKE_GH_MERGE=1 push
  [[ $rc != 0 && "$(origin_main)" == "$before" && "$out" == *"/pull/7"* ]] && ! grep -q "^pr merge" "$state/log" \
    && ok_ "no merge request while the review decision is $review" || bad "review decision $review (rc $rc): $out"
done
FAKE_GH_PROTECTED=1 FAKE_GH_REVIEW=APPROVED FAKE_GH_MERGE=1 push Test-Org/clinic
[[ $rc == 0 && "$(origin_main)" == "$(git -C "$work/clone" rev-parse HEAD)" && "$(grep -c "^pr create " "$state/log")" == 1 ]] \
  && ok_ "the approved rerun reuses the pull request regardless of owner capitalisation" || bad "reuse after approval (rc $rc): $out"

fresh
rekey_commit
before="$(origin_main)"
FAKE_GH_PROTECTED=1 FAKE_GH_BASE=other FAKE_GH_REVIEW=APPROVED FAKE_GH_MERGE=1 push
[[ $rc != 0 && "$(origin_main)" == "$before" ]] && ! grep -q "^pr merge" "$state/log" \
  && ok_ "a change to the base branch stops the merge" || bad "wrong base (rc $rc): $out"

fresh
rekey_commit
before="$(origin_main)"
FAKE_GH_PROTECTED=1 FAKE_GH_REVIEW=APPROVED FAKE_GH_MERGE=refused push
[[ $rc != 0 && "$(origin_main)" == "$before" && "$(grep -c "^pr merge " "$state/log")" == 1 ]] \
  && ok_ "a refused merge stops without a second attempt" || bad "refused merge (rc $rc): $out"

# --- 8. a protected main: a pull request, squash-merged ---------------------------
protect() {
  touch "$state/protected"
  cat > "$work/origin.git/hooks/pre-receive" <<'EOF'
#!/usr/bin/env bash
while read -r _ _ ref; do
  [[ "$ref" != refs/heads/main ]] || { echo "error: GH006: Protected branch update failed for refs/heads/main." >&2; exit 1; }
done
EOF
  chmod +x "$work/origin.git/hooks/pre-receive"
}
# The API still says main is writable, but the server has changed its
# rule in the meantime. Never turn a refused push into a second write.
fresh; protect
rm -f "$state/protected"
rekey_commit
before="$(origin_main)"
FAKE_GH_MERGE=1 push
[[ $rc != 0 && "$(origin_main)" == "$before" && -z "$(git --git-dir="$work/origin.git" branch --list 'provision/*')" ]] \
  && ! grep -q '^pr ' "$state/log" \
  && ok_ "a late refusal does not push another branch" || bad "a late refusal caused a second write (rc $rc)"

fresh; protect
rekey_commit
head_tree="$(git -C "$work/clone" rev-parse 'HEAD^{tree}')"
FAKE_GH_MERGE=1 push
[[ $rc -eq 0 && "$(git --git-dir="$work/origin.git" rev-parse 'main^{tree}')" == "$head_tree" ]] \
  && ok_ "a protected main gets a pull request that is squash-merged" || bad "a protected main gets a merged pull request (rc $rc): $out"
grep -q "^pr merge https://github.com/test-org/clinic/pull/7 --repo test-org/clinic --auto --squash" "$state/log" \
  && ok_ "the pull request is set to squash-merge automatically" || bad "the pull request is set to squash-merge automatically: $(cat "$state/log")"
grep -q -- "--match-head-commit $(git --git-dir="$work/origin.git" rev-parse refs/heads/provision/rekey-clinic)" "$state/log" \
  && ok_ "the merge is pinned to the checked commit" || bad "the merge is pinned with --match-head-commit: $(cat "$state/log")"
subj="$(git --git-dir="$work/origin.git" log -1 --format=%s refs/heads/provision/rekey-clinic)"
[[ "$subj" == "secrets: encrypt to the server's age key (clinic)" ]] \
  && ok_ "the pull request's head commit drops [skip ci], so required checks run" || bad "the pull request's head commit drops [skip ci]: $subj"
[[ "$(git -C "$work/clone" rev-parse HEAD)" == "$(origin_main)" ]] \
  && ok_ "the clone's main moves onto the squash merge" || bad "the clone's main moves onto the squash merge"

# Protected settings are squashed before provision makes its own commits.
# Exercise the real new-server state across two invocations and a no-op rerun.
for review_path in inline manual retained; do
  fresh; protect
  (
  cd "$work/clone"
  export SERVER_ROOT="$work/clone" INVENTORY_FILE="$work/hosts" FAKE_GH_DELETE=1 FAKE_GH_MERGE=1 REKEY_PR_POLL=0 REKEY_PR_WAIT=0
  mkdir -p ansible
  echo "servers: {}" > ansible/inventory.yml
  git add ansible/inventory.yml
  git commit -q -m "new-server: settings for clinic"
  python3 - "$here/scripts/server/new-server" "$review_path" <<'PY'
import os
import runpy
import subprocess
import sys
from types import SimpleNamespace

ns = runpy.run_path(sys.argv[1])
def setup():
    run = ns["Run"](SimpleNamespace(dry_run=False, json=True), ns["Out"](True))
    run.slug, run.alias, run.state = "test-org/clinic", "clinic", ns["State"]()
    return run

def head():
    return ns["git_out"]("rev-parse", "HEAD")

original = head()
ns["State"]().set(commit=original)
if sys.argv[2] != "inline":
    os.environ["FAKE_GH_REVIEW"] = "REVIEW_REQUIRED"
    try:
        setup().push()
    except ns["Stop"] as stop:
        assert stop.code == "github-refused" and "/pull/7" in stop.kw["why"]
    else:
        raise AssertionError("the pending review must stop setup")
    os.environ["FAKE_GH_REVIEW"] = "APPROVED"
    if sys.argv[2] == "retained":
        del os.environ["FAKE_GH_DELETE"]
    subprocess.run(["gh", "pr", "merge", "https://github.com/test-org/clinic/pull/7",
                    "--repo", "test-org/clinic", "--squash", "--match-head-commit", original,
                    "--delete-branch"], check=True)
    os.environ["FAKE_GH_HEAD_OID"] = "1" * 40
    assert setup().main_problem(True) and head() == original
    del os.environ["FAKE_GH_HEAD_OID"]
    if sys.argv[2] == "retained":
        problem = setup().main_problem(True)
        assert problem and "tip is the reviewed commit" in problem[1]
        branch = "refs/heads/provision/rekey-clinic"
        # Only the fixture owner removes the completed branch at its reviewed SHA.
        subprocess.run(["git", "--git-dir", os.environ["FAKE_BARE"], "update-ref", "-d", branch, original], check=True)
        os.environ["FAKE_GH_DELETE"] = "1"
    assert setup().main_problem(True) is None
    assert head() != original and ns["State"]().get("commit") == head()
    # Simulate a stop after moving main but before recording the new SHA.
    ns["State"]().set(commit=original)
setup().push()
assert head() != original and head() == ns["git_out"]("rev-parse", "origin/main")
with open("secrets/recovery.sops", "w") as f:
    f.write("inventory sealed\\n")
subprocess.run(["git", "add", "secrets/recovery.sops"], check=True)
subprocess.run(["git", "commit", "-q", "-m", "secrets: seal the inventory into the recovery set (clinic)"], check=True)
setup().push()
sealed = head()
setup().push()
assert sealed == head() == ns["git_out"]("rev-parse", "origin/main")
PY
) && [[ $(grep -c '^pr merge ' "$state/log") == 2 ]] \
  && ok_ "$review_path settings squash permits the inventory seal and a clean rerun" || bad "new-server after the $review_path settings squash"
done

# --- 9. a protected main whose pull request is not merged in time -------------------
fresh; protect
rekey_commit
REKEY_PR_WAIT=0 push
[[ $rc -eq 2 && "$out" == *"has not merged the pull request https://github.com/test-org/clinic/pull/7"* ]] \
  && ok_ "a pull request that is not merged in time stops the run, naming it" || bad "an unmerged pull request stops the run (rc $rc): $out"
grep -q "^pr merge https://github.com/test-org/clinic/pull/7 --repo test-org/clinic --disable-auto" "$state/log" \
  && ok_ "a pull request that is not merged in time has its auto-merge turned off" || bad "auto-merge is turned off on timeout: $(cat "$state/log")"

# --- 10. a protected main without gh ---------------------------------------------
fresh; protect
rekey_commit
FAKE_GH_MISSING=1 push
[[ $rc -eq 2 && "$out" == *"pushed the re-key to the branch provision/rekey-clinic"* \
   && "$(git --git-dir="$work/origin.git" rev-parse refs/heads/provision/rekey-clinic)" == "$(git -C "$work/clone" rev-parse HEAD)" ]] \
  && ok_ "without gh, a protected main stops with the branch to merge" || bad "without gh, a protected main stops (rc $rc): $out"

# The operator squash-merges in the browser. Without gh, preserve
# the signed head and follow the manual checkout in the guide.
signed_head="$(git -C "$work/clone" rev-parse HEAD)"
( cd "$work/clone"
  merged="$(git commit-tree 'HEAD^{tree}' -p origin/main -m squash)"
  git --git-dir="$work/origin.git" fetch -q "$work/clone" "$merged:refs/heads/main"
)
FAKE_GH_MISSING=1 push
[[ $rc -eq 2 && "$out" == *"verify that $signed_head was squash-merged"* && "$(git -C "$work/clone" rev-parse HEAD)" == "$signed_head" ]] \
  && ok_ "without gh, an unconfirmed squash leaves the local branch alone" || bad "manual checkout instructions (rc $rc): $out"
( cd "$work/clone"
  git fetch -q origin main
  git diff --exit-code HEAD origin/main
  git branch -m saved-rekey
  git switch -q -c main --track origin/main
)
FAKE_GH_MISSING=1 push
[[ $rc -eq 0 && "$(git -C "$work/clone" rev-parse saved-rekey)" == "$signed_head" && "$(git -C "$work/clone" rev-parse HEAD)" == "$(origin_main)" ]] \
  && ok_ "manual checkout resumes without gh and keeps the signed re-key" || bad "manual checkout (rc $rc): $out"

# --- 11. a protected main on a server that does not trust GitHub's merges --------------
fresh; protect
rekey_commit
{ cat "$work/hosts"; echo "deploy_trust_github_merges=false"; } > "$work/hosts-nomerge"
INV="$work/hosts-nomerge" push
[[ $rc -eq 2 && "$out" == *"does not trust GitHub's merges"*  ]] && ! grep -q "^pr " "$state/log" \
  && ok_ "no pull request is opened when the server would not deploy a GitHub merge" || bad "deploy_trust_github_merges=false (rc $rc): $out"

# --- 12. a fork's pull request with the same branch name is never merged ----------
fresh; protect
rekey_commit
printf '[{"url": "https://github.com/test-org/clinic/pull/3", "headRefName": "provision/rekey-clinic", "isCrossRepository": true, "headRepositoryOwner": {"login": "attacker"}, "headRefOid": "%s", "state": "OPEN"}]' \
  "$(git -C "$work/clone" rev-parse HEAD)" > "$state/prs.json"
FAKE_GH_MERGE=1 push
[[ $rc -eq 0 && "$out" == *"ignored the pull request https://github.com/test-org/clinic/pull/3"* ]] && ! grep -q "^pr merge https://github.com/test-org/clinic/pull/3" "$state/log" \
  && ok_ "a fork's pull request with the same branch name is refused, and provision merges its own" || bad "a fork's pull request is refused (rc $rc): $out $(cat "$state/log")"

# --- 13. a pull request whose head is not the checked commit is never merged ----------
fresh; protect
rekey_commit
before="$(origin_main)"
FAKE_GH_HEAD_OID=1111111111111111111111111111111111111111 FAKE_GH_MERGE=1 push
[[ $rc -eq 1 && "$out" == *"not the commit provision checked"* && "$(origin_main)" == "$before" ]] && ! grep -q "^pr merge" "$state/log" \
  && ok_ "a pull request whose head has moved is refused, and nothing is merged" || bad "a moved head is refused (rc $rc): $out"

# --- 14. main's files differ from the checked commit after the merge ----------------
fresh; protect
rekey_commit
FAKE_GH_MERGE=1 FAKE_GH_MERGE_EXTRA=1 push
[[ $rc -eq 1 && "$out" == *"MAIN DOES NOT MATCH THE CHECKED COMMIT"* ]] \
  && ok_ "a merge whose files differ from the checked commit stops the run" || bad "a tree mismatch after the merge stops the run (rc $rc): $out"

# --- 15. signatures verified against deploy_allowed_signers ------------------------
ssh-keygen -q -t ed25519 -N '' -C other -f "$work/other-sign"
{ cat "$work/hosts"; printf 'deploy_allowed_signers=["op@example.test %s"]\n' "$(awk '{print $1" "$2}' "$work/sign.pub")"; } > "$work/hosts-signers"
fresh
rekey_commit
INV="$work/hosts-signers" push
[[ $rc -eq 0 && "$(origin_main)" == "$(git -C "$work/clone" rev-parse HEAD)" ]] \
  && ok_ "a commit signed by an allowed signer verifies and is pushed" || bad "an allowed signer's commit is pushed (rc $rc): $out"
fresh; before="$(origin_main)"
( cd "$work/clone"; git config user.signingkey "$work/other-sign.pub" )
rekey_commit
INV="$work/hosts-signers" push
[[ $rc -eq 1 && "$(origin_main)" == "$before" && "$out" == *"does not verify against deploy_allowed_signers"* ]] \
  && ok_ "a commit signed by a key outside deploy_allowed_signers is refused" || bad "an unlisted signer is refused (rc $rc): $out"

# --- 16. a symlink among the secrets ---------------------------------------------------
fresh; before="$(origin_main)"
( cd "$work/clone"; ln -s ../../etc/passwd secrets/link.sops; git add -A
  git commit -q -m "secrets: encrypt to the server's age key (clinic) [skip ci]" )
push
[[ $rc -eq 1 && "$(origin_main)" == "$before" && "$out" == *"symlink"* ]] \
  && ok_ "a re-key commit that adds a symlink under secrets/ is refused" || bad "a symlink under secrets/ is refused (rc $rc): $out"

# --- the deploy key ---------------------------------------------------------------
# The stub ssh is the box after bootstrap. ROOT_KEY=0: bootstrap has made the
# key in the deploy account and no site play has copied it to root yet (a new
# server). ROOT_KEY=1: root has its copy (any later run). git ls-remote with
# the key works once the fake GitHub holds it. The stub reads each command
# with its quoting removed, and lets every other command succeed.
ssh-keygen -q -t ed25519 -N '' -C "deploy@clinic read-only" -f "$work/boxkey"
export STUB_WORK="$work"
cat > "$stubs/ssh" <<'EOF'
#!/usr/bin/env bash
cmd="${*: -1}"; cmd="${cmd//\\/}"; cmd="${cmd//\'/}"
case "$cmd" in
  *'test -f /etc/vps-scaffold/deploy-key') [[ "${ROOT_KEY:-0}" == 1 ]] ;;
  *'ssh-keygen -y -f /etc/vps-scaffold/deploy-key') [[ "${ROOT_KEY:-0}" == 1 ]] && cat "$STUB_WORK/boxkey.pub" ;;
  *'cat /home/deploy/.ssh/github-deploy.pub') cat "$STUB_WORK/boxkey.pub" ;;
  *'git ls-remote git@github.com:test-org/clinic.git HEAD')
    echo "$cmd" >> "$STUB_WORK/ls-remote.log"
    [[ -f "$FAKE_GH_STATE/keys.json" ]] && grep -qF "$(awk '{print $2}' "$STUB_WORK/boxkey.pub")" "$FAKE_GH_STATE/keys.json" || exit 128
    echo "0000000000000000000000000000000000000000	HEAD" ;;
  *) cat >/dev/null; exit 0 ;;
esac
EOF
chmod +x "$stubs/ssh"
keyrun() {  # keyrun -> sets out and rc
  rc=0
  out="$(set -euo pipefail && export HOST_ALIAS=clinic DRY_RUN=0 INVENTORY_FILE="$work/hosts" DEPLOY_KEY_RETRY_SECONDS=0 \
    && { # shellcheck source=/dev/null
         source "$lib"; } && ensure_deploy_key git@github.com:test-org/clinic.git 2>&1 </dev/null)" || rc=$?
}
keys_read_only() { jq -r '[.[] | .read_only | tostring] | join(",")' "$state/keys.json" 2>/dev/null || true; }

for ROOT_KEY in 0 1; do
  export ROOT_KEY
  if [[ $ROOT_KEY == 1 ]]; then where="root's copy" want='-i /etc/vps-scaffold/deploy-key'
  else where="the deploy account's key" want='-i /home/deploy/.ssh/github-deploy'; fi
  gh_reset; : > "$work/ls-remote.log"
  keyrun
  [[ $rc -eq 0 && "$(keys_read_only)" == true && "$out" == *"confirms that the server's deploy key on test-org/clinic is read-only"* ]] \
    && ok_ "$where: the deploy key is registered read-only and confirmed through the API" || bad "$where: the deploy key is registered read-only (rc $rc): $out"
  grep -qF -- "$want" "$work/ls-remote.log" \
    && ok_ "$where: the box tests access with that key" || bad "$where: the box tests access with that key: $(cat "$work/ls-remote.log")"
  grep -q "^api -X POST repos/test-org/clinic/keys .*-F read_only=true" "$state/log" \
    && ok_ "$where: the key is added with read_only=true" || bad "$where: the key is added with read_only=true: $(cat "$state/log")"
  keyrun
  [[ $rc -eq 0 && "$(jq length "$state/keys.json")" == 1 ]] \
    && ok_ "$where: a re-run finds the registered key and adds no second one" || bad "$where: a re-run adds no second key (rc $rc): $out"

  gh_reset
  FAKE_GH_WRITABLE=1 keyrun
  [[ $rc -eq 1 && "$out" == *"able to write"*"has removed it"* && "$(keys_read_only)" == "" ]] \
    && ok_ "$where: a key GitHub stores with write access is refused and removed" || bad "$where: a writable key is refused and removed (rc $rc): $out keys: $(cat "$state/keys.json" 2>/dev/null)"
  grep -q "^api -X DELETE repos/test-org/clinic/keys/100" "$state/log" \
    && ok_ "$where: the writable key is deleted through the API" || bad "$where: the writable key is deleted: $(cat "$state/log")"
done
export ROOT_KEY=0

gh_reset
printf '[{"id": 55, "key": "%s", "title": "by hand", "read_only": false}]' "$(awk '{print $1" "$2}' "$work/boxkey.pub")" > "$state/keys.json"
keyrun
[[ $rc -eq 1 && "$out" == *"able to write"* && "$(keys_read_only)" == "" ]] \
  && ok_ "a key someone registered with write access is refused and removed" || bad "an existing writable key is refused (rc $rc): $out"

gh_reset
FAKE_GH_MISSING=1 keyrun
[[ $rc -eq 2 && "$out" == *"gh repo deploy-key add - --repo test-org/clinic"* && "$out" == *"$(awk '{print $2}' "$work/boxkey.pub")"* && ! -f "$state/keys.json" ]] \
  && ok_ "without gh, the run stops with the command that registers the key" || bad "without gh, the run stops with the command (rc $rc): $out"

gh_reset
FAKE_GH_READBACK_FAIL=1 keyrun
[[ $rc -eq 1 && "$out" == *"has deleted nothing"* && "$(keys_read_only)" == true ]] && ! grep -q "DELETE" "$state/log" \
  && ok_ "an API error on the read-back deletes nothing and stops the run" || bad "an API error on the read-back deletes nothing (rc $rc): $out $(cat "$state/log")"

gh_reset
FAKE_GH_POST_FAIL=1 keyrun
[[ $rc -eq 2 && "$out" == *"gh repo deploy-key add - --repo test-org/clinic"* && "$out" == *"$(awk '{print $2}' "$work/boxkey.pub")"* ]] \
  && ok_ "a key GitHub refuses despite administrator rights stops with the key and the manual step" || bad "a refused registration prints the key (rc $rc): $out"

gh_reset
FAKE_GH_ADMIN=false keyrun
[[ $rc -eq 2 && "$out" == *"CHECKPOINT"* && ! -f "$state/keys.json" ]] \
  && ok_ "without administrator rights, the run stops for a person" || bad "without administrator rights (rc $rc): $out"

if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all provision GitHub checks passed"
