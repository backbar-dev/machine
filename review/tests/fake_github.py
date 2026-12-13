#!/usr/bin/env python3
"""A small fake of the GitHub API for the review runner's tests.

It serves only what run-review calls, keeps every request it receives, and
spends nothing. Run it by hand with:

    python3 fake_github.py SCENARIO.json

where the scenario is the JSON form of the keyword arguments of FakeGitHub.
It prints the URL to pass as --api-url and serves until interrupted.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

APP_ID = 4242


class FakeGitHub:
    def __init__(self, repo="o/r", prs=None, tier_files=None, check_runs=None, move_head_after=None):
        """prs: {number: {state, draft, head_sha, base_sha, files: [names or {filename, previous_filename}], commits: [shas]}}
        tier_files: {ref sha: text of .backbar/review-tiers at that commit}; a missing ref answers 404.
        check_runs: existing check runs, each {sha, status, conclusion, title, text, started_at, app_id}.
        move_head_after: {number: (count, new_sha)} - the pull request's head moves after that many reads of it."""
        self.repo = repo
        self.prs = {int(k): v for k, v in (prs or {}).items()}
        self.tier_files = tier_files or {}
        self.requests: list[dict] = []
        self.runs: list[dict] = []
        self.next_id = 100
        self.reads: dict[int, int] = {}
        self.move_head_after = {int(k): v for k, v in (move_head_after or {}).items()}
        for r in check_runs or []:
            self.add_run(**r)
        self.server = None

    def add_run(self, sha, status="completed", conclusion="failure", title="", text="", started_at=None, app_id=APP_ID):
        self.next_id += 1
        run = {"id": self.next_id, "head_sha": sha, "name": "independent-review", "status": status,
               "conclusion": conclusion, "started_at": started_at, "app": {"id": app_id},
               "output": {"title": title, "text": text, "summary": ""}}
        self.runs.append(run)
        return run

    # -- serving
    def start(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self, method):
                url = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                fake.requests.append({"method": method, "path": url.path, "query": parse_qs(url.query),
                                      "body": body, "auth": self.headers.get("Authorization", "")})
                status, payload, raw = fake.route(method, url.path, parse_qs(url.query), body)
                data = payload.encode() if raw else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/plain" if raw else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._go("GET")

            def do_POST(self):
                self._go("POST")

            def do_PATCH(self):
                self._go("PATCH")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()

    def posted(self):
        """The check-run writes, in order."""
        return [r for r in self.requests if r["method"] in ("POST", "PATCH") and "/check-runs" in r["path"]]

    # -- routes
    def route(self, method, path, query, body):
        repo = re.escape(self.repo)
        if m := re.fullmatch(rf"/repos/{repo}/installation", path):
            return 200, {"id": 99}, False
        if path == "/app/installations/99/access_tokens" and method == "POST":
            return 201, {"token": "ghs_faketoken"}, False
        if m := re.fullmatch(rf"/repos/{repo}/pulls", path):
            return 200, self._page([self._pull(n) for n in sorted(self.prs)], query), False
        if m := re.fullmatch(rf"/repos/{repo}/pulls/(\d+)", path):
            n = int(m.group(1))
            self.reads[n] = self.reads.get(n, 0) + 1
            pull = self._pull(n)
            move = self.move_head_after.get(n)
            if move and self.reads[n] > move[0]:
                self.prs[n]["head_sha"] = move[1]
            return 200, pull, False
        if m := re.fullmatch(rf"/repos/{repo}/pulls/(\d+)/files", path):
            files = [f if isinstance(f, dict) else {"filename": f} for f in self.prs[int(m.group(1))]["files"]]
            return 200, self._page(files, query), False
        if m := re.fullmatch(rf"/repos/{repo}/pulls/(\d+)/commits", path):
            return 200, self._page([{"sha": s} for s in self.prs[int(m.group(1))].get("commits", [])], query), False
        if m := re.fullmatch(rf"/repos/{repo}/contents/(.+)", path):
            ref = query.get("ref", [""])[0]
            text = self.tier_files.get(ref)
            return (200, text, True) if text is not None else (404, {"message": "Not Found"}, False)
        if m := re.fullmatch(rf"/repos/{repo}/commits/([0-9a-f]+)/check-runs", path):
            runs = [r for r in self.runs if r["head_sha"] == m.group(1)]
            return 200, {"total_count": len(runs), "check_runs": runs}, False
        if re.fullmatch(rf"/repos/{repo}/check-runs", path) and method == "POST":
            run = self.add_run(body["head_sha"], body.get("status", "completed"), body.get("conclusion"),
                               (body.get("output") or {}).get("title", ""), (body.get("output") or {}).get("text", ""),
                               body.get("started_at"))
            return 201, run, False
        prefix = f"/repos/{self.repo}/check-runs/"
        if method == "PATCH" and path.startswith(prefix) and path[len(prefix):].isdigit():
            rid = int(path[len(prefix):])
            run = next(r for r in self.runs if r["id"] == rid)
            run.update(status=body["status"], conclusion=body["conclusion"])
            run["output"] = body["output"]
            return 200, run, False
        return 404, {"message": f"fake: no route for {method} {path}"}, False

    def _pull(self, n):
        p = self.prs[n]
        return {"number": n, "state": p.get("state", "open"), "draft": p.get("draft", False),
                "head": {"sha": p["head_sha"]}, "base": {"sha": p["base_sha"], "ref": "main"}}

    @staticmethod
    def _page(items, query):
        per = int(query.get("per_page", ["30"])[0])
        page = int(query.get("page", ["1"])[0])
        return items[(page - 1) * per: page * per]


if __name__ == "__main__":
    scenario = json.load(open(sys.argv[1])) if len(sys.argv) > 1 else {}
    fake = FakeGitHub(**scenario)
    print(fake.start(), flush=True)
    threading.Event().wait()
