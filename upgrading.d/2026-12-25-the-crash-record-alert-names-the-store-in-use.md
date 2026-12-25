## 2026-12-25 — The crash record alert names the store in use

Auto-apply: yes

The kernel registers one store for its crash record. On a server with UEFI
firmware that can be `efi_pstore`, and the kernel then refuses `ramoops`. The
alert "Crash record active" still said that the record was kept in reserved
memory.

`vps-crash-record-check` now reads which store the kernel registered. "Crash
record active" names it, and "Crash record not active after boot" says when
there is none, so that a panic leaves no record. A server that uses another
store than `ramoops` sends the corrected alert once, after its next reboot.
