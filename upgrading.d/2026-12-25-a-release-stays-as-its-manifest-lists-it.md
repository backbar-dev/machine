## 2026-12-25 — A release stays as its manifest lists it

Auto-apply: yes

On a server with an app that is declared in `backbar.yaml`, each deploy with
the Go engine left three Python bytecode files in
`scaffold/scripts/server/__pycache__` of the new release. The release then
differed from its manifest, so:

- `sudo /opt/backup/restore.sh --service auth` was refused;
- a rollback to that release was refused;
- the daily check, `vps-release-verify.service`, failed and sent an alert.

The scripts that Machine runs from a release now write no bytecode, whatever
starts them, and engine 0.1.20 also asks Python for that. The manifest check is
as strict as before. A release that already holds such files is cleaned before
it is used again. `vps-release` removes a bytecode file when a rollback, a
restore or a deploy is about to use a kept release, and
only when the manifest lists the source of that file. It never loads the file,
and it names each one on the screen and in the system log. It refuses every
other difference. The daily check, and a second deploy of
the live commit, remove nothing.

**Operator actions.** None. The first deploy with this version leaves a release
that matches its manifest. If a restore is refused before that deploy because of
`.pyc` files alone, run that deploy first, and then restore.
