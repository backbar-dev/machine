## 2026-12-07 — New servers are verified against Ubuntu's archive before bootstrap

Auto-apply: yes

`provision.sh` and `restore.sh` now verify a new server's image before
bootstrap, in the same `ansible-playbook` call, so a root password is still
asked for once (`ansible/image-verify.yml`, full mode). The play keeps only
Ubuntu's official APT sources and keys, upgrades and reinstalls every package
from the archive, checks every package file with `dpkg --verify` and
`debsums -c`, and lists packages beyond Canonical's minimal image, unknown
accounts, keys, services and files. It then gives the server new SSH host keys
and a new machine-id, which every copy of a provider's image otherwise shares,
and pins the new host keys in the laptop's `known_hosts`. A finding stops the
run before bootstrap until `--image-findings-reviewed`. The record stays on
the server in `/var/lib/vps-image-verify`, and the evidence bundle carries it
(docs/03, Step 4; docs/08, "Image verification").

**Operator actions.** None on a running server, which is never reinstalled
or given new host keys by the scaffold. To check one by hand, run
`ansible-playbook -i ansible/hosts scaffold/ansible/image-verify.yml`, which
is read-only and leaves nothing on the server; the report is written to
`reports/image-verify-<host>-<date>/`.
