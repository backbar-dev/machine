## 2026-12-21 — Check that a file snapshot has its required SQLite data

Auto-apply: yes

A failed backup can still save files from a folder that had no SQLite
database. A file restore could report success with that database missing.
The restore now checks the selected snapshot for a database copy in every
required folder before stopping the app or replacing files. A dry run
checks the same requirement. The scheduled drill also fails if a required
folder has no working database in the restored snapshot.

If the file restore stops for missing data, inspect the saved snapshots.
Other files remain available for separate recovery into an empty folder.
