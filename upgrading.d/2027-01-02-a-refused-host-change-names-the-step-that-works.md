## 2027-01-02 — A refused host change names the step that works

Auto-apply: yes

- A server does not apply its host layer by itself when the deployed scaffold
  does not descend from the applied one. That happens once on the move from
  `uppertoe/vps-base-template` to `backbar-dev/machine`, and on a return to an
  older version. The alert, `sudo vps-host-apply --status` and the command's own
  output now name the site play from your own computer. Before, the alert named
  `--notes-done`, which the server refuses in this case.
- `sudo vps-host-apply --notes-done` and `--retry` end with exit code 1 when the
  server refuses them. Before, they ended with 0.
- `python3 scripts/server-push check` says beforehand when a scaffold needs that
  play, and whether to run it before or after the push.
- When a server refuses an older scaffold, its message says how to go back. The
  order of the steps is in docs/12, "Rollback".
- Ansible run from the root of a server repository finds the scaffold's roles, so
  `ansible/backup.yml` works there without a setting.

**Operator actions.** None on a server that already follows `backbar-dev/machine`.

On a server that still follows `uppertoe/vps-base-template`, move to this release
in this order. The older host layer on that server cannot prove the move, and its
alert still names `--notes-done`, which does not work here.

1. In the server repository, change the address of `scaffold` in `.gitmodules` to
   `git@github.com:backbar-dev/machine.git` and run `git submodule sync`. Check
   out this release in `scaffold`, run
   `bash scaffold/scripts/server/check-server-files.sh --fix`, and commit
   everything.
2. Run `python3 scripts/server-push check`, then sign and push the commit. The
   sites keep their current gateway.
3. Once the push is live, run
   `bash scripts/site-play.sh scaffold/ansible/site-quick.yml` on your own
   computer, as the administrator.
4. On the server, `sudo vps-host-apply --status` then says that the host layer
   matches.

Change the sign-in gateway only after that, as the note "Move a gateway to guard
contract 6 or later" says.
