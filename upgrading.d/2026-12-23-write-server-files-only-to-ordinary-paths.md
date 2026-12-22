## 2026-12-23 — The shared files are written only to ordinary paths

Auto-apply: yes
Urgent: yes

`check-server-files.sh --fix` now writes a shared file only where the server
repository has a regular file, or no file, in ordinary folders. It names a
link, or a folder in the file's place, as `refused` and writes the rest. The
drift check fails in the server's CI until a person puts an ordinary file
there. `--fix` also stops if a file in `scaffold/` has changed since the
scaffold was checked out, and it prints the command that puts the scaffold
back.

A server repository made from Theatre has only ordinary files at these paths,
so it has no file to change. No host play is needed.

Renovate's post-upgrade command now checks that `scaffold` is a submodule of
the server repository, and that it holds `scripts/server/server-file.py`,
before it runs the scaffold's scripts. A server on an older release therefore
makes this one update by hand (docs/12, "What the scaffold bump runs"), and
Renovate makes the later ones. The Renovate runner's allow-list needs the new
command.

`Urgent: yes` lets `check-server-files.sh --fix` accept this release at once.
Renovate itself still waits 3 days.
