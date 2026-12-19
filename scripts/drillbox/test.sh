#!/usr/bin/env bash
# drillbox test and drillbox sweep (docs/maintainers/drill-boxes.md, "Running
# tests on a box"). Run through the drillbox wrapper:
#
#   drillbox test REPO [--ref REF] [--type cpx22] [--location hel1] [--max-minutes 60]
#                      [--need docker,go,node,python] [--results DIR] -- COMMAND...
#   drillbox sweep [--dry-run]
#
# test makes a disposable Hetzner box (the drill tooling, the same token and
# the same labels), sends REPO's working tree to it, runs COMMAND there and
# brings back the output, the exit status and a results directory. The box is
# deleted whatever happens: success, failure, Ctrl-C, a timeout or a dropped
# connection. COMMAND finds its results directory in DRILLBOX_RESULTS.
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DRILLBOX="$HERE/drillbox"
say() { printf '%s drillbox test: %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die() { printf 'drillbox: %s\n' "$*" >&2; exit 2; }

# Test boxes are drill boxes whose run name starts with t-.
sweep() {
  local dry=0
  if [[ ${1:-} == --dry-run ]]; then dry=1; shift; fi
  if (($#)); then die "unknown option $1"; fi
  local runs
  runs=$("$DRILLBOX" list --json | python3 -I -c '
import json, sys
for e in json.load(sys.stdin):
    if e["run"].startswith("t-") and e["expired"]:
        print(e["run"])') || die "could not list the drill boxes"
  if [[ -z $runs ]]; then echo "sweep: no expired test boxes." >&2; return 0; fi
  local r rc=0
  for r in $runs; do
    if ((dry)); then echo "sweep: would delete $r" >&2
    else echo "sweep: deleting $r" >&2; "$DRILLBOX" down --name "$r" >/dev/null || rc=1; fi
  done
  return $rc
}

if [[ ${1:-} == sweep ]]; then shift; sweep "$@"; exit $?; fi
[[ ${1:-} == test ]] && shift

# ---- arguments -------------------------------------------------------------
repo="" ref="" type="cpx22" location="" cap=60 need="" results="" cmd=()
while (($#)); do
  case $1 in
    --) shift; cmd=("$@"); break ;;
    --ref) ref=${2:?--ref needs a value}; shift 2 ;;
    --type) type=${2:?}; shift 2 ;;
    --location) location=${2:?}; shift 2 ;;
    --max-minutes) cap=${2:?}; shift 2 ;;
    --need) need=${2:?}; shift 2 ;;
    --results) results=${2:?}; shift 2 ;;
    -h|--help) sed -n '2,15p' "${BASH_SOURCE[0]}"; exit 0 ;;
    -*) die "unknown option $1" ;;
    *) [[ -z $repo ]] || die "unexpected argument $1 (put the command after --)"; repo=$1; shift ;;
  esac
