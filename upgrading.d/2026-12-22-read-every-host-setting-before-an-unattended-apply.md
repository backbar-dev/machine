## 2026-12-22 — Read every host setting before an unattended apply

Auto-apply: no — check the server repository's `ansible/` folder as this note describes, correct and deploy what it asks for, and only then run `sudo vps-host-apply --notes-done`

Urgent: yes

This upgrade matters for security, so take it promptly. Before a server applies
its own host layer, it now reads all of the host settings in its repository,
makes sure the inventory that is judged is the one that is applied, and accepts
only the connection settings a server needs.

Before you run the play:

1. Look in the server repository's `ansible/` folder and at the names in
   `secrets/host/vars.env.sops`, which are not encrypted. docs/05, "Where the
   inventory lives", lists what each may hold. Look at `.gitattributes` too: no
   rule in it may cover `ansible/inventory.yml` or `secrets/host/vars.env.sops`.
   `bash scripts/check-inventory.sh` names most of what has to change.
2. If you do not recognise a setting or a file, stop. Find out who added it and
   when (`git log -- <path>`) before you do anything else. An earlier play may
   already have applied it, so removing it from the repository does not undo
   it. Follow docs/11 if nobody can account for it.
3. Otherwise move each setting from `host_vars/`, `group_vars/` or the secret
   file into `ansible/inventory.yml`. Move a playbook or inventory of your own
   out of `ansible/`, and remove any `ansible_*` setting the list leaves out.
4. Commit, push and wait for the deploy to finish.
5. Run `sudo vps-host-apply --notes-done`.
   The updater from the older release runs this command, and a fault in it,
   which this version repairs, may stop it after the check run with nothing
   applied. Running the command again is safe.

The pull request that brings this upgrade fails its CI while
`check-inventory.sh` still finds something. Once this version is applied, the
server refuses to apply until the repository is corrected, and `--notes-done`
does not waive that. A new address or checksum for a tool that root runs also
waits for a person, and so does a change to the repository or branch the server
deploys, or to the signatures it accepts.

The protection starts on an existing server once a site play has applied this
version. Until then the server uses the rules of the version it last applied,
which is why the steps above come first.
