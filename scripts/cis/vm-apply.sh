#!/usr/bin/env bash
# vm-apply.sh: runs as root inside the `make cis-scan` VM (scripts/cis/cis-scan.sh).
#
#   vm-apply.sh toolchain   install the Ansible the servers use, from the same
#                           checksum-pinned files as the host-apply role
#   vm-apply.sh play NAME [ARGS...]
#                           run ansible/NAME.yml against this VM with -c local
#   vm-apply.sh scan        run ansible/audit-openscap.yml (the pinned content)
#
# The scaffold is unpacked at /root/vps-base-template and the throwaway variables are
# at /root/cis-scan-vars.yml. No production inventory, secret or endpoint is
# used: notify, the deadman and log export are declared absent.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8
SRC=/root/vps-base-template
VENV=/opt/cis-scan-ansible
INV=/root/cis-scan-inventory.ini

toolchain() {
  apt-get update -qq
  apt-get install -y -qq python3-venv python3-jinja2 python3-yaml python3-cryptography \
    python3-packaging python3-resolvelib curl >/dev/null
  # The pins the servers use (roles/host-apply/defaults/main.yml).
  local pins
  pins=$(python3 -I - "$SRC/ansible/roles/host-apply/defaults/main.yml" <<'PY'
import sys, yaml
d = yaml.safe_load(open(sys.argv[1]))
v = d["host_apply_ansible_core_version"]
print("whl", f"https://files.pythonhosted.org/packages/py3/a/ansible-core/ansible_core-{v}-py3-none-any.whl",
      d["host_apply_ansible_core_wheel_sha256"], f"ansible_core-{v}-py3-none-any.whl")
base = d["host_apply_galaxy_artifacts"]
for c in d["host_apply_collections"]:
    f = c["name"].replace(".", "-") + "-" + c["version"] + ".tar.gz"
    print("col", f"{base}/{f}", c["sha256"], f)
PY
)
  rm -rf "$VENV"; python3 -m venv --system-site-packages "$VENV"; mkdir -p "$VENV/dl"
  while read -r kind url sum file; do
    curl -fsSL --proto '=https' -o "$VENV/dl/$file" "$url"
    echo "$sum  $VENV/dl/$file" | sha256sum -c --quiet -
    if [[ $kind == whl ]]; then
      "$VENV/bin/pip" install -q --no-index --no-deps --ignore-installed --disable-pip-version-check "$VENV/dl/$file"
    else
      ANSIBLE_HOME="$VENV/.ansible" "$VENV/bin/ansible-galaxy" collection install --no-deps --offline \
        -p "$VENV/collections" "$VENV/dl/$file" >/dev/null
    fi
  done <<<"$pins"
  printf '[servers]\ncis-scan ansible_connection=local ansible_python_interpreter=/usr/bin/python3\n' > "$INV"
  "$VENV/bin/ansible-playbook" --version | head -1
}

run() {
  cd "$SRC/ansible"
  ANSIBLE_CONFIG="$SRC/ansible/ansible.cfg" ANSIBLE_ROLES_PATH="$SRC/ansible/roles" \
  ANSIBLE_COLLECTIONS_PATH="$VENV/collections" ANSIBLE_HOME="$VENV/.ansible" \
  ANSIBLE_NOCOLOR=1 ANSIBLE_DEPRECATION_WARNINGS=False ANSIBLE_HOST_KEY_CHECKING=False \
    "$VENV/bin/ansible-playbook" -i "$INV" "$@" -e @/root/cis-scan-vars.yml
}

case "${1:-}" in
  toolchain) toolchain ;;
  play) name=$2; shift 2; run "$name.yml" -e ansible_user=root "$@" ;;
  scan)
    rm -rf "$SRC/reports"
    run audit-openscap.yml
    d=$(find "$SRC/reports" -maxdepth 1 -type d -name "openscap-*" | head -1)
    install -m 0644 -o lima "$d/results.xml" "$d/report.html" "$SRC/reports/openscap-source.json" /home/lima/
    ;;
  *) echo "usage: vm-apply.sh toolchain | play NAME | scan" >&2; exit 2 ;;
esac
