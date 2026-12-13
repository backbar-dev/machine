## 2026-12-07 — Image verification pins a new server's host keys, and can be re-run

Auto-apply: yes

`image-verify.yml` gives a new server new SSH host keys and should pin them in
the operator's `known_hosts`. The pin's condition read `ansible_connection`
under `delegate_to: localhost`, which is `local` whenever the inventory does
not set it, so every key was skipped. On a reused address the old entry then
refused the next connection; on a new address the key was accepted on first
use. A re-run also failed at the identity step, because the verifier looked
for the staged keys, which a successful run removes, before its done-marker.
Both stopped the provisioning of backbar.run on 2026-12-07.

The pin now runs on every full-mode run and is followed by a check that
stops the play when any new key is not pinned under the address and the
inventory name. The play runs only on a new server, before bootstrap, so
nothing changes on a running server and no action is needed.
