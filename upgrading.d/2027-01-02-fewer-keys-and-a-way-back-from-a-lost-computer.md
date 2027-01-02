## 2027-01-02 — No passphrases, and a way back from a lost computer

Auto-apply: yes

Setting up a server asks for no passphrase any more. `setup.sh signing` and
`new-server` make keys without one, and the guide signs in to GitHub over HTTPS,
so it makes no SSH key for GitHub. The computer's disk encryption and screen
lock protect the key files. Keys that already have a passphrase keep working
through `ssh-agent` or the macOS keychain.

`new-server` and `provision.sh` save the administrator, signing and owner keys in
`secrets/recovery.sops`, which the server cannot open. On a new computer,
`scripts/new-server recover` writes them back, given the recovery key. Whoever
holds the recovery key or the owner key can therefore reach root and sign a
deploy (docs/09, "A lost computer").

A second server can use the recovery key of the first: `new-server` asks for the
folder of the other server's repository.

**Operator actions.** None. Nothing changes on a running server. To be able to
return to an existing server after losing your computer, run
`scripts/new-server save-keys` in its repository and push the commit.
