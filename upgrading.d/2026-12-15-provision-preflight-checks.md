## 2026-12-15 — Provision checks everything it can before it touches the server

Auto-apply: yes

`provision.sh` now runs one preflight, in a few seconds, before bootstrap and
lists every fault it finds together. It reads the inventory the way Ansible
does and refuses a list variable written as a string (the quoted
`deploy_allowed_signers`), checks the laptop's tools and versions, runs every
play through `--syntax-check`, runs one task delegated to the laptop as the
backup role does, tests that the signing key signs without a prompt, checks
`gh` scopes and `git push --dry-run`, decrypts every file under `secrets/`
with the laptop's key, and looks at the server read-only (SSH port, Ubuntu
24.04, memory, disk, and a route to the Ubuntu archive, GitHub and the image
registries). On macOS the run also holds the laptop awake with `caffeinate`;
on Linux it prints a note about `systemd-inhibit`. A running server is not
changed, because only the laptop's provisioning script is affected.
