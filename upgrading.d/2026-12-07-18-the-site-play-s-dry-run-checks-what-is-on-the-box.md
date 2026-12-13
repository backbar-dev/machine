## 2026-12-07 — The site play's dry run checks what is on the box

Auto-apply: yes

`vps-host-apply` runs `site-quick.yml` with `--check` before every real run.
In a dry run Ansible skips `command` and `shell` tasks, so a check that read
one of their results saw empty output: on one server the web-flow key check
refused a correct key file, and the dry run stopped the apply. The read-only
probes behind such checks (the web-flow fingerprints, the crash record's
choice of region, the age public key, the swap devices, the PAM stack's shape
and a few others) now carry `check_mode: false`, so a dry run reads the real
host. The checks that read back what the play has just written (the crash
record's module options and `grub.cfg`, the trim manifest's checksum) are
skipped in a dry run, which writes nothing. A real run behaves exactly as
before. CI's Lint job now runs `scripts/check-dry-run-traps.py`, which refuses
an assert or fail that reads a result `--check` skips. No operator action.
