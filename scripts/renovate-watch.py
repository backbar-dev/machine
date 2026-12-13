#!/usr/bin/env python3
"""renovate-watch.py -- say so when Renovate has stopped running.

Renovate runs from a scheduled GitHub Actions workflow in the private
repository "runner" in scripts/renovate-watch.json. A scheduled workflow
that GitHub does not start leaves no failed run to alert on, so this check
looks for the absence: it exits 1, and prints what is stale and since when,
when

  - the runner's heartbeat is older than runner_max_hours hours. At the end
    of each successful run the runner force-updates the branch
    "heartbeat_branch" of "heartbeat_repo" (a public repository) with one
    commit, and this reads that commit's date. A missing branch counts as
    stale. No token is needed;
  - a listed platform repository has had neither a pull request from a
    Renovate identity nor an update to its Dependency Dashboard issue in
    the last repo_max_days days (a repository younger than that is given
    until it is older), and is not listed under "exempt" (a
    repository name mapped to the reason it needs no Renovate activity).

  renovate-watch.py [--config FILE] [--now ISO8601]

GH_TOKEN should be set (gh is the API client); it only needs to read public
repositories.
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent


def parse(ts):
    return dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def fmt(t):
    return t.strftime("%Y-%m-%d %H:%M UTC")


def gh_json(path, token=None, **params):
    env = dict(os.environ)
    if token:
        env["GH_TOKEN"] = token
    args = ["gh", "api", "-X", "GET", path]
    for k, v in params.items():
        args += ["-f", f"{k}={v}"]
    out = subprocess.run(args, capture_output=True, text=True, env=env)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip()[:300] or "gh api failed")
    return json.loads(out.stdout)


def latest_heartbeat(cfg, api):
    """Date of the heartbeat branch's head commit, or None when the branch is missing."""
    try:
        br = api(f"repos/{cfg['heartbeat_repo']}/branches/{cfg['heartbeat_branch']}", None)
    except RuntimeError as e:
        if "Not Found" in str(e) or "404" in str(e):
            return None
        raise
    return parse(br["commit"]["commit"]["committer"]["date"])


def latest_repo_activity(repo, cfg, api, now):
    """Newest Renovate pull request or Dependency Dashboard update, as (time, what).

    Lists pull requests newest first and stops once they are older than the
    limit, so a repository with many human pull requests is still read fully
    for the window that matters.
    """
    cutoff = now - dt.timedelta(days=cfg["repo_max_days"])
    found = []
    for page in range(1, 11):
        prs = api(f"repos/{repo}/pulls", None, state="all", sort="created",
                  direction="desc", per_page=100, page=page)
        for pr in prs:
            if pr["user"]["login"] in cfg["authors"]:
                found.append((parse(pr["created_at"]), "pull request"))
        if found or len(prs) < 100 or parse(prs[-1]["created_at"]) < cutoff:
            break
    issues = api(f"repos/{repo}/issues", None, state="open", sort="updated",
                 direction="desc", per_page=100)
    for item in issues:
        if "pull_request" not in item and item["title"].strip() == "Dependency Dashboard":
            found.append((parse(item["updated_at"]), "dependency dashboard"))
    return max(found, default=(None, None))


def check(cfg, now, api):
    problems = []
    where = f"{cfg['heartbeat_repo']} branch {cfg['heartbeat_branch']}"
    try:
        last = latest_heartbeat(cfg, api)
    except RuntimeError as e:
        problems.append(f"{cfg['runner']}: its heartbeat cannot be read ({e}).")
    else:
        limit = dt.timedelta(hours=cfg["runner_max_hours"])
        if last is None:
            problems.append(f"{cfg['runner']}: no heartbeat, because {where} does not exist.")
        elif now - last > limit:
            problems.append(
                f"{cfg['runner']}: no heartbeat since {fmt(last)} "
                f"({(now - last).total_seconds() / 3600:.0f} hours ago; the limit is {cfg['runner_max_hours']}).")
    limit = dt.timedelta(days=cfg["repo_max_days"])
    for repo in cfg["repos"]:
        if repo in cfg.get("exempt", {}):
            continue
        try:
            last, what = latest_repo_activity(repo, cfg, api, now)
        except RuntimeError as e:
            problems.append(f"{repo}: its Renovate activity cannot be read ({e}).")
            continue
        if last is None:
            # A repository younger than the window has had no chance yet; once
            # it is older, it has never had Renovate activity since it began.
            try:
                born = parse(api(f"repos/{repo}", None)["created_at"])
            except RuntimeError as e:
                problems.append(f"{repo}: its creation date cannot be read ({e}).")
                continue
            if now - born > limit:
                problems.append(f"{repo}: no Renovate pull request or dashboard activity since it was created on {fmt(born)}.")
        elif now - last > limit:
            problems.append(f"{repo}: no Renovate activity since {fmt(last)} "
                            f"(newest was a {what}; the limit is {cfg['repo_max_days']} days).")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "renovate-watch.json"))
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    cfg = json.loads(pathlib.Path(a.config).read_text())
    now = parse(a.now) if a.now else dt.datetime.now(dt.timezone.utc)
    problems = check(cfg, now, gh_json)
    if problems:
        print("Renovate looks stalled:")
        for p in problems:
            print(f"- {p}")
        return 1
    print("Renovate is running: the runner and every listed repository are within their limits.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
