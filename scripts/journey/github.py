#!/usr/bin/env python3
"""github.py -- the journey's stand-in for GitHub: one private repository.

  github.py api ADDRESS:PORT   the few API requests that the scripts make
  github.py machine ADDRESS:PORT REPOSITORY   Machine's repository over HTTPS, read only
  github.py key TYPE KEY       for sshd: whose key this is, or nothing
  github.py serve NAME ACCESS  for sshd: git over SSH for that key

Any other repository, path or method is refused and logged with the word
UNEXPECTED, and the journey's summary shows it. STATE names the folder with
keys.json, the token and the bare repository; sshd's helpers read it from
/etc/journey-git/env.
"""
import http.server
import json
import os
import re
import subprocess
import sys

SLUG = "clinic/server"


def state():
    path = os.environ.get("STATE")
    if not path:
        with open("/etc/journey-git/env", encoding="utf-8") as f:
            path = f.read().strip().removeprefix("STATE=")
    return path


def keys():
    try:
        with open(os.path.join(state(), "keys.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def save(rows):
    path = os.path.join(state(), "keys.json")
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(rows, f)
    os.chmod(path + ".new", 0o644)
    os.replace(path + ".new", path)


class Api(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, status, body=None):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-OAuth-Scopes", "admin:public_key, read:org, repo")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with open(os.path.join(state(), "token"), encoding="utf-8") as f:
            token = f.read().strip()
        if self.headers.get("Authorization") not in (f"token {token}", f"Bearer {token}"):
            return self.reply(401, {"message": "Bad credentials"})
        path, repo = self.path.split("?")[0], "/repos/" + SLUG
        this = {"id": 1, "name": "server", "full_name": SLUG, "private": True, "default_branch": "main",
                "owner": {"login": "clinic"}, "permissions": {"admin": True, "push": True, "pull": True}}
        if self.command == "GET" and path == "/":
            return self.reply(200, {})
        if self.command == "GET" and path == "/user":
            return self.reply(200, {"login": "clinic-owner", "id": 1})
        if self.command == "GET" and path == repo:
            return self.reply(200, this)
        if self.command == "GET" and path == repo + "/branches/main":
            return self.reply(200, {"name": "main", "protected": False})
        if self.command == "GET" and path == repo + "/keys":
            return self.reply(200, [k for k in keys() if k["id"] > 0])
        if self.command == "POST" and path == repo + "/keys":
            want, rows = json.loads(body), keys()
            key = " ".join(want["key"].split()[:2])
            if any(k["key"] == key for k in rows):
                return self.reply(422, {"message": "Validation Failed", "errors": [{"message": "key is already in use"}]})
            row = {"id": max([k["id"] for k in rows] + [100]) + 1, "title": want.get("title", ""), "key": key,
                   "read_only": bool(want.get("read_only", False)), "verified": True}
            save(rows + [row])
            return self.reply(201, row)
        one = re.fullmatch(re.escape(repo) + r"/keys/(\d+)", path)
        if one and self.command in ("GET", "DELETE"):
            rows = keys()
            found = [k for k in rows if k["id"] == int(one[1])]
            if not found:
                return self.reply(404, {"message": "Not Found"})
            if self.command == "DELETE":
                save([k for k in rows if k not in found])
                return self.reply(204)
            return self.reply(200, found[0])
        if self.command == "POST" and path == "/graphql":
            query = json.loads(body).get("query", "")
            if "viewer" in query and "repository" not in query:
                return self.reply(200, {"data": {"viewer": {"login": "clinic-owner"}}})
            if re.search(r"query RepositoryInfo\b", query):
                return self.reply(200, {"data": {"repository": {
                    "id": "R_1", "name": "server", "nameWithOwner": SLUG, "url": "https://github.com/" + SLUG,
                    "sshUrl": f"git@github.com:{SLUG}.git", "owner": {"login": "clinic"}, "isPrivate": True, "hasWikiEnabled": False,
                    "hasIssuesEnabled": True, "description": "", "parent": None, "viewerPermission": "ADMIN",
                    "defaultBranchRef": {"name": "main"}, "mergeCommitAllowed": True, "rebaseMergeAllowed": True, "squashMergeAllowed": True}}})
            print("UNEXPECTED graphql", " ".join(query.split())[:300], flush=True)
            return self.reply(200, {"errors": [{"message": "the journey has no answer to this query"}]})
        print("UNEXPECTED", self.command, path, flush=True)
        return self.reply(404, {"message": "Not Found"})

    do_GET = do_POST = do_DELETE = do_PATCH = do_PUT = answer

    def log_message(self, form, *args):
        print(form % args, flush=True)


class Machine(http.server.BaseHTTPRequestHandler):
    """Git's own server for one public repository, which nobody can write to."""
    protocol_version = "HTTP/1.1"
    repository = ""

    def answer(self):
        path, _, query = self.path.partition("?")
        m = re.fullmatch(r"/backbar-dev/machine(?:\.git)?(/info/refs|/git-upload-pack)", path)
        if not m or "receive-pack" in query:
            print("UNEXPECTED", self.command, path, flush=True)
            self.send_error(403)
            return
        env = {"PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": self.repository, "GIT_HTTP_EXPORT_ALL": "1", "PATH_INFO": m[1], "REQUEST_METHOD": self.command,
               "QUERY_STRING": query, "CONTENT_TYPE": self.headers.get("Content-Type", ""), "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
               "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""), "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            body = b""
            while size := int(self.rfile.readline().split(b";")[0], 16):
                body += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
        else:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        env["CONTENT_LENGTH"] = str(len(body))
        head, _, data = subprocess.run(["git", "http-backend"], input=body, env=env, stdout=subprocess.PIPE, check=False).stdout.partition(b"\r\n\r\n")
        fields = [ln.split(": ", 1) for ln in head.decode().split("\r\n") if ": " in ln]
        self.send_response(int(dict(fields).get("Status", "200").split()[0]))
        for name, value in fields:
            if name not in ("Status", "Content-Length"):
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = answer

    def log_message(self, form, *args):
        print(form % args, flush=True)


def key(kind, blob):
    for k in keys():
        if k["key"] == f"{kind} {blob}":
            access = "read" if k["read_only"] else "write"
            print(f'restrict,command="/usr/local/sbin/journey-github serve key-{k["id"]} {access}" {kind} {blob}')


def serve(name, access):
    asked = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if not asked:
        sys.exit("Hi clinic-owner! You've successfully authenticated, but GitHub does not provide shell access.")
    m = re.fullmatch(r"(git-upload-pack|git-receive-pack) '/?" + re.escape(SLUG) + r"(?:\.git)?'", asked)
    if not m:
        with open(os.path.join(state(), "..", "log", "github-git.log"), "a", encoding="utf-8") as f:
            f.write(f"UNEXPECTED {name} {asked[:200]}\n")
        sys.exit("ERROR: Repository not found.")
    if m[1] == "git-receive-pack" and access != "write":
        sys.exit("ERROR: The key you are authenticating with has been marked as read only.")
    os.execvp(m[1], [m[1], os.path.join(state(), "repos", "server.git")])


if __name__ == "__main__":
    if sys.argv[1:2] == ["api"] and len(sys.argv) == 3:
        host, port = sys.argv[2].rsplit(":", 1)
        http.server.ThreadingHTTPServer((host, int(port)), Api).serve_forever()
    elif sys.argv[1:2] == ["machine"] and len(sys.argv) == 4:
        host, port = sys.argv[2].rsplit(":", 1)
        Machine.repository = sys.argv[3]
        http.server.ThreadingHTTPServer((host, int(port)), Machine).serve_forever()
    elif sys.argv[1:2] == ["key"] and len(sys.argv) == 4:
        key(*sys.argv[2:])
    elif sys.argv[1:2] == ["serve"] and len(sys.argv) == 4:
        serve(*sys.argv[2:])
    else:
        sys.exit(__doc__)
