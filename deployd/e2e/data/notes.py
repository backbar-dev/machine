"""The app under test: notes in SQLite, with the private check of the data
fingerprint contract. VERSION and FAULT are baked into each image."""
import hashlib, os, signal, socket, sqlite3, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION, FAULT = os.environ["VERSION"], os.environ.get("FAULT", "")
if FAULT == "network":
    socket.getaddrinfo("caddy", 80)  # a vendor's app that needs the network to start
CHECK = os.environ.get("BACKBAR_PRIVATE_CHECK") == "1"
DB = "/data/notes.db"
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))


def connect():
    db = sqlite3.connect(DB, timeout=10, isolation_level=None)
    db.execute("PRAGMA synchronous=FULL")
    return db


def migrate(db):
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""CREATE TABLE IF NOT EXISTS kit_migrations(name TEXT PRIMARY KEY, sha256 TEXT, applied_at TEXT);
        CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, state TEXT);
        CREATE TABLE IF NOT EXISTS saves(what TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, version TEXT, private INTEGER);""")
    if not db.execute("SELECT 1 FROM notes").fetchone():
        db.executemany("INSERT INTO notes(state) VALUES (?)", [("open",)] * 415)
    have = db.execute("PRAGMA user_version").fetchone()[0]
    if have > int(VERSION):
        sys.exit(f"the data is version {have}, newer than {VERSION}")
    if VERSION == "1" and have == 0:
        db.execute("PRAGMA user_version=1")
    if VERSION == "2" and have < 2:
        if FAULT == "hangs":
            time.sleep(3600)
        sql = "ALTER TABLE notes ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
        if FAULT == "empties":
            sql = "DELETE FROM notes"
        if FAULT in ("corrupts", "declared"):
            sql = "UPDATE notes SET state='closed' WHERE id<=412"
        if FAULT == "removes-late":
            sql = "DELETE FROM saves WHERE what LIKE 'late-%'"
        db.execute("BEGIN IMMEDIATE")
        db.execute(sql)
        if FAULT == "fails":
            db.execute("COMMIT")
            sys.exit("the migration failed half way")
        db.execute("INSERT INTO kit_migrations VALUES ('0002_change.sql', ?, datetime())", (hashlib.sha256(b"0002").hexdigest(),))
        db.execute("PRAGMA user_version=2")
        db.execute("COMMIT")


class App(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def answer(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer(200, VERSION.encode())

    def do_POST(self):
        what = self.rfile.read(int(self.headers["Content-Length"])).decode()
        db = connect()
        db.execute("INSERT INTO saves VALUES (?)", (what,))
        db.close()
        self.answer(200)

    def log_message(self, *a):
        pass


def expire():
    """A vendor's app that clears out its old rows some time after it starts."""
    db = connect()
    db.execute("DELETE FROM notes")
    db.close()


db = connect()
migrate(db)
if FAULT == "expires":
    threading.Timer(20, expire).start()
if not CHECK:
    online = os.path.exists("/sys/class/net/eth0")
    if FAULT == "opens-badly" and online:
        sys.exit("the settings for the live start are wrong")
    db.execute("INSERT INTO jobs(version, private) VALUES (?, ?)", (VERSION, 0 if online else 1))
db.close()
ThreadingHTTPServer(("", 8080), App).serve_forever()
