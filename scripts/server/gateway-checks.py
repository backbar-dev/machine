#!/usr/bin/env python3
"""gateway-checks.py -- keep GitHub's checks of the Interlock commit that a
server runs, so that Monitor can show them.

    python3 scaffold/scripts/server/gateway-checks.py <commit> [--out FILE]

Run it in the server's repository after an update of the gateway, and commit the
file (evidence/gateway-checks.json unless --out names another). <commit> is the
image's label org.opencontainers.image.revision. The script asks GitHub for every
check of that commit and keeps its name, result, times and page. It refuses a
commit whose checks have not all ended.

Monitor marks them as tested on GitHub and not on the server, and shows them only
while the server runs that very commit. It needs the gh program.
"""
import argparse
import json
import os
import re
import subprocess
import sys

REPO = "backbar-dev/interlock"
SCHEMA = "backbar.gateway-checks/1"


def pages(commit):
    out = subprocess.run(["gh", "api", "--paginate", "--slurp", f"repos/{REPO}/commits/{commit}/check-runs?per_page=100"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def keep(answer, commit):
    """The document for the collector, or a SystemExit that says why not."""
    newest = {}
    for page in answer:
        for c in page["check_runs"]:
            if (c.get("app") or {}).get("slug") != "github-actions":
                continue
            if c["head_sha"] != commit:
                sys.exit("gateway-checks: GitHub answered for another commit")
            if c["status"] != "completed":
                sys.exit(f"gateway-checks: the check {c['name']} has not ended yet")
            # A check that was run again counts with its newest run.
            if c["name"] not in newest or c["started_at"] > newest[c["name"]]["started_at"]:
                newest[c["name"]] = c
    if not newest:
        sys.exit("gateway-checks: GitHub has no checks for this commit")
    return {"schema": SCHEMA, "commit": commit, "checks": [
        {"name": n, "result": c["conclusion"], "started": c["started_at"], "completed": c["completed_at"],
         "url": c["html_url"]} for n, c in sorted(newest.items())]}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("commit")
    p.add_argument("--out", default="evidence/gateway-checks.json")
    a = p.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", a.commit):
        sys.exit("gateway-checks: the commit must have 40 characters")
    try:
        doc = keep(pages(a.commit), a.commit)
    except (OSError, subprocess.CalledProcessError) as e:
        sys.exit(f"gateway-checks: GitHub could not be asked: {getattr(e, 'stderr', '') or e}")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    print(f"gateway-checks: kept {len(doc['checks'])} checks in {a.out}")


if __name__ == "__main__":
    main()
