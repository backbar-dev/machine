#!/usr/bin/env python3
"""proof_mcp: the one tool the reviewer has besides reading files.

This is a minimal MCP server over stdio (newline-delimited JSON-RPC) that
exposes a single tool, `run_proof`. It runs inside the reviewer's container and
holds no credential of its own. It does not run anything itself: it writes the
request into the shared folder (PROOF_DIR, default /run/proof) and waits for the
poster, which sits outside the container, to run the command in a separate
throwaway container with no network and no secrets, and to write the answer.

The request is {"command": "...", "files": {"relative/path": "content"}}, and
the answer is {"exit_status": int, "stdout": "...", "stderr": "...",
"timed_out": bool}. Only the standard library is used.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid

PROTOCOL = "2025-06-18"
TOOL = {
    "name": "run_proof",
    "description": (
        "Run a shell command against a fresh copy of the repository at the head commit, in a throwaway "
        "container that has no network, no credentials, a time limit and a memory limit. Use it to run the "
        "repository's tests or a test or exploit you write. Optional `files` adds or replaces files in the "
        "copy first (relative paths). Returns exit_status, stdout, stderr and timed_out."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The shell command, run with sh -c in the repository root."},
            "files": {"type": "object", "additionalProperties": {"type": "string"},
                      "description": "Relative path to file content, written before the command runs."},
        },
        "required": ["command"],
    },
}


def ask_poster(args: dict, proof_dir: str, wait: float) -> dict:
    """Write one request, wait for its answer, return it."""
    name = uuid.uuid4().hex
    tmp = os.path.join(proof_dir, f".req-{name}")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"command": args.get("command"), "files": args.get("files") or {}}, f)
    os.rename(tmp, os.path.join(proof_dir, f"req-{name}.json"))
    answer = os.path.join(proof_dir, f"resp-{name}.json")
    deadline = time.time() + wait
    while time.time() < deadline:
        if os.path.exists(answer):
            with open(answer, encoding="utf-8") as f:
                return json.load(f)
        time.sleep(0.1)
    return {"exit_status": -1, "stdout": "", "stderr": "no answer from the poster", "timed_out": True}


def handle(msg: dict, proof_dir: str, wait: float):
    """Return the JSON-RPC response for one message, or None for a notification."""
    method, ident = msg.get("method"), msg.get("id")
    if ident is None:
        return None
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "proof", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        params = msg.get("params") or {}
        args = params.get("arguments") or {}
        if params.get("name") != "run_proof" or not isinstance(args.get("command"), str) or not args["command"].strip():
            result = {"content": [{"type": "text", "text": "run_proof needs a non-empty command string"}], "isError": True}
        else:
            answer = ask_poster(args, proof_dir, wait)
            result = {"content": [{"type": "text", "text": json.dumps(answer)}], "isError": False}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def main() -> int:
    proof_dir = os.environ.get("PROOF_DIR", "/run/proof")
    wait = float(os.environ.get("PROOF_WAIT", "300"))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle(json.loads(line), proof_dir, wait)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
