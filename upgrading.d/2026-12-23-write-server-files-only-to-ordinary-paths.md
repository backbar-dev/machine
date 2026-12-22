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
so it has nothing to do. No host play is needed.
