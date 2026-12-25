## 2026-12-25 — `restore.sh` records the new server's SSH host key

Auto-apply: yes

`scripts/restore.sh` removed the recorded SSH host key of the new address and
did not record another, so the first play ended with "Host key verification
failed" unless your SSH configuration accepted new keys by itself.

`restore.sh` and `provision.sh` now follow the rule of `new-server`. Before
anything else connects to the server, they record the host key of an address
that this computer does not know, and they show its fingerprint. Compare it with
the fingerprint that your provider shows. A recorded key stays. If the server
presents another key than the recorded one, the run stops and changes nothing.

**Operator actions.** None on a running server. If you rebuild a server at an
address that an earlier server had, run the `ssh-keygen -R` command that
`restore.sh` prints, and then run `restore.sh` again.
