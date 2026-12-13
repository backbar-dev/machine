#!/usr/bin/env python3
"""verify.py COPY ACKED: the handbook's HB-021/HB-022 oracle, run with the
host's own SQLite. A copy passes when it opens, PRAGMA integrity_check and
foreign_key_check are clean, its parent rows are exactly 1..N with no gap,
every parent has its three children, and N is at least ACKED, the number of
commits acknowledged before the copy began."""
import sqlite3
import sys

path, acked = sys.argv[1], int(sys.argv[2])
problems = []
try:
    c = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    ic = c.execute("PRAGMA integrity_check").fetchone()[0]
    if ic != "ok":
        problems.append("integrity_check: " + ic[:120])
    if c.execute("PRAGMA foreign_key_check").fetchall():
        problems.append("foreign_key_check found orphans")
    n, mx, mn = c.execute("SELECT COUNT(*), COALESCE(MAX(seq),0), COALESCE(MIN(seq),0) FROM parent").fetchone()
    if n and (mn != 1 or mx != n):
        problems.append(f"parents are not 1..N (count {n}, min {mn}, max {mx})")
    short = c.execute("SELECT COUNT(*) FROM (SELECT p.seq FROM parent p LEFT JOIN child c ON c.seq = p.seq GROUP BY p.seq HAVING COUNT(c.id) != 3)").fetchone()[0]
    if short:
        problems.append(f"{short} parent(s) without exactly three children")
    if mx < acked:
        problems.append(f"acknowledged commits missing: copy ends at {mx}, {acked} were acknowledged before it began")
except sqlite3.DatabaseError as e:
    problems.append("the copy does not open: " + str(e))
print(("ok    " if not problems else "FAIL  ") + path + (" (rows " + str(locals().get("mx", "?")) + ", acked before " + str(acked) + ")") + ("" if not problems else ": " + "; ".join(problems)))
sys.exit(1 if problems else 0)
