#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok() cannot fail, so A && ok || bad is if-then-else here
# Tests how the daily AIDE check waits for a pending re-baseline, against a real
# systemd: the CI runner, as root. The drop-ins and the re-baseline units are
# read from tasks/main.yml; AIDE itself is stood in for by two short scripts, and
# the times are shortened. It installs units and helpers, so run it only on a
# throwaway machine. Skips (exit 0) where there is no systemd or no root.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$(id -u)" -ne 0 ]]; then
  if command -v sudo >/dev/null && sudo -n true 2>/dev/null; then exec sudo bash "$0" "$@"; fi
  echo "test_aide_units: skipped (needs root)"; exit 0
fi
if [[ ! -d /run/systemd/system ]]; then echo "test_aide_units: skipped (no systemd)"; exit 0; fi
for f in /etc /usr/lib; do
  if [[ -e "$f/systemd/system/dailyaidecheck.service" ]]; then echo "test_aide_units: refused, AIDE is installed here"; exit 1; fi
done

U=/run/systemd/system T=/run/aide-units-test
pass=0; fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*"; journalctl -u dailyaidecheck.service -u aide-rebaseline.service -t aide-wait-for-rebaseline --since "@$began" --no-pager 2>/dev/null || true; }
units=(dailyaidecheck.service aide-rebaseline.service aide-rebaseline-after-apt.timer aide-rebaseline-after-deploy.timer)
quiet() {
  systemctl stop "${units[@]}" aide-test-lock.service >/dev/null 2>&1 || true
  systemctl reset-failed "${units[@]}" >/dev/null 2>&1 || true
}
clean() {
  quiet
  rm -rf "$T" "$U/dailyaidecheck.service.d"
  for u in "${units[@]}"; do rm -f "$U/$u"; done
  rm -f /usr/local/bin/aide-wait-for-rebaseline /usr/local/bin/aide-fail-on-change /usr/local/bin/aide-rebaseline
  systemctl daemon-reload
}
trap clean EXIT
mkdir -p "$T" "$U/dailyaidecheck.service.d"
install -m 0755 "$HERE/../../host-apply/files/vps-heavy-lock" /usr/local/sbin/vps-heavy-lock

# The units of the role, with short times.
python3 - "$HERE/../tasks/main.yml" "$U" <<'PY'
import os, re, sys
import yaml
tasks, out = yaml.safe_load(open(sys.argv[1])), sys.argv[2]
wanted = {}
for t in tasks:
    c = t.get("ansible.builtin.copy") or {}
    if "dailyaidecheck.service.d/" in str(c.get("dest")):
        wanted["dailyaidecheck.service.d/" + os.path.basename(c["dest"])] = c["content"]
    if t["name"] == "Install AIDE re-baseline service + debounce timer":
        wanted.update({i["name"]: i["content"] for i in t["loop"]})
assert len(wanted) == 6, sorted(wanted)
for name, text in wanted.items():
    text = re.sub(r"(?m)^(MemoryHigh|CPUQuota|Slice)=.*\n", "", text)
    assert "{{" not in text, name
    text = re.sub(r"OnActiveSec=\d+min", "OnActiveSec=3s", text).replace("AccuracySec=1min", "AccuracySec=100ms")
    with open(os.path.join(out, name), "w") as f:
        f.write(text)
PY
cat > "$U/dailyaidecheck.service" <<'EOF'
[Service]
Type=oneshot
ExecStart=/bin/bash /run/aide-units-test/check
EOF
# What the check finds: the baseline it reads, and who holds the lock.
cat > "$T/check" <<'EOF'
#!/bin/bash
echo "$(cat /run/aide-units-test/baseline) / $(/usr/local/sbin/vps-heavy-lock status)" > /run/aide-units-test/seen
EOF
cat > /usr/local/bin/aide-rebaseline <<'EOF'
#!/bin/bash
/usr/local/sbin/vps-heavy-lock status > /run/aide-units-test/renewal
sleep 4
echo renewed > /run/aide-units-test/baseline
EOF
chmod 0755 /usr/local/bin/aide-rebaseline
printf '#!/bin/sh\nexit 0\n' > /usr/local/bin/aide-fail-on-change; chmod 0755 /usr/local/bin/aide-fail-on-change

