#!/usr/bin/env python3
"""test_trim.py: the trim's stored manifests, its settings and vps-trim's logic.

    python3 scripts/trim/test_trim.py

- Each stored manifest matches its line in the stored SHA256SUMS and the
  checksum in the role defaults; where gpg is available, SHA256SUMS carries a
  good signature from Canonical's UEC Image Automatic Signing Key.
- The toolbox, the fixed keeps and the role packages are never on the list,
  and neither is anything they depend on.
- vps-trim's closure follows alternatives and virtual packages.
"""
import hashlib
import importlib.machinery
import importlib.util
import pathlib
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
ROLE = ROOT / "ansible" / "roles" / "trim"
MAN = ROLE / "files" / "manifests"
FPR = "D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81"
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
sums = {}
for line in (MAN / "SHA256SUMS").read_text().splitlines():
    h, name = line.split(maxsplit=1)
    sums[name.lstrip("*")] = h
for arch, m in defaults["trim_manifests"].items():
    data = (MAN / m["file"]).read_bytes()
    h = hashlib.sha256(data).hexdigest()
    check(h == m["sha256"], f"{m['file']}: sha256 {h} is not the one in defaults ({m['sha256']})")
    check(sums.get(m["file"]) == h, f"{m['file']}: not the file SHA256SUMS lists")
    check(len(data.splitlines()) > 200, f"{m['file']}: too short to be a minimal image manifest")

if shutil.which("gpg"):
    with tempfile.TemporaryDirectory() as g:
        subprocess.run(["gpg", "--homedir", g, "--batch", "--quiet", "--import", str(MAN / "ubuntu-cloudimg-signing-key.asc")],
                       check=True, capture_output=True)
        out = subprocess.run(["gpg", "--homedir", g, "--batch", "--status-fd", "1", "--verify",
                              str(MAN / "SHA256SUMS.gpg"), str(MAN / "SHA256SUMS")], capture_output=True, text=True).stdout
        check(f"VALIDSIG {FPR} " in out, "SHA256SUMS.gpg is not a good signature by the UEC Image Automatic Signing Key")
else:
    print("test_trim: gpg not found; signature not checked here")

# Settings that must hold whatever else changes.
for p in ("curl", "bind9-dnsutils", "lsof", "strace", "iproute2", "less", "vim-tiny"):
    check(p in defaults["trim_toolbox"], f"the toolbox has lost {p}")
for p in ("needrestart", "ubuntu-pro-client", "sudo", "openssh-server"):
    check(p in defaults["trim_fixed_keep"], f"{p} must stay in trim_fixed_keep")
check(defaults["trim_apply"] is False, "trim_apply must default to false (report only)")
overlap = set(defaults["trim_also_remove"]) & (set(defaults["trim_toolbox"]) | set(defaults["trim_fixed_keep"]))
check(not overlap, f"also_remove names kept packages: {sorted(overlap)}")

# vps-trim's own logic, against a made-up dpkg database.
sys.dont_write_bytecode = True  # no __pycache__ beside the role's files
loader = importlib.machinery.SourceFileLoader("vps_trim", str(ROLE / "files" / "vps-trim"))
spec = importlib.util.spec_from_loader("vps_trim", loader)
vt = importlib.util.module_from_spec(spec)
loader.exec_module(vt)


def pkg(deps="", provides=(), prio="optional", recs=""):
    return {"priority": prio, "size": 1, "deps": deps, "recs": recs, "provides": list(provides)}


pkgs = {
    "docker-ce": pkg("containerd.io (>= 1.6), iptables, libc6"),
    "containerd.io": pkg("libc6"),
    "iptables": pkg("libxtables12 | libxtables-alt, netbase"),
    "libxtables12": pkg(),
    "libxtables-alt": pkg(),
    "netbase": pkg(),
    "libc6": pkg(prio="required"),
    "cron": pkg("cron-daemon-common"),
    "cron-daemon-common": pkg(),
    "unattended-upgrades": pkg("python3, mail-transport-agent"),
    "python3": pkg(),
    "postfix": pkg(provides=["mail-transport-agent"]),
    "snapd": pkg(),
    "tcpdump": pkg("libpcap0.8t64"),
    "linux-virtual": pkg("linux-image-virtual", recs="ubuntu-kernel-accessories", prio="optional"),
    "linux-image-virtual": pkg(),
    "ubuntu-kernel-accessories": pkg(recs="bpftrace"),
    "bpftrace": pkg(),
    "fail2ban": pkg("python3", recs="python3-pyinotify"),
    "python3-pyinotify": pkg(),
    "libpcap0.8t64": pkg(),
}
c = vt.closure({"docker-ce", "unattended-upgrades"}, pkgs)
for p in ("docker-ce", "containerd.io", "iptables", "libxtables12", "libxtables-alt", "netbase", "libc6", "python3", "postfix"):
    check(p in c, f"closure misses {p}")
