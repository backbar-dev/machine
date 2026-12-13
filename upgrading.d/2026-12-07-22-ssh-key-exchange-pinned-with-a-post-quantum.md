## 2026-12-07 — SSH key exchange pinned with a post-quantum hybrid first

Auto-apply: yes

`ssh_kex` is now set in `group_vars/all.yml` to the list devsec.hardening
11.0.0 already chooses for OpenSSH 8.5 and later, with
`sntrup761x25519-sha512@openssh.com` first, so the rendered `sshd_config` on
Ubuntu 24.04 is unchanged and sshd does not restart. Pinning it means a devsec
or CIS change can no longer drop or reorder the hybrid unnoticed. Where sshd
is OpenSSH 9.9 or later, the ssh-hardening role puts `mlkem768x25519-sha256`
in front. The live-state sshd check in the smoke test now fails unless the
running sshd offers a hybrid first, and the smoke test probes the public
HTTPS endpoint for X25519MLKEM768 from the laptop (docs/23). The probe needs
OpenSSL 3.5 or later (`brew install openssl@3`) or Go 1.25 or later on the
laptop; without either, it reports that nothing was checked.