helper() { # helper SECONDS: the wait, with that limit
  grep -q '+ 1800 ))' "$HERE/aide-wait-for-rebaseline" && grep -q 'sleep 30$' "$HERE/aide-wait-for-rebaseline" || { echo "FAIL: the wait's times have moved"; exit 1; }
  sed -e "s/+ 1800 ))/+ $1 ))/" -e 's/sleep 30$/sleep 0.3/' "$HERE/aide-wait-for-rebaseline" > /usr/local/bin/aide-wait-for-rebaseline
  chmod 0755 /usr/local/bin/aide-wait-for-rebaseline
}
began="$(date +%s)"
fresh() { quiet; began="$(date +%s)"; rm -f "$T/seen" "$T/renewal"; echo old > "$T/baseline"; }
# The check, for up to 40 seconds.
check() {
  systemctl start --no-block dailyaidecheck.service
  for _ in $(seq 1 80); do [[ -s "$T/seen" ]] && break; sleep 0.5; done
  seen="$(cat "$T/seen" 2>/dev/null || echo "no check")"
}
mine="held by the daily AIDE check since "
systemctl daemon-reload

# A re-baseline that is due, or has begun, comes first, and the check then reads
# the new baseline while it holds the lock.
helper 30
for timer in aide-rebaseline-after-apt.timer aide-rebaseline-after-deploy.timer; do
  fresh; systemctl restart "$timer"; check
  [[ "$seen" == "renewed / $mine"* ]] && ok || bad "with $timer armed, the check read: $seen"
  [[ "$(cat "$T/renewal" 2>/dev/null)" == "held by the AIDE re-baseline since "* ]] && ok || bad "the re-baseline ran without the lock: $(cat "$T/renewal" 2>/dev/null)"
done
fresh; systemctl start --no-block aide-rebaseline.service; sleep 1; check
[[ "$seen" == "renewed / $mine"* ]] && ok || bad "with a re-baseline running, the check read: $seen"

# With nothing pending it starts at once.
fresh; before=$SECONDS; check
[[ "$seen" == "old / $mine"* && $((SECONDS - before)) -lt 8 ]] && ok || bad "with nothing pending, the check read: $seen"

# The wait has an end, and the check runs after it.
helper 2
fresh; systemctl start aide-rebaseline-after-apt.timer; check
[[ "$seen" == "old / $mine"* ]] && ok || bad "after the longest wait, the check read: $seen"

# A re-baseline that has the lock by then still comes first.
fresh; systemctl start --no-block aide-rebaseline.service; sleep 1; check
[[ "$seen" == "renewed / $mine"* ]] && ok || bad "after the longest wait, with a re-baseline running, the check read: $seen"

# A wait or a lock that breaks never skips the check.
for broken in 'exit 1' 'kill -9 $$'; do
  printf '#!/bin/bash\n%s\n' "$broken" > /usr/local/bin/aide-wait-for-rebaseline
  fresh; check
  [[ "$seen" == "old / $mine"* ]] && ok || bad "with a wait that ends with '$broken': $seen"
done
rm -f /usr/local/bin/aide-wait-for-rebaseline
fresh; check
[[ "$seen" == "old / $mine"* ]] && ok || bad "without the wait's helper: $seen"
helper 2
cp /usr/local/sbin/vps-heavy-lock "$T/lock"
# shellcheck disable=SC2016
printf '#!/bin/bash\n[[ "$1" != hold-for ]] || exit 1\necho free\n' > /usr/local/sbin/vps-heavy-lock
fresh; check
[[ "$seen" == "old / free" ]] && ok || bad "with a lock that cannot be taken: $seen"
install -m 0755 "$T/lock" /usr/local/sbin/vps-heavy-lock

# A wait that outlasts the start limit fails the unit, which alerts.
printf '#!/bin/bash\nsleep 60\n' > /usr/local/bin/aide-wait-for-rebaseline; chmod 0755 /usr/local/bin/aide-wait-for-rebaseline
printf '[Service]\nTimeoutStartSec=2s\n' > "$U/dailyaidecheck.service.d/zz-test.conf"; systemctl daemon-reload
fresh; rc=0; systemctl start dailyaidecheck.service 2>/dev/null || rc=$?
[[ $rc -ne 0 && "$(systemctl show -p Result --value dailyaidecheck.service)" == timeout ]] && ok || bad "a wait past the start limit gave $(systemctl show -p Result --value dailyaidecheck.service) (rc $rc)"

echo "AIDE unit tests: $pass passed, $fail failed"
[[ $fail -eq 0 ]]