for p in ("snapd", "tcpdump", "libpcap0.8t64", "cron"):
    check(p not in c, f"closure wrongly includes {p}")
c2 = vt.closure({"linux-virtual"}, pkgs, recommends=False)
check(c2 == {"linux-virtual", "linux-image-virtual"}, f"boot closure without recommends is {sorted(c2)}")
check("python3-pyinotify" in vt.closure({"fail2ban"}, pkgs), "a role package's recommends are not protected")
f = vt.forced_out({"snapd"}, {**pkgs, "ubuntu-cloud-minimal": pkg("snapd, netbase"), "lxd-agent-loader": pkg(),
                                "tool": pkg("snapd | netbase")})
check(f == {"snapd", "ubuntu-cloud-minimal"}, f"forced_out is {sorted(f)}; an alternative that stays must keep its package")
for p in ("linux-image-6.8.0-155-generic", "linux-virtual", "linux-modules-extra-6.8.0-155-generic", "grub-efi-amd64-signed",
          "shim-signed", "initramfs-tools", "cryptsetup-initramfs", "e2fsprogs", "amd64-microcode"):
    check(vt.BOOT.match(p), f"BOOT does not protect {p}")
for p in ("linux-tools-common", "linux-headers-6.8.0-147", "snapd", "tcpdump"):
    check(not vt.BOOT.match(p), f"BOOT wrongly protects {p}")

# Firmware on a virtual machine: not protected there, protected on bare metal
# and whenever detection fails.
class P:
    def __init__(self, rc, out):
        self.returncode, self.stdout = rc, out


check(vt.detect_virt(lambda c: P(0, "kvm\n")) == ("vm", "kvm"), "systemd-detect-virt naming kvm is a virtual machine")
check(vt.detect_virt(lambda c: P(1, "none\n")) == ("none", "none"), "systemd-detect-virt saying none is bare metal")
check(vt.detect_virt(lambda c: P(1, "")) == ("unknown", ""), "an empty answer is unknown")
check(vt.detect_virt(lambda c: P(0, "none\n"))[0] == "unknown", "exit 0 with none is unknown, not a virtual machine")


def missing(c):
    raise FileNotFoundError(c[0])


check(vt.detect_virt(missing)[0] == "unknown", "a missing systemd-detect-virt is unknown")
for name in ("linux-firmware", "linux-firmware-intel-wireless", "linux-firmware-nvidia-graphics"):
    check(vt.boot_protected(name, False), f"{name} must be protected on bare metal or when unknown")
    check(not vt.boot_protected(name, True), f"{name} must not be protected on a virtual machine")
for name in ("linux-image-6.8.0-155-generic", "linux-modules-6.8.0-155-generic", "amd64-microcode", "grub-efi-amd64-signed"):
    check(vt.boot_protected(name, True), f"{name} must stay protected on a virtual machine")
fw = {**pkgs, "linux-firmware": pkg("linux-firmware-misc"), "linux-firmware-misc": pkg(),
      "linux-image-generic": pkg("linux-firmware, linux-image-virtual")}
kept = vt.closure({"linux-image-generic"}, fw, recommends=False)
check({"linux-firmware", "linux-firmware-misc"} <= kept, "firmware a kernel metapackage depends on stays protected")
check(vt.needed_by(["linux-firmware"], kept, fw) == {"linux-firmware": ["linux-image-generic"]},
      "the report names the package that needs the firmware")

# The role-packages list is what the generator writes.
gen = subprocess.run([sys.executable, str(ROOT / "scripts" / "trim" / "role-packages.py"), "--check"],
                     capture_output=True, text=True)
check(gen.returncode == 0, "role-packages.txt: " + (gen.stderr.strip() or gen.stdout.strip()))

for f in fails:
    print(f"test_trim: {f}")
if fails:
    sys.exit(1)
print("test_trim: OK")
