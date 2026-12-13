## 2026-12-07 — The trim treats device firmware as removable on a virtual machine

Auto-apply: no — on a server with trim_apply: true, read its trim report after the site play; firmware that no protected package needs is removed on a virtual machine

On a virtual machine (`systemd-detect-virt` names a hypervisor), the trim no
longer protects `linux-firmware` and its split packages as boot packages,
since a virtual machine loads no device firmware (`trim_vm_firmware`, on by
default). On bare metal, or when detection fails, firmware stays protected.
Firmware that a protected package depends on is kept either way, and the
report now says which package needs it. On one provider's image that is
`linux-image-generic`, so nothing changes there. The report also states the
virtualisation it detected (docs/08, "Least functionality: the trim").

**Operator actions.** None on a server whose trim only reports. On a server
with `trim_apply: true`, run the site play when convenient and read the next
report with `sudo cat /var/lib/vps-notify/trim/report.txt`; to keep firmware
on a virtual machine, set `trim_vm_firmware: false` for it.
