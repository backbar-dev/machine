## 2026-12-06 — apt installs no weak dependencies

Auto-apply: no — run the site play, then check that `sudo aide --version`, `sudo systemctl status fail2ban` and `sudo docker compose version` all answer

CIS v2.0.0 1.2.1.2 (Level 2) asks apt to install no Recommends or Suggests.
The common role now writes `/etc/apt/apt.conf.d/60-no-weak-dependencies`
before its first install, and baseline-hardening names the three packages a
Recommends used to bring and the scaffold needs: `aide-common`, `logrotate`
and `cracklib-runtime`. A fresh build no longer gets nine packages nothing
uses, among them `docker-ce-rootless-extras` and `pigz` (docs/08, "Weak
dependencies", lists them). An existing server keeps every package it already
has, because apt still counts recommended packages as important when it
autoremoves.

**Operator actions.** Run the site play. Then check that `sudo aide
--version`, `sudo systemctl status fail2ban` and `sudo docker compose version`
all answer. A package a person installs by hand from now on arrives without
its Recommends; add `--install-recommends` when one is wanted.
