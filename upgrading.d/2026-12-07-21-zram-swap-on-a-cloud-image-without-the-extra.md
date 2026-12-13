## 2026-12-07 — zram swap on a cloud image without the extra kernel modules

Auto-apply: yes

The zram module is in `linux-modules-extra`, which Ubuntu's minimal cloud
images leave out. On a fresh Hetzner server on 2026-12-07 the zram swap unit
failed on a dependency, and the bootstrap stopped. The common role now checks
whether the kernel can load zram, installs `linux-image-extra-virtual` when it
cannot (which brings the extra modules for the current kernel and keeps them
for later ones), and starts the zram device only when the module loads. If it
still cannot load, the play says so and the device starts after the next
reboot, while the encrypted swap file carries swap. A server that already
runs zram is unchanged.
