#!/usr/bin/env bash
# shellcheck disable=SC2029  # commands are built here to run on the box
# lib.sh: reach a drill box described by a box.json (what `drillbox up`
# prints). Sourced by build.sh, drill-rebuild.sh, the containment suite and
# the security lab. Each function prints its reason on stderr and returns
# non-zero on failure.
#
# Every connection goes through the run's own ssh_config (its key, its
# known_hosts, HostKeyAlias drill-RUN) and one shared connection per account
# (ControlMaster), so that a session the old host key authenticated can
# fetch the new host keys image verification makes.

# box_load FILE reads a box.json into BOX_* variables.
box_load() {
  local file=$1 vars
  [[ -f $file ]] || { echo "box_load: no box description at $file" >&2; return 1; }
  vars=$(python3 -I - "$file" <<'PY'
import json, shlex, sys
b = json.load(open(sys.argv[1]))
for k in ("run", "ipv4", "ssh_host", "ssh_config", "key_path", "known_hosts", "ssh_port", "type", "location",
          "expires_at", "reboot_command", "extra_users", "skip_image_verify"):
    print(f"BOX_{k.upper()}={shlex.quote(str(b.get(k, '')))}")
PY
) || { echo "box_load: $file is not a box description" >&2; return 1; }
  eval "$vars"
  BOX_DIR=$(dirname "$BOX_SSH_CONFIG")
  # root until bootstrap has made admin, admin (with sudo) afterwards.
  BOX_AS=${BOX_AS:-root}
  export BOX_RUN BOX_IPV4 BOX_SSH_HOST BOX_SSH_CONFIG BOX_KEY_PATH BOX_KNOWN_HOSTS BOX_SSH_PORT BOX_DIR BOX_AS
}

# A build needs the run's SSH configuration and its administrator's
# public key before it can write the inventory.
box_admin_public_key() {
  local key
  [[ -f $BOX_SSH_CONFIG && -r $BOX_SSH_CONFIG && -s $BOX_SSH_CONFIG ]] || {
    echo "box_admin_public_key: cannot read a non-empty SSH configuration at $BOX_SSH_CONFIG" >&2
    return 1
  }
  [[ -n $BOX_KEY_PATH && -f $BOX_KEY_PATH.pub ]] || {
    echo "box_admin_public_key: no public key at $BOX_KEY_PATH.pub" >&2
    return 1
  }
  key=$(cat -- "$BOX_KEY_PATH.pub") || return 1
  [[ $key == *[![:space:]]* ]] || {
    echo "box_admin_public_key: $BOX_KEY_PATH.pub is empty" >&2
    return 1
  }
  printf '%s\n' "$key"
}

# box_ssh_opts prints, one per line, the ssh options for the current account.
box_ssh_opts() {
  printf '%s\n' -F "$BOX_SSH_CONFIG" -l "$BOX_AS" -o ControlMaster=auto \
    -o "ControlPath=$BOX_DIR/cm-%r" -o ControlPersist=15m
}

# box_ssh ARGS... runs ssh to the box as BOX_AS.
box_ssh() {
  local opts=()
  while IFS= read -r o; do opts+=("$o"); done < <(box_ssh_opts)
  ssh "${opts[@]}" "$BOX_SSH_HOST" "$@"
}

# box_root CMD runs CMD as root on the box (directly as root, or through
# admin's sudo); stdin passes through.
box_root() {
  if [[ $BOX_AS == root ]]; then
    box_ssh "bash -c $(printf '%q' "$1")"
  else
    box_ssh "sudo -n bash -c $(printf '%q' "$1")"
  fi
}

# box_close drops the shared connections, so the next one authenticates the
# host key afresh.
box_close() {
  local u
  for u in root admin; do
    ssh -F "$BOX_SSH_CONFIG" -o "ControlPath=$BOX_DIR/cm-%r" -l "$u" -O exit "$BOX_SSH_HOST" >/dev/null 2>&1 || true
  done
}

# box_put SRC DEST copies a local file to DEST on the box, as root, mode 0600.
box_put() {
  box_root "install -m 0600 /dev/stdin $(printf '%q' "$2")" <"$1"
}

# box_job NAME LOG CMD runs CMD as root on the box, detached from the SSH
# session (systemd-run), so that a dropped connection does not stop it. It
# waits for the job, appends the job's output to LOG here, and returns the
# job's exit status.
box_job() {
  local name=$1 log=$2 cmd=$3 rc="" i=0
  box_root "rm -f /root/drill/$name.rc /root/drill/$name.log; install -d -m 0700 /root/drill
    systemd-run --quiet --collect --unit=drill-$name-\$(date +%s) -- bash -c $(printf '%q' "($cmd) >/root/drill/$name.log 2>&1; echo \$? >/root/drill/$name.rc")" \
    || { echo "box_job: could not start $name on the box" >&2; return 2; }
  while :; do
    sleep 15
    i=$((i + 1))
    rc=$(box_root "cat /root/drill/$name.rc 2>/dev/null || true" 2>/dev/null | tr -d '\r\n' || true)
    [[ -n $rc ]] && break
    (( i % 20 == 0 )) && printf '%s drillbox: %s is still running (%d min)\n' "$(date +%H:%M:%S)" "$name" $((i / 4)) >&2
  done
  box_root "cat /root/drill/$name.log" >>"$log" 2>&1 || true
  return "$rc"
}

# box_wait_ssh [SECONDS] waits until the box answers SSH as BOX_AS. It is the
# first contact with a new box, so it alone records the box's host key: the run's
# ssh_config does not accept a new key by itself, as an operator's does not.
box_wait_ssh() {
  local limit=${1:-600} start=$SECONDS first=()
  [[ -s $BOX_KNOWN_HOSTS ]] || first=(-o StrictHostKeyChecking=accept-new)
  box_close
  until box_ssh ${first[@]+"${first[@]}"} true >/dev/null 2>&1; do
    (( SECONDS - start > limit )) && { echo "box_wait_ssh: no SSH as $BOX_AS after ${limit}s" >&2; return 1; }
    sleep 10
  done
}

# box_reboot reboots the box and waits for it to answer again. A box.json
# may name a command, run here, that reboots the box instead (a Lima VM,
# which stops rather than restarts when its guest reboots).
box_reboot() {
  if [[ -n ${BOX_REBOOT_COMMAND:-} ]]; then
    box_close
    bash -c "$BOX_REBOOT_COMMAND" >/dev/null 2>&1 || { echo "box_reboot: $BOX_REBOOT_COMMAND failed" >&2; return 1; }
    box_wait_ssh 900
    return
  fi
  box_root 'systemctl reboot' >/dev/null 2>&1 || true
  box_close
  sleep 20
  box_wait_ssh 900
}

# box_pin_new_host_keys FILE writes the host keys listed in FILE (on the box,
# read over the current authenticated session) into the run's known_hosts,
# replacing the old keys.
box_pin_new_host_keys() {
  local keys
  keys=$(box_root "cat $(printf '%q' "$1")") || { echo "box_pin_new_host_keys: could not read $1" >&2; return 1; }
  [[ -n $keys ]] || { echo "box_pin_new_host_keys: $1 is empty" >&2; return 1; }
  awk -v h="$BOX_SSH_HOST" 'NF >= 2 { print h, $1, $2 }' <<<"$keys" >"$BOX_KNOWN_HOSTS.new" || return 1
  chmod 0600 "$BOX_KNOWN_HOSTS.new" && mv "$BOX_KNOWN_HOSTS.new" "$BOX_KNOWN_HOSTS"
}
