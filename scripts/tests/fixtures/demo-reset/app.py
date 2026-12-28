#!/usr/bin/python3 -IB
"""A small app that keeps the contract of docs/07, "The reset": -demo-data
writes a complete database into an empty folder. The other arguments break the
contract, each in one way."""
import http.server
import os
import secrets
import signal
import sqlite3
import sys
import time
import urllib.request

PATH = os.environ["SQLITE_PATH"]
FOLDER = os.path.dirname(PATH)
VERSION = int(os.environ.get("APP_VERSION", "1"))  # a later one refuses the data of an earlier one


def make(value, sick=0, killed=False):
    """Under another name until it is complete, so that a start which is killed
    halfway leaves nothing that a later one takes for the database."""
    for side in ("", "-journal", "-wal", "-shm"):
        if os.path.lexists(PATH + ".new" + side):
            os.unlink(PATH + ".new" + side)
    db = sqlite3.connect(PATH + ".new")
    db.executescript("CREATE TABLE entries (body TEXT); INSERT INTO entries VALUES ('fictional'), ('fictional');"
                     f"CREATE TABLE sick (yes INTEGER); CREATE TABLE made_by (version INTEGER); INSERT INTO made_by VALUES ({VERSION});"
                     "CREATE TABLE demo_generation (id INTEGER PRIMARY KEY CHECK (id = 1), value TEXT NOT NULL)")
    db.execute("INSERT INTO demo_generation VALUES (1, ?)", (value,))
    db.execute("INSERT INTO sick VALUES (?)", (sick,))
    if killed:
        os.kill(os.getpid(), signal.SIGKILL)
    db.commit()
    db.close()
    os.rename(PATH + ".new", PATH)


class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, code, text):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):
        db = sqlite3.connect(PATH)
        entries = [b for b, in db.execute("SELECT body FROM entries")]
        value, = db.execute("SELECT value FROM demo_generation").fetchone()
        sick, = db.execute("SELECT yes FROM sick").fetchone()
        if self.path == "/healthz":
            return self.answer(500 if sick else 200, "")
        self.answer(200, f"{value} {len(entries)} {entries.count('fictional')}")

    def do_POST(self):
        db = sqlite3.connect(PATH)
        db.execute("INSERT INTO entries VALUES ('a visitor')")
        db.commit()
        with open(FOLDER + "/upload", "a") as f:
            f.write("a visitor\n")
        self.answer(200, "saved")

    def log_message(self, *_):
        pass


def main():
    argument = sys.argv[1] if len(sys.argv) > 1 else ""
    if argument == "-healthcheck":
        try:
            urllib.request.urlopen("http://127.0.0.1:8080/healthz", timeout=3)
        except Exception:
            sys.exit(1)
    elif argument in ("-demo-data", "-demo-sick"):
        assert not os.listdir(FOLDER), "there is data here already"
        # The contract's promises about where it runs.
        assert os.environ["NOTE"] == "a $dollar and ${braces}", "the settings changed on the way"
        assert len(open("/proc/net/route").readlines()) < 2, "there is a network"
        try:
            open("/written", "w")
            sys.exit("the root is writable")
        except OSError:
            make(secrets.token_hex(16), sick=argument == "-demo-sick")
    elif argument == "-first-start-killed":
        if os.fork() == 0:  # the first process of a container cannot kill itself
            make(secrets.token_hex(16), killed=True)
        os.wait()
    elif argument == "-demo-fails":
        sys.exit("no room for the fictional data")
    elif argument == "-demo-nothing":
        pass
    elif argument == "-demo-link":
        os.symlink("/etc/passwd", PATH)
    elif argument == "-demo-open":
        make(secrets.token_hex(16))
        open(PATH + "-wal", "w").close()
    elif argument == "-demo-loud":
        while True:
            print("x" * 1_000_000)
    elif argument == "-demo-slow":
        time.sleep(300)
    elif argument == "-break":
        db = sqlite3.connect(PATH)
        db.execute("UPDATE sick SET yes = 1")
        db.commit()
    else:
        signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
        if not os.path.exists(PATH):
            make(secrets.token_hex(16))
        if sqlite3.connect(PATH).execute("SELECT version FROM made_by").fetchone()[0] < VERSION:
            sys.exit("an earlier version made this data")
        http.server.ThreadingHTTPServer(("", 8080), Handler).serve_forever()


main()