done
[[ -n $repo && ${#cmd[@]} -gt 0 ]] || die "usage: drillbox test REPO [--ref REF] -- COMMAND..."
{ [[ $cap =~ ^[0-9]+$ ]] && ((cap >= 10 && cap <= 720)); } || die "--max-minutes must be 10 to 720"
repo=$(cd "$repo" 2>/dev/null && pwd) || die "no such directory"
git -C "$repo" rev-parse --show-toplevel >/dev/null 2>&1 || die "$repo is not a git repository"
repo=$(git -C "$repo" rev-parse --show-toplevel)
for t in rsync ssh python3 git; do command -v "$t" >/dev/null || die "needs $t"; done

# Prepare a requested commit before touching any boxes. A branch can move
# during setup, so take the archive and the tool list from the same commit.
stage=$(mktemp -d) || exit 2
trap 'rm -rf "$stage"' EXIT
src=$repo
if [[ -n $ref ]]; then
  commit=$(git -C "$repo" rev-parse --verify -q --end-of-options "$ref^{commit}") || { say "no such ref $ref"; exit 2; }
  src=$stage/tree
  mkdir "$src" || exit 2
  git -C "$repo" archive "$commit" | tar -x -C "$src" || exit 2
  git -C "$repo" ls-tree -r -z --name-only "$commit" >"$stage/all" || exit 2
fi

# ---- what to install -------------------------------------------------------
if [[ -z $need ]]; then
  if [[ -n $ref ]]; then
    LC_ALL=C tr '\0' '\n' <"$stage/all" >"$stage/paths" || exit 2
  else
    git -C "$repo" ls-files -co --exclude-standard >"$stage/paths" || exit 2
  fi
  need=""
  grep -qE '(^|/)go\.mod$' "$stage/paths" && need="go"
  grep -qE '(^|/)(requirements[^/]*\.txt|pyproject\.toml)$|^molecule/' "$stage/paths" && need="${need:+$need,}python"
  grep -qE '(^|/)package\.json$|\.m?js$' "$stage/paths" && need="${need:+$need,}node"
  if grep -qE '(^|/)(docker-compose[^/]*\.ya?ml|compose\.ya?ml)$|^molecule/|^docker/' "$stage/paths" \
    || [[ " ${cmd[*]} " == *docker* || " ${cmd[*]} " == *molecule* ]]; then need="${need:+$need,}docker"; fi
fi
say "installing: ${need:-nothing}"

# ---- the box, and its removal ---------------------------------------------
run="t-$(date +%m%d%H%M%S)-$((RANDOM % 9000 + 1000))"
t0=$SECONDS; downed=0
results=${results:-${XDG_STATE_HOME:-$HOME/.local/state}/backbar/drillbox-results/$run}
mkdir -p "$results" && chmod 0700 "$results" || exit 2
rc=1; cost=""
# shellcheck disable=SC2329  # the traps below call it
teardown() {
  ((downed)) && return; downed=1
  pkill -P $$ 2>/dev/null || true   # the running command's connection and its tee
  [[ -n $stage ]] && rm -rf "$stage"
  local sig=$1
  say "deleting the box $run"
  local tries=0
  until "$DRILLBOX" down --name "$run" >/dev/null 2>"$results/down.err"; do
    tries=$((tries + 1)); ((tries >= 4)) && { say "COULD NOT DELETE $run: run 'drillbox down --name $run' (the reaper deletes it at its expiry)"; break; }
    sleep 5
  done
  if ((tries < 4)); then
    cost=$("$DRILLBOX" spend --json 2>/dev/null | RUN=$run python3 -I -c '
import json, os, sys
for b in json.load(sys.stdin).get("boxes", []):
    if b["run"] == os.environ["RUN"]:
        print("US$%.2f (%s, %d started hour, at US$%.3f an hour)" % (b["cost_usd"], b["type"], b["hours"], b["hourly_usd"]))') || cost=""
  fi
  [[ -n $sig ]] && rc=$((128 + sig))
  say "cost: ${cost:-unknown (see 'drillbox spend')}; box lived $((SECONDS - t0))s"
  say "exit status $rc; results in $results"
  exit "$rc"
}
trap 'teardown 2' INT
trap 'teardown 15' TERM
trap 'teardown 1' HUP
trap 'teardown ""' EXIT

sweep >&2 || true   # strays from earlier runs

say "making a $type box $run (cap ${cap} minutes)"
loc=(); [[ -n $location ]] && loc=(--location "$location")
boxjson=$("$DRILLBOX" up --name "$run" --type "$type" ${loc[@]+"${loc[@]}"} --ttl "${cap}m" --max-servers 5) || { rc=1; exit 1; }
ssh_cfg=$(python3 -I -c 'import json,sys; print(json.load(sys.stdin)["ssh_config"])' <<<"$boxjson")
host=drill-$run
rsh=(ssh -F "$ssh_cfg")
t_up=$((SECONDS - t0)); say "box up and answering SSH after ${t_up}s"

# ---- the files to send -----------------------------------------------------
if [[ -z $ref ]]; then
  { git -C "$repo" ls-files -z --cached --recurse-submodules &&
    git -C "$repo" ls-files -z --others --exclude-standard; } | sort -zu >"$stage/all" || { rc=2; exit 2; }
fi
python3 -I "$HERE/test-filter.py" "$src" <"$stage/all" >"$stage/send" 2>"$stage/refused" || {
  cat "$stage/refused" >&2
  rc=2; exit 2
}
if [[ -s $stage/refused ]]; then
  say "not sending $(wc -l <"$stage/refused" | tr -d ' ') secret-looking file(s):"
  sed 's/^/    /' "$stage/refused" >&2
fi
say "sending $(tr -cd '\0' <"$stage/send" | wc -c | tr -d ' ') files"

# ---- set up the box, and send the tree, at the same time -------------------
cat >"$stage/setup.sh" <<SETUP
set -eu
export DEBIAN_FRONTEND=noninteractive
cloud-init status --wait >/dev/null 2>&1 || true
need=",$need,"
pk="rsync git curl ca-certificates"
case \$need in *,docker,*) pk="\$pk docker.io";; esac
case \$need in *,go,*) pk="\$pk gcc libc6-dev make";; esac
case \$need in *,node,*) pk="\$pk nodejs";; esac
case \$need in *,python,*) pk="\$pk python3-venv python3-pip";; esac
apt-get update -qq
apt-get install -y -qq --no-install-recommends \$pk >/dev/null
case \$need in *,go,*)
  v=\$(curl -fsSL 'https://go.dev/VERSION?m=text' | head -1)
  curl -fsSL "https://go.dev/dl/\$v.linux-amd64.tar.gz" | tar -C /usr/local -xz;;
