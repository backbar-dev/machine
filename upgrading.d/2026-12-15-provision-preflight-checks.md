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

Each preflight check has a time limit and is stopped, with everything it
started, if it outlives it; a check that ends without a result is reported as
a failure. An empty `deploy_allowed_signers` is a note, not a gate. The sops
and age version floors apply only to a hybrid owner key. Root's key is tried
at most once, and never on a server this clone has bootstrapped.

The preflight also runs the plays' own assert and fail tasks, collected from
the plays and their roles by `scripts/server/preflight-asserts.py`, on the
laptop against the inventory, so an inventory that bootstrap or the site play
would refuse is refused in seconds.

Those assertions are evaluated as the real plays see them: with the
`group_vars` beside the plays and each stage's own extra variables. A task
that uses a lookup is not evaluated on the laptop and is reported as not
checked in preflight.
