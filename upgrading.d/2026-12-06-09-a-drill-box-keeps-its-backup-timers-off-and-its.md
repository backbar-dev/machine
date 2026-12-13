## 2026-12-06 — A drill box keeps its backup timers off and its containers offline

Auto-apply: yes

The 2026-12-06 rebuild drill found that a rebuilt box, before cutover, would
back up to and prune production's restic repository, and that nothing stopped
its apps sending production's mail. Three settings now cover a drill or a
rebuild before cutover (docs/09, "Drills and rebuilds before cutover"):

- `backup_timers_enabled` (default `true`). With `false`, the backup,
  verify, freshness and restore-drill timers are installed but disabled and
  stopped, and the role writes `/etc/vps-scaffold/backup-timers-off`.
  `vps-conformance` does not expect the four timers while that file exists,
  and the smoke test reports them as switched off.
- `docker_firewall_block_egress` (default `false`). With `true`, the
  Docker-aware firewall drops all container traffic to the internet; traffic
  between containers on one network, replies, and the published ports are
  unchanged, and so is the host's own egress.
- `vps_drill_box`. With `true`, the site play writes
  `/etc/vps-scaffold/drill-box`, which turns both of the above on whatever the
  inventory says, so the nightly `vps-host-apply` (which reads production's
  inventory) cannot undo them. Only `vps_drill_box=false` removes it.

The firewall script is now rendered from a template file
(`roles/firewall/templates/vps-scaffold-docker-firewall.j2`) instead of
inline text, with an `Ansible managed` comment at the top. On a server with
none of the settings, its rules are unchanged; the play reports the script as
changed once and re-applies the same chain.

**Operator actions.** Run `site-quick.yml` as usual (the firewall role is on
the list that needs a person). Afterwards, confirm that
`sudo iptables -S VPS-SCAFFOLD-DOCKER-USER` still lists the outbound ports
(`--dport 443`, `587` and so on) and that `/etc/vps-scaffold/drill-box` and
`/etc/vps-scaffold/backup-timers-off` do not exist. Production servers set
none of the new settings.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
