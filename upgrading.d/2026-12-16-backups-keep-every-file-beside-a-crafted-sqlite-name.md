## 2026-12-16 — Backups keep every file beside a SQLite database with an unusual name

Auto-apply: yes

`backup.sh` left the live copy of each SQLite database out of the snapshot
by passing its path to restic as an exclude pattern, and read the list of
databases one line at a time. A file that began with the SQLite header and
was named `*` or `[rp]*` therefore left the other files of its folder out of
the snapshot, and a name with a line break in it could leave every folder
of the service out, while the run still succeeded. A database whose name
was not valid UTF-8 made the consistent copy fail, so the service had no
file snapshot at all until the file was gone. Every earlier release has
these faults. An app that saves uploads under the names its users give
them is enough to reach them.

`sqlite-snapshot.py` now prints its list with each path followed by a NUL,
and `backup.sh` reads it that way and escapes `*`, `?`, `[`, `]` and `\` in
each exclude, so an exclude matches its own file alone. The helper handles
each path as bytes, so a name that is not valid UTF-8 is copied like any
other, and `restore.sh` puts such a copy back without stopping part way. A
database whose name holds a line break or other control character, or a
name that is not UTF-8 and still cannot be copied, is backed up as it
stands: the run's log names it, and an ntfy alert says so. Nothing needs
doing on the server; the next backup run uses the new scripts.
