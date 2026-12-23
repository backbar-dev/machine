"""Work on an app's SQLite databases for vps-deployd, which carries this file
inside itself and runs it with python3 -I. It prints JSON and never prints a
value from a database: only file names, table names, column names and counts.

  data.py databases DIR...          the databases' paths and sizes
  data.py copy SRC DEST             a consistent copy of a live database
  data.py compare BEFORE AFTER SCRATCH
                                    what changed in the rows BEFORE held

Opening a database can create -wal and -shm files beside it, owned by root,
which the app could then not open. So copy reads a live one through SQLite's
own backup, and compare opens a stopped one as immutable, which creates and
locks nothing. One whose log still holds changes is copied to scratch first.
"""
import json
import os
import shutil
import sqlite3
import sys
import urllib.parse

HEADER = b"SQLite format 3\x00"
SIDE = ("-wal", "-shm", "-journal")
DAMAGED = "@damaged"  # stands for a whole database, in place of a table


def is_database(path):
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    with open(path, "rb") as f:
        return f.read(16) == HEADER


def databases(root):
    """Each database under root, as a path relative to it."""
    out = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(folder, d)))
        for name in sorted(files):
            path = os.path.join(folder, name)
            side = next((s for s in SIDE if name.endswith(s)), None)
            if side and is_database(path[: -len(side)]):
                continue
            if is_database(path):
                out.append(os.path.relpath(path, root))
    return out


def address(path, options):
    return "file:" + urllib.parse.quote(os.fsencode(path)) + "?" + options


def connect(path, options):
    db = sqlite3.connect(address(path, options), uri=True, timeout=30)
    # The schema is the app's: nothing in it may call a function with effects.
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def copy(src, dest):
    """dest becomes one consistent state of the live database src."""
    a = connect(src, "mode=ro")
    b = sqlite3.connect(os.fsencode(dest))
    try:
        try:
            a.backup(b)
        except sqlite3.OperationalError:
            # A database in WAL mode that nothing has open has no -shm file,
            # and a reader may not make one. With no log beside it, the file
            # itself is all there is.
            if has_log(src):
                raise
            a.close()
            a = connect(src, "mode=ro&immutable=1")
            a.backup(b)
        ok = b.execute("PRAGMA quick_check").fetchone()[0]
        if ok != "ok":
            raise RuntimeError("quick_check on the copy did not say ok")
    finally:
        b.close()
        a.close()


def has_log(path):
    return any(os.path.isfile(path + s) and os.path.getsize(path + s) > 0 for s in ("-wal", "-journal"))


def settled(src, scratch, name):
    """The address of a stopped database with nothing left in its log, and the
    scratch copy to discard after it, if one was needed."""
    if not has_log(src):
        return address(src, "mode=ro&immutable=1"), None
    dest = os.path.join(scratch, name)
    for s in ("",) + SIDE:
        if os.path.exists(dest + s):
            os.remove(dest + s)
        if s != "-shm" and os.path.isfile(src + s) and not os.path.islink(src + s):
            shutil.copyfile(src + s, dest + s)
    db = connect(dest, "mode=rw")
    db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    db.close()
    return address(dest, "mode=rw"), dest


def discard(path):
    for s in ("",) + SIDE:
        if os.path.exists(path + s):
            os.remove(path + s)


def q(name):
    return '"' + name.replace('"', '""') + '"'


def tables(db, schema):
    """Ordinary tables, less SQLite's own, virtual tables and their shadows."""
    rows = db.execute(f"PRAGMA {schema}.table_list").fetchall()
    return {r[1].lower(): r[1] for r in rows if r[0] == schema and r[2] == "table" and not r[1].lower().startswith("sqlite_")}


def columns(db, schema, table):
    """{lower name: (name, position in the primary key)}, less generated ones."""
    return {r[1].lower(): (r[1], r[5]) for r in db.execute(f"PRAGMA {schema}.table_xinfo({q(table)})") if r[6] == 0}


def listed(cols, wanted):
    return ", ".join(f"{q(cols[c][0])} COLLATE BINARY" for c in wanted)


def applied(db, schema):
    """{name: digest} of the migrations an app records. The app wrote them, so
    anything that is not a plain name and digest is left out."""
    found = tables(db, schema).get("kit_migrations")
    if not found or not {"name", "sha256"} <= set(columns(db, schema, found)):
        return {}
    out = {}
    for n, d in db.execute(
        f"SELECT name, sha256 FROM {schema}.{q(found)} WHERE typeof(name) = 'text' AND typeof(sha256) = 'text' "
        "AND length(name) <= 128 AND length(sha256) = 64 LIMIT 10001"):
        out[n] = d
    if len(out) > 10000:
        raise RuntimeError("the app records more than 10000 migrations")
    return out


