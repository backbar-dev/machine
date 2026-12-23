"""Compare one SQLite database before and after an update, for vps-deployd,
which carries this file inside itself. It prints JSON and never prints a value
from a database: only table names, column names, migration names and counts.

It runs in a folder of its own, as an account with no rights, and sees no other
file of the server (sandbox_linux.go). before.db there is a copy, with a copy
of its log beside it, and so is after.db, which is absent when the update
removed the database. An app wrote both, so nothing in them is trusted.
"""
import json
import os
import resource
import sqlite3
import sys

DAMAGED = "(damaged)"  # stands for a whole database, in place of a table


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


def compare_tables(db):
    out = []
    old, new = tables(db, "main"), tables(db, "after")
    for key in sorted(old):
        a = old[key]
        before = db.execute(f"SELECT count(*) FROM main.{q(a)}").fetchone()[0]
        if before == 0:
            continue
        row = {"table": a, "before": before, "after": 0, "columns": {}, "removed": 0}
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


def compare():
    db = sqlite3.connect("before.db", timeout=30)
    # The schema is the app's: nothing in it may call a function with effects.
    db.execute("PRAGMA trusted_schema=OFF")
    if not os.path.exists("after.db"):
        out = []
        for _, t in sorted(tables(db, "main").items()):
            rows = db.execute(f"SELECT count(*) FROM main.{q(t)}").fetchone()[0]
            if rows:
                out.append({"table": t, "before": rows, "after": 0, "gone": True, "columns": {}, "removed": rows})
        return {"changes": out, "applied": []}
    db.execute("ATTACH 'after.db' AS after")
    if sound(db, "main") and not sound(db, "after"):
        return {"changes": [{"table": DAMAGED, "before": 1, "after": 0, "columns": {}, "removed": 1}], "applied": []}
    had = applied(db, "main")
    return {"changes": compare_tables(db),
            "applied": [{"name": n, "sha256": d} for n, d in sorted(applied(db, "after").items()) if n not in had]}


# SQLite keeps large sorts in files, so this needs little memory, and an app's
# file must not be able to use up the server's. The engine cannot set the limit
# before it starts this program, because it has reserved more than that itself.
MEMORY = 512 << 20

if __name__ == "__main__":
    if sys.platform == "linux":  # macOS, where only the tests run, has no such limit
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    try:
        found = compare()
    except Exception as e:
        # The message may quote what the app wrote, so only its kind is given.
        sys.exit("failed: " + type(e).__name__)
    json.dump(found, sys.stdout)