esac
case \$need in *,python,*) python3 -m venv /opt/venv; /opt/venv/bin/pip install -q --upgrade pip;; esac
# A test run can use more memory than the 4 GB box has; swap keeps the kernel
# from killing it.
if ! swapon --show | grep -q .; then
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile || true
fi
install -d /root/work /root/results
echo ready
SETUP
t1=$SECONDS
"${rsh[@]}" "$host" 'bash -s' <"$stage/setup.sh" >"$stage/setup.out" 2>&1 &
setup_pid=$!
sync_rc=0
rsync -a --from0 --files-from="$stage/send" -e "ssh -F $ssh_cfg" "$src/" "$host:/root/work/" 2>"$stage/rsync.err" || sync_rc=$?
if ((sync_rc == 127 || sync_rc == 12)); then
  # rsync is installed by the setup job: wait for it, then send again.
  wait "$setup_pid"; setup_rc=$?; setup_pid=""
  rsync -a --from0 --files-from="$stage/send" -e "ssh -F $ssh_cfg" "$src/" "$host:/root/work/" 2>"$stage/rsync.err"; sync_rc=$?
fi
[[ -n ${setup_pid:-} ]] && { wait "$setup_pid"; setup_rc=$?; }
if ((setup_rc != 0)) || ((sync_rc != 0)); then
  say "setting up the box failed (setup $setup_rc, send $sync_rc)"; tail -20 "$stage/setup.out" "$stage/rsync.err" >&2
  rc=1; exit 1
fi
"${rsh[@]}" "$host" 'cd /root/work && git init -q && git add -A >/dev/null 2>&1 && git -c user.name=drillbox -c user.email=drillbox@localhost commit -qm "tree sent by drillbox test" >/dev/null 2>&1 || true'
t_setup=$((SECONDS - t1)); say "box ready after ${t_setup}s (install and send)"

# ---- run the command -------------------------------------------------------
if ((${#cmd[@]} == 1)); then usercmd=${cmd[0]}; else usercmd=$(printf '%q ' "${cmd[@]}"); fi
left=$((cap * 60 - (SECONDS - t0) - 240))
((left < 120)) && left=120
remote=$(cat <<R
export PATH=/opt/venv/bin:/usr/local/go/bin:\$PATH HOME=/root DRILLBOX_RESULTS=/root/results DRILLBOX=1 CI=1 GOFLAGS=-buildvcs=false
cd /root/work
setsid -w bash -c 'echo \$\$ >/root/cmd.sid; exec timeout -k 20 ${left}s bash -c "\$1"' _ $(printf '%q' "$usercmd")
s=\$?
# A background process the command left would hold the connection open.
pkill -KILL -s "\$(cat /root/cmd.sid)" 2>/dev/null || true
echo \$s >/root/results/exit_code
exit \$s
R
)
say "running: $usercmd (limit ${left}s)"
t2=$SECONDS
# In the background and waited for, so that a signal reaches the trap at once
# (a shell holds a trap back while a foreground command runs).
{ "${rsh[@]}" "$host" "$remote" 2>&1; echo "$?" >"$results/.rc"; } | tee "$results/output.log" &
wait $!
rc=$(cat "$results/.rc" 2>/dev/null || echo 255); rm -f "$results/.rc"
t_run=$((SECONDS - t2))
((rc == 124)) && say "the command hit the time limit and was stopped"
((rc == 255)) && say "the connection dropped"

# ---- bring the results back ------------------------------------------------
rsync -a -e "ssh -F $ssh_cfg" "$host:/root/results/" "$results/" >/dev/null 2>&1 || say "could not copy the results directory back"
echo "$rc" >"$results/exit_code"
say "setup ${t_setup}s (box ${t_up}s), command ${t_run}s, total $((SECONDS - t0))s"
exit "$rc"