def compare_tables(db, name):
    out = []
    old, new = tables(db, "main"), tables(db, "after")
    for key in sorted(old):
        a = old[key]
        before = db.execute(f"SELECT count(*) FROM main.{q(a)}").fetchone()[0]
        if before == 0:
            continue
        row = {"database": name, "table": a, "before": before, "after": 0, "columns": {}, "removed": 0}
        if key not in new:
            row["removed"], row["gone"] = before, True
            out.append(row)
            continue
        b = new[key]
        row["after"] = db.execute(f"SELECT count(*) FROM after.{q(b)}").fetchone()[0]
        ca, cb = columns(db, "main", a), columns(db, "after", b)
        both = [c for c in ca if c in cb]
        lost = [ca[c][0] for c in ca if c not in cb
                and db.execute(f"SELECT 1 FROM main.{q(a)} WHERE {q(ca[c][0])} IS NOT NULL LIMIT 1").fetchone()]
        if lost:
            row["lost_columns"] = lost
        pk = [c for c in sorted(ca, key=lambda c: ca[c][1]) if ca[c][1] > 0]
        if pk and all(c in both for c in pk):
            # As sets, because the new table may have another primary key; and
            # byte by byte, because a column may ignore case.
            row["removed"] = db.execute(
                f"SELECT count(*) FROM (SELECT {listed(ca, pk)} FROM main.{q(a)} "
                f"EXCEPT SELECT {listed(cb, pk)} FROM after.{q(b)})").fetchone()[0]
            rest = [c for c in both if c not in pk]
            if rest:
                keep = pk + rest
                differing = db.execute(
                    f"SELECT count(*) FROM (SELECT {listed(ca, keep)} FROM main.{q(a)} "
                    f"EXCEPT SELECT {listed(cb, keep)} FROM after.{q(b)})").fetchone()[0]
                if differing > row["removed"]:
                    for c in rest:
                        n = db.execute(
                            f"SELECT count(*) FROM (SELECT {listed(ca, pk + [c])} FROM main.{q(a)} "
                            f"EXCEPT SELECT {listed(cb, pk + [c])} FROM after.{q(b)})").fetchone()[0] - row["removed"]
                        if n > 0:
                            row["columns"][ca[c][0]] = n
        elif both:
            row["no_key"] = True
            each = range(len(both))
            cols_a = ", ".join(f"{q(ca[c][0])} COLLATE BINARY AS c{i}" for i, c in enumerate(both))
            cols_b = ", ".join(f"{q(cb[c][0])} COLLATE BINARY AS c{i}" for i, c in enumerate(both))
            by = ", ".join(str(i + 1) for i in each)
            names = ", ".join(f"c{i}" for i in each)
            # Counted with their repeats: a table may hold equal rows.
            row["removed"] = db.execute(
                f"SELECT coalesce(sum(max(n - m, 0)), 0) FROM (SELECT sum(n) n, sum(m) m FROM ("
                f"SELECT {cols_a}, count(*) n, 0 m FROM main.{q(a)} GROUP BY {by} UNION ALL "
                f"SELECT {cols_b}, 0 n, count(*) m FROM after.{q(b)} GROUP BY {by}) GROUP BY {names})").fetchone()[0]
        else:
            row["removed"] = before
        if row["columns"] or row["removed"] or lost:
            out.append(row)
    return out


def sound(db, schema):
    try:
        return db.execute(f"PRAGMA {schema}.quick_check(1)").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:
        return False


def compare(before, after, scratch):
    out, new_migrations = [], []
    old, new = databases(before), set(databases(after))
    for n, rel in enumerate(old):
        name = rel
        a, kept = settled(os.path.join(before, rel), scratch, f"before-{n}")
        db = sqlite3.connect(a, uri=True, timeout=30)
        db.execute("PRAGMA trusted_schema=OFF")
        made = None
        try:
            if rel not in new:
                for key, t in sorted(tables(db, "main").items()):
                    rows = db.execute(f"SELECT count(*) FROM main.{q(t)}").fetchone()[0]
                    if rows:
                        out.append({"database": name, "table": t, "before": rows, "after": 0, "gone": True, "columns": {}, "removed": rows})
                continue
            b, made = settled(os.path.join(after, rel), scratch, f"after-{n}")
            db.execute("ATTACH ? AS after", (b,))
            if sound(db, "main") and not sound(db, "after"):
                out.append({"database": name, "table": DAMAGED, "before": 1, "after": 0, "columns": {}, "removed": 1})
                continue
            out += compare_tables(db, name)
            had = applied(db, "main")
            new_migrations += [{"database": name, "name": n, "sha256": d} for n, d in sorted(applied(db, "after").items()) if n not in had]
        finally:
            db.close()
            for path in (kept, made):
                if path:
                    discard(path)
    return {"changes": out, "applied": new_migrations}


def main(argv):
    if argv[0] == "databases":
        found = [{"path": os.path.join(d, r), "bytes": sum(
            os.path.getsize(os.path.join(d, r) + s) for s in ("",) + SIDE if os.path.isfile(os.path.join(d, r) + s))}
            for d in argv[1:] for r in databases(d)]
    elif argv[0] == "copy":
        copy(argv[1], argv[2])
        found = []
    elif argv[0] == "compare":
        found = compare(argv[1], argv[2], argv[3])
    else:
        sys.exit("data.py: unknown command")
    json.dump(found, sys.stdout)


if __name__ == "__main__":
    main(sys.argv[1:])
