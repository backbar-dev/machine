## 2026-12-06 — provision.sh and restore.sh build onto the release tree; restore.sh needs --drill or --real

Auto-apply: yes

`provision.sh` and `restore.sh` now build every server straight onto the
release tree (docs/15). Neither clones `/opt/deploy` any more, and neither
switches a restricted inventory to the default model for the run. Both read
the inventory as it stands and connect as its `ansible_user`, so a server
can be in restricted mode from its first boot. Both refuse an inventory
without `deploy_release_tree: true` and an SSH `deploy_repo_url`. The order
is bootstrap, the re-key on the deployed branch, the read-only deploy key,
`site-first-run.yml`, the backup units, and the first deploy with
`sudo vps-deploy`.

`restore.sh` refuses to start until you pass `--drill` or `--real`
(docs/09):

- `--drill` commits the re-key and the drill settings to a new branch,
  `drill/<date>`, pushes only that branch, and the drill box deploys it.
  The drill settings are `vps_drill_box: true`, `backup_timers_enabled:
  false`, `docker_firewall_block_egress: true` and an empty
  `notify_deadman_url` with `notify_deadman_accept_none: true`. `main` is
  never touched. A drill needs the tracked inventory and a scaffold that
  knows `vps_drill_box`.
- `--real` commits the re-key and the new address for `main` and sets
  `vps_drill_box=false` explicitly.

The deploy-user role lets bootstrap run on a release-tree inventory before
the deploy key exists, because bootstrap creates the deploy account. Any
other site play on the release tree refuses to run while neither
`deploy_release_key_source` nor `/etc/vps-scaffold/deploy-key` exists. On a
server already on the release tree, root's key is in place and the play
changes nothing. `inventory-to-ini.py --rebuild` is retired in favour of
`--set NAME=VALUE`.

**Operator actions.** Run `site-quick.yml` as usual; the play reports no
change on a server already on the release tree. Instructions that called
`restore.sh` without a mode now need `--drill` or `--real`. A server that
should be rebuilt on the release tree needs `deploy_release_tree: true` and
`deploy_repo_url` in its inventory. Two reviewed servers already have both settings.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
