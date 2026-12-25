#!/usr/bin/env bash
# Checks for restore.sh's two modes, run by CI's lint job and by hand:
#
#   bash docker/tests/test-restore-modes.sh
#
# restore.sh refuses to start until the operator passes --drill or --real,
# and refuses both at once. A drill works on a new branch, drill/<date>,
# writes the drill settings into the tracked inventory and ansible/hosts, and
# leaves main alone; a real rebuild writes the new address and sets
# vps_drill_box=false explicitly. A clone part way through one mode cannot be
# carried on in the other. A drill refuses a scaffold without the drill-box
# marker, an untracked inventory, and a drill setting kept in secrets/host/.
#
# A throwaway server repo with a local bare origin, stub ssh and ansible, and
# real git signing with a throwaway key: no network and no server. Every ssh
# call fails, as to a box that does not exist yet, so a real run stops at the
# re-key (stage 4), after the stages under test. Needs PyYAML and ssh-keygen.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
stubs="$work/bin"
mkdir -p "$stubs"
cat > "$stubs/ssh" <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == -G ]]; then echo "hostname $2"; exit 0; fi
exit 255
EOF
for c in ansible-playbook ansible-galaxy scp sops; do printf '#!/usr/bin/env bash\nexit 0\n' > "$stubs/$c"; done
# The new server presents the host key in $work/host.pub, once there is one.
# shellcheck disable=SC2016  # $(cut) is for the stub written here
printf '#!/usr/bin/env bash\n[[ -f %q ]] && echo "192.0.2.20 $(cut -d" " -f1,2 %q)"\n' "$work/host.pub" "$work/host.pub" > "$stubs/ssh-keyscan"
chmod +x "$stubs"/*
export PATH="$stubs:$PATH"
# A home with no ~/.ssh, as on a fresh laptop or a CI runner.
export HOME="$work/home"
mkdir -p "$HOME"
: > "$work/age-key.txt"
export SOPS_AGE_KEY_FILE="$work/age-key.txt"
ssh-keygen -q -t ed25519 -N "" -C test -f "$work/signing" >/dev/null

# Two copies of the scaffold's scripts: this one, and one whose roles carry
# the drill-box marker, as they do once the backup-timers change is in.
drill_scaffold="$work/scaffold-drill"
mkdir -p "$drill_scaffold/ansible/roles/common/tasks" "$drill_scaffold/ansible/roles/deploy-user/files"
cp -R "$here/scripts" "$drill_scaffold/scripts"
cp "$here/ansible/roles/deploy-user/files/github_known_hosts" "$drill_scaffold/ansible/roles/deploy-user/files/"
printf -- '- name: The drill-box marker\n  when: vps_drill_box is defined\n' > "$drill_scaffold/ansible/roles/common/tasks/main.yml"

# new_repo <dir> <scaffold> — a server repo whose main is on a bare origin,
# with the example inventory tracked and the inventory key in place.
new_repo() {
  local repo="$1" scaffold="$2"
  git init -q --bare "$repo.origin.git"
  mkdir -p "$repo/scripts" "$repo/ansible"
  ln -s "$scaffold" "$repo/scaffold"
  : > "$repo/docker-compose.yml"
  : > "$repo/id_admin"
  sed "s|example-org/myserver|test-org/clinic|; s|ansible_ssh_private_key_file: .*|ansible_ssh_private_key_file: $repo/id_admin|; s|\"you@example.org ssh-ed25519 AAAA...\"|\"test@example.org $(cut -d' ' -f1,2 "$work/signing.pub")\"|" \
    "$here/ansible/inventory/inventory.example.yml" > "$repo/ansible/inventory.yml"
  git -C "$repo" init -q -b main
  git -C "$repo" config user.email test@example.org
  git -C "$repo" config user.name test
  git -C "$repo" config gpg.format ssh
  git -C "$repo" config user.signingkey "$work/signing.pub"
  git -C "$repo" config commit.gpgsign true
  printf 'id_admin\n.restore-decrypted\nansible/hosts\n' > "$repo/.gitignore"
  git -C "$repo" add .gitignore docker-compose.yml ansible/inventory.yml
  git -C "$repo" commit -q -m init
  git -C "$repo" remote add origin "$repo.origin.git"
  git -C "$repo" push -q origin main
}
restore() {  # restore <repo> <scaffold> <args...>
  local repo="$1" scaffold="$2"; shift 2
  (cd "$repo" && SERVER_ROOT="$repo" bash "$scaffold/scripts/server/restore.sh" "$@" 2>&1)
}
inv_host_var() {  # inv_host_var <ini> <name> — a host-line value, unquoted
  python3 -I -c 'import shlex, sys
for t in shlex.split(open(sys.argv[1]).read().split("[servers]\n", 1)[1].splitlines()[0])[1:]:
    k, _, v = t.partition("=")
    if k == sys.argv[2]: print(v)' "$1" "$2"
}

# --- no mode: refused before anything runs ----------------------------------
repo="$work/plain"; new_repo "$repo" "$here"
for args in "192.0.2.20" "--dry-run 192.0.2.20"; do
  rc=0
  # shellcheck disable=SC2086  # the arguments are split on purpose
  out="$(restore "$repo" "$here" $args)" || rc=$?
  [[ $rc -ne 0 && "$out" == *"needs --drill or --real"* && "$out" != *"0/11 Preflight"* ]] \
    && ok "restore.sh $args is refused without --drill or --real" || bad "restore.sh $args is refused without a mode (rc $rc): $out"
done
[[ ! -e "$repo/.restore-decrypted" && ! -e "$repo/ansible/hosts" ]] && ok "a refused run writes nothing" || bad "a refused run writes nothing"
[[ "$(git -C "$repo" rev-parse --abbrev-ref HEAD)" == main ]] && ok "a refused run stays on main" || bad "a refused run stays on main"
rc=0; out="$(restore "$repo" "$here" --drill --real 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"only one of --drill and --real"* ]] && ok "--drill with --real is refused" || bad "--drill with --real is refused (rc $rc): $out"
rc=0; out="$(restore "$repo" "$here" --help)" || rc=$?
[[ $rc -eq 0 && "$out" == *"--drill"*"--real"* ]] && ok "--help works without a mode and names both" || bad "--help (rc $rc)"

# --- a drill refuses a scaffold without the drill-box marker -----------------
rc=0; out="$(restore "$repo" "$here" --drill --dry-run 192.0.2.20)" || rc=$?
if grep -q vps_drill_box "$here/ansible/roles/common/tasks/main.yml"; then
  echo "skip: this scaffold has the drill-box marker"
else
  [[ $rc -ne 0 && "$out" == *"does not know vps_drill_box"* ]] && ok "a drill is refused when the scaffold lacks the drill-box marker" || bad "a drill is refused without the marker (rc $rc): $out"
fi

# --- a drill, dry run: previews the drill settings and the drill branch ------
rc=0; out="$(restore "$repo" "$drill_scaffold" --drill --dry-run 192.0.2.20)" || rc=$?
[[ $rc -eq 0 && "$out" == *"would create the branch drill/"* && "$out" == *"vps_drill_box=true"* \
   && "$out" == *"notify_deadman_accept_none=true"* && "$out" == *"push only that branch"* \
   && "$out" == *"No DNS change (drill)"* && "$out" == *"11/11 Verify"* ]] \
  && ok "a drill dry run previews the drill settings, the drill branch and every stage" || bad "a drill dry run (rc $rc): $out"
[[ "$(git -C "$repo" rev-parse --abbrev-ref HEAD)" == main && -z "$(git -C "$repo" branch --list 'drill/*')" ]] \
  && ok "a drill dry run creates no branch" || bad "a drill dry run creates no branch"

# --- a drill refuses a drill setting kept in secrets/host --------------------
mkdir -p "$repo/secrets/host"
printf 'notify_ntfy_token=ENC[x]\nnotify_deadman_url=ENC[y]\n' > "$repo/secrets/host/vars.env.sops"
rc=0; out="$(restore "$repo" "$drill_scaffold" --drill --dry-run 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"secrets/host/vars.env.sops sets notify_deadman_url"* ]] \
  && ok "a drill refuses a dead-man URL kept in secrets/host" || bad "a drill refuses a drill setting in secrets/host (rc $rc): $out"
rm -rf "$repo/secrets"

# --- a drill refuses an untracked inventory ----------------------------------
git -C "$repo" rm -q --cached ansible/inventory.yml
rc=0; out="$(restore "$repo" "$drill_scaffold" --drill --dry-run 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"a drill needs the tracked inventory"* ]] && ok "a drill refuses an untracked inventory" || bad "a drill refuses an untracked inventory (rc $rc): $out"
git -C "$repo" add ansible/inventory.yml

# --- a drill, for real, up to the re-key --------------------------------------
repo="$work/drill"; new_repo "$repo" "$drill_scaffold"
main_before="$(git -C "$repo" rev-parse main)"
rc=0; out="$(restore "$repo" "$drill_scaffold" --drill 192.0.2.20)" || rc=$?
branch="drill/$(date -u +%F)"
[[ "$out" == *"3/11 Verify the image, then bootstrap"* && "$out" == *"could not read the server's age key"* ]] \
  && ok "a drill runs to the re-key, which needs the box" || bad "a drill runs to the re-key (rc $rc): $out"
[[ "$(git -C "$repo" rev-parse --abbrev-ref HEAD)" == "$branch" ]] && ok "a drill works on $branch" || bad "a drill works on $branch (on $(git -C "$repo" rev-parse --abbrev-ref HEAD))"
[[ "$(git -C "$repo" rev-parse main)" == "$main_before" && "$(git -C "$repo.origin.git" rev-parse main)" == "$main_before" ]] \
  && ok "a drill leaves main alone, here and on origin" || bad "a drill leaves main alone"
inv="$repo/ansible/inventory.yml"
python3 -I - "$inv" "$branch" <<'PY' && ok "the tracked inventory carries the drill settings" || bad "the tracked inventory carries the drill settings"
import sys, yaml
v = yaml.safe_load(open(sys.argv[1]))["all"]["children"]["servers"]["hosts"]["myserver"]
want = {"ansible_host": "192.0.2.20", "deploy_branch": sys.argv[2], "vps_drill_box": True,
        "backup_timers_enabled": False, "docker_firewall_block_egress": True,
        "notify_deadman_url": "", "notify_deadman_accept_none": True,
        "deploy_push_trigger": False, "log_export_s3_uri": "", "log_export_accept_none": True}
bad = {k: v.get(k) for k, w in want.items() if v.get(k) != w}
bad.update({k: v[k] for k in ("deploy_release_tree", "deploy_restricted_mode", "deploy_verify_signature") if v.get(k) is False})
sys.exit(1 if bad else 0)
PY
grep -q "^# A server repo's tracked inventory" "$inv" && grep -q "# The plays connect as admin" "$inv" \
  && ok "the inventory keeps its comments" || bad "the inventory keeps its comments"
hosts="$repo/ansible/hosts"
[[ "$(inv_host_var "$hosts" vps_drill_box)" == true && "$(inv_host_var "$hosts" deploy_branch)" == "$branch" \
   && -z "$(inv_host_var "$hosts" notify_deadman_url)" && "$(inv_host_var "$hosts" ansible_user)" == admin \
   && "$(inv_host_var "$hosts" deploy_push_trigger)" == false && -z "$(inv_host_var "$hosts" log_export_s3_uri)" \
   && "$(inv_host_var "$hosts" log_export_accept_none)" == true \
   && "$(inv_host_var "$hosts" deploy_release_tree)" != false ]] \
  && ok "ansible/hosts carries the drill settings and leaves the release tree on" || bad "ansible/hosts: $(cat "$hosts")"
grep -q '^mode=drill$' "$repo/.restore-decrypted" && grep -q "^branch=$branch\$" "$repo/.restore-decrypted" \
  && ok "the marker records the drill and its branch" || bad "the marker records the drill: $(cat "$repo/.restore-decrypted")"
grep -qx 'bootstrapped=192.0.2.20' "$repo/.restore-decrypted" \
  && ok "the marker records that this rebuild bootstrapped the box" || bad "the marker records the bootstrap: $(cat "$repo/.restore-decrypted")"
rc=0; out="$(restore "$repo" "$drill_scaffold" --real 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"part way through a --drill run"* ]] && ok "a clone part way through a drill refuses --real" || bad "a drill clone refuses --real (rc $rc): $out"
git -C "$repo" switch -q main
rc=0; out="$(restore "$repo" "$drill_scaffold" --drill 192.0.2.20)" || rc=$?
[[ "$(git -C "$repo" rev-parse --abbrev-ref HEAD)" == "$branch" && "$out" == *"already placed"* ]] \
  && ok "a re-run carries on, on the same drill branch" || bad "a re-run carries on on the drill branch (rc $rc): $out"
[[ $rc -ne 0 && "$out" == *"bootstrapped 192.0.2.20 earlier, but admin cannot sign in"*"fail2ban-client set sshd unbanip"* && "$out" != *"Bootstrap"*"would run bootstrap"* ]] \
  && ok "a re-run after bootstrap does not bootstrap again, and names the fail2ban wait-out when it cannot sign in" || bad "a re-run after bootstrap (rc $rc): $out"

# --- the new server's host key is recorded once, and a changed one is refused ---
known="$HOME/.ssh/known_hosts"
[[ ! -e "$known" ]] && ok "nothing is recorded for a server that presents no host key" || bad "known_hosts: $(cat "$known")"
for k in first second; do ssh-keygen -q -t ed25519 -N "" -C "$k" -f "$work/$k"; done
fp() { ssh-keygen -lf "$work/$1.pub" | cut -d' ' -f2; }
cp "$work/first.pub" "$work/host.pub"
rc=0; out="$(restore "$repo" "$drill_scaffold" --drill --dry-run 192.0.2.20)" || rc=$?
[[ "$out" == *"would record the SSH host key of 192.0.2.20"* && ! -e "$known" ]] && ok "a dry run records no host key" || bad "a dry run records no host key (rc $rc): $out"
for try in "on first contact" "presents the SSH host key that"; do
  rc=0; out="$(restore "$repo" "$drill_scaffold" --drill 192.0.2.20)" || rc=$?
  [[ "$out" == *"$try"*"$(fp first)"*"3/11 Verify"* && "$(cat "$known")" == "192.0.2.20 $(cut -d' ' -f1,2 "$work/first.pub")" ]] \
    && ok "the host key: $try" || bad "the host key, $try (rc $rc): $out"
done
cp "$work/second.pub" "$work/host.pub"
rc=0; out="$(restore "$repo" "$drill_scaffold" --drill 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"$(fp first)"*"now presents $(fp second)"*"ssh-keygen -R 192.0.2.20 -f $known"* && "$out" != *"3/11 Verify"* \
   && "$(cat "$known")" == "192.0.2.20 $(cut -d' ' -f1,2 "$work/first.pub")" ]] \
  && ok "a changed host key stops the run before the first play, and the recorded one stays" || bad "a changed host key (rc $rc): $out"
rm -f "$known" "$work/host.pub"

# --- a drill refuses a branch left from an earlier one -------------------------
repo2="$work/drill2"; new_repo "$repo2" "$drill_scaffold"
git -C "$repo2" push -q origin "main:refs/heads/$branch"
rc=0; out="$(restore "$repo2" "$drill_scaffold" --drill 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"already exists here or on origin"* ]] && ok "a drill refuses a drill branch that already exists" || bad "a drill refuses an existing branch (rc $rc): $out"

# --- a real rebuild, up to the re-key ------------------------------------------
repo="$work/real"; new_repo "$repo" "$here"
rc=0; out="$(restore "$repo" "$here" --real 192.0.2.20)" || rc=$?
[[ "$out" == *"3/11 Verify the image, then bootstrap"* && "$out" == *"could not read the server's age key"* ]] \
  && ok "a real rebuild runs to the re-key" || bad "a real rebuild runs to the re-key (rc $rc): $out"
[[ "$(git -C "$repo" rev-parse --abbrev-ref HEAD)" == main && -z "$(git -C "$repo" branch --list 'drill/*')" ]] \
  && ok "a real rebuild stays on main" || bad "a real rebuild stays on main"
[[ "$(inv_host_var "$repo/ansible/hosts" vps_drill_box)" == false ]] && ok "a real rebuild sets vps_drill_box=false explicitly" || bad "a real rebuild sets vps_drill_box=false"
python3 -I -c 'import sys, yaml
v = yaml.safe_load(open(sys.argv[1]))["all"]["children"]["servers"]["hosts"]["myserver"]
sys.exit(0 if v["ansible_host"] == "192.0.2.20" and "vps_drill_box" not in v and "deploy_branch" not in v else 1)' "$repo/ansible/inventory.yml" \
  && ok "a real rebuild records the new address and nothing else in the inventory" || bad "a real rebuild's inventory change"
grep -q '^mode=real$' "$repo/.restore-decrypted" && ok "the marker records the real rebuild" || bad "the marker records the real rebuild"
rc=0; out="$(restore "$repo" "$here" --drill 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"part way through a --real run"* ]] && ok "a clone part way through a real rebuild refuses --drill" || bad "a real clone refuses --drill (rc $rc): $out"

# --- a real rebuild refuses an inventory that is not on the release tree --------
repo="$work/checkout"; new_repo "$repo" "$here"
sed -i.bak 's/^\( *\)deploy_repo_url:/\1deploy_release_tree: false\n\1deploy_repo_url:/' "$repo/ansible/inventory.yml" && rm -f "$repo/ansible/inventory.yml.bak"
rc=0; out="$(restore "$repo" "$here" --real 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"turns the release tree off"* && "$out" != *"3/11 Verify the image, then bootstrap"* ]] \
  && ok "a rebuild refuses an inventory that is not on the release tree" || bad "a rebuild refuses a checkout inventory (rc $rc): $out"

# --- a private image with no registry login stops the run at preflight --------
# The check itself is tested in scripts/tests/test_check_registry_access.py;
# here a stand-in reports one private image without a login.
reg_scaffold="$work/scaffold-registry"
cp -R "$drill_scaffold" "$reg_scaffold"
cat > "$reg_scaffold/scripts/server/check-registry-access.py" <<'EOF'
import sys
print("FAIL\tghcr.io/test-org/app:1\tcannot be read without a login; args=" + " ".join(sys.argv[1:]))
sys.exit(1)
EOF
repo="$work/registry"; new_repo "$repo" "$reg_scaffold"
rc=0; out="$(restore "$repo" "$reg_scaffold" --drill 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"registry: ghcr.io/test-org/app:1 cannot be read without a login"* && "$out" != *"1/11 Recover"* ]] \
  && ok "a private image without a login stops a drill at preflight" || bad "a private image without a login (rc $rc): $out"
[[ "$out" != *"--no-decrypt"* ]] && ok "a real run tries the login" || bad "a real run tries the login"
rc=0; out="$(restore "$repo" "$reg_scaffold" --drill --dry-run 192.0.2.20)" || rc=$?
[[ "$out" == *"args=--no-decrypt ."* && "$out" == *"11/11 Verify"* ]] \
  && ok "a dry run reports the missing login without decrypting and carries on" || bad "a dry run and the registry check (rc $rc): $out"

# --- --scaffold: drill an unmerged scaffold commit -------------------------------
rc=0; out="$(restore "$work/registry" "$reg_scaffold" --real --scaffold abc1234 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"--scaffold is for a drill only"* ]] && ok "--scaffold is refused for a real rebuild" || bad "--scaffold with --real (rc $rc): $out"
rc=0; out="$(restore "$work/registry" "$reg_scaffold" --drill --scaffold 'main;x' 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"takes a commit id"* ]] && ok "--scaffold refuses anything but a commit id" || bad "--scaffold with a bad value (rc $rc): $out"
# A scaffold that is a real git checkout with an origin, with a pull
# request's commit on a branch and a stray commit on none.
src="$work/scaffold-git"
cp -R "$drill_scaffold" "$src"
git -C "$src" init -q -b main && git -C "$src" add -A && git -C "$src" -c commit.gpgsign=false -c user.email=t@example.org -c user.name=t commit -q -m base
git init -q --bare -b main "$src.origin.git" && git -C "$src" remote add origin "$src.origin.git" && git -C "$src" push -q origin main
git -C "$src" switch -q -c pr && echo "# the change under test" >> "$src/scripts/server/restore.sh" \
  && git -C "$src" -c commit.gpgsign=false -c user.email=t@example.org -c user.name=t commit -q -am "an unmerged change" && git -C "$src" push -q origin pr
pr_sha="$(git -C "$src" rev-parse pr)"
git -C "$src" switch -q main
repo="$work/scaffdrill"; new_repo "$repo" "$drill_scaffold"
rm "$repo/scaffold"; git -C "$work" clone -q "$src.origin.git" "$repo/scaffold"
git -C "$repo" add scaffold 2>/dev/null && git -C "$repo" commit -q -m "the scaffold as a checkout" && git -C "$repo" push -q origin main
git -C "$repo/scaffold" switch -q --detach
git -C "$repo/scaffold" -c commit.gpgsign=false -c user.email=t@example.org -c user.name=t commit -q --allow-empty -m stray
stray="$(git -C "$repo/scaffold" rev-parse HEAD)"; git -C "$repo/scaffold" switch -q --detach origin/main
rc=0; out="$(restore "$repo" "$repo/scaffold" --drill --scaffold "$stray" 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"is on no branch of the scaffold's origin"* ]] && ok "--scaffold refuses a commit the box could not fetch" || bad "--scaffold with a stray commit (rc $rc): $out"
rc=0; out="$(restore "$repo" "$repo/scaffold" --drill --scaffold "$pr_sha" 192.0.2.20)" || rc=$?
[[ "$out" == *"running that commit's restore.sh"* && "$(git -C "$repo/scaffold" rev-parse HEAD)" == "$pr_sha" ]] \
  && ok "--scaffold checks the commit out and runs its own restore.sh" || bad "--scaffold switch (rc $rc): $out"
[[ "$out" == *"3/11 Verify the image, then bootstrap"* && "$out" == *"could not read the server's age key"* ]] \
  && ok "a --scaffold drill runs on to the re-key" || bad "a --scaffold drill runs on (rc $rc): $out"
grep -q "^scaffold=$pr_sha\$" "$repo/.restore-decrypted" && ok "the marker records the scaffold under test" || bad "the marker records the scaffold: $(cat "$repo/.restore-decrypted")"
rc=0; out="$(restore "$repo" "$repo/scaffold" --drill --scaffold "${stray:0:12}" 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"began with --scaffold $pr_sha"* ]] && ok "a re-run cannot switch to another scaffold" || bad "a re-run with another scaffold (rc $rc): $out"

# --- --stop-before-deploy ------------------------------------------------------------
rc=0; out="$(cd "$work/plain" && SERVER_ROOT="$work/plain" bash "$drill_scaffold/scripts/server/restore.sh" --drill --dry-run --stop-before-deploy 192.0.2.20 2>&1)" || rc=$?
[[ "$out" == *"Stopped before the first deploy"* && "$out" != *"8/11 "* ]] \
  && ok "--stop-before-deploy stops before the first deploy" || bad "--stop-before-deploy (rc $rc): $out"

# --- a signing key outside deploy_allowed_signers is refused before anything runs
repo="$work/signer"; new_repo "$repo" "$here"
ssh-keygen -q -t ed25519 -N "" -C other -f "$work/other" >/dev/null
git -C "$repo" config user.signingkey "$work/other.pub"
rc=0; out="$(restore "$repo" "$here" --real 192.0.2.20)" || rc=$?
[[ $rc -ne 0 && "$out" == *"not in deploy_allowed_signers"* && "$out" != *"1/11 Recover"* ]] \
  && ok "a signing key the box would refuse stops the run at preflight" || bad "a signing key outside the allowed signers (rc $rc): $out"

python3 -IB "$here/scripts/tests/test_rebuild.py"
if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all restore mode checks passed"
