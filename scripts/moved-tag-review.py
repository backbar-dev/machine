#!/usr/bin/env python3
"""moved-tag-review.py -- compare a moved GitHub Actions tag, and escalate one
left unresolved.

A Renovate pull request that changes an action's pinned commit while the
version comment stays the same ("uses: owner/repo@<old> # v7" becoming
"@<new> # v7") means the tag was moved upstream to another commit. Often
that is a maintainer moving a major tag (v7) to a new release; it is also
the pattern of the tj-actions compromise (March 2025). A moved tag is an
exceptional supply-chain signal, so we escalate it (level 4), don't
automate it: Renovate opens the pull request with the "moved-tag" label and
never automerges it (renovate.json5), and this script gives the person who
reads it the facts.

  moved-tag-review.py review REPO PR      comment on the pull request
  moved-tag-review.py overdue REPO DAYS   list moved-tag pull requests open
                                          longer than DAYS, one per line

review reads the pull request's changed lines through the GitHub API (no
code from the pull request is checked out or run) and, for each moved tag,
writes one section of a single comment, which it updates on later runs:

  - the old and new commit, and the comparison between them;
  - whether the new commit is in the history of the action's default branch;
  - which tag the version comment names now points to;
  - whether a release points at the new commit, or its notes mention it.

GH_TOKEN must be set; gh is the API client. Exits 0 when there is nothing to
review.
"""
import calendar
import json
import re
import subprocess
import sys
import time

MARKER = "<!-- moved-tag-review -->"
USES = re.compile(
    r"^[-+]\s*(?:-\s+)?uses:\s*['\"]?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(/[^@\s'\"]*)?@([0-9a-f]{40})['\"]?\s*#\s*(\S+)")


def gh(*args, check=True):
    out = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {out.stderr.strip()[:300]}")
    return out


def api(path, check=False):
    out = gh("api", path, check=check)
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except ValueError:
        return None


def moved_tags(files):
    """Pairs of (action, version, old, new) where the pin moved under one version."""
    found = []
    for f in files:
        removed, added = {}, {}
        for line in (f.get("patch") or "").splitlines():
            m = USES.match(line)
            if not m:
                continue
            action, _, sha, version = m.groups()
            (removed if line.startswith("-") else added).setdefault((action, version), set()).add(sha)
        for key, olds in removed.items():
            for new in added.get(key, set()) - olds:
                for old in olds - added.get(key, set()):
                    item = (key[0], key[1], old, new)
                    if item not in found:
                        found.append(item)
    return found


def tag_commit(action, tag, get=api):
    ref = get(f"repos/{action}/git/ref/tags/{tag}")
    if not ref or "object" not in ref:
        return None
    obj = ref["object"]
    if obj.get("type") == "tag":
        t = get(f"repos/{action}/git/tags/{obj['sha']}")
        return (t or {}).get("object", {}).get("sha")
    return obj.get("sha")


def facts(action, version, old, new, get=api):
    repo = get(f"repos/{action}") or {}
    default = repo.get("default_branch")
    between = get(f"repos/{action}/compare/{old}...{new}") or {}
    on_default = None
    if default:
        cmp = get(f"repos/{action}/compare/{default}...{new}")
        if cmp:
            # "behind" or "identical": the new commit is the default branch's
            # head or one of its ancestors.
            on_default = cmp.get("status") in ("behind", "identical")
    now_points = tag_commit(action, version, get)
    releases = get(f"repos/{action}/releases?per_page=30") or []
    pointing, mentioning = [], []
    for r in releases if isinstance(releases, list) else []:
        name = r.get("tag_name") or ""
        if new in (r.get("body") or "") or new[:7] in (r.get("body") or ""):
            mentioning.append(name)
        if name and (name == version or name.startswith(version + ".")) and tag_commit(action, name, get) == new:
            pointing.append(name)
    return {
        "action": action, "version": version, "old": old, "new": new,
        "default_branch": default, "on_default": on_default,
        "compare_status": between.get("status"), "ahead_by": between.get("ahead_by"),
        "behind_by": between.get("behind_by"),
        "compare_url": f"https://github.com/{action}/compare/{old}...{new}",
        "tag_now": now_points, "releases_pointing": pointing, "releases_mentioning": mentioning,
    }


def yes_no(v):
    return "yes" if v is True else "no" if v is False else "unknown"


def render(all_facts):
    lines = [MARKER, "## A moved GitHub Actions tag",
             "",
             "This pull request moves an action's pinned commit while its version stays the same, "
             "which means the tag was moved upstream. A moved tag is an exceptional supply-chain "
             "signal, so we escalate it (level 4), don't automate it: this pull request is never "
             "merged automatically. Read the comparison below, then merge or close it. If it is "
             "still open after 7 days, an ntfy alert is sent.", ""]
    for f in all_facts:
        warn = []
        if f["on_default"] is not True:
            warn.append("the new commit is not in the default branch's history")
        if f["compare_status"] not in ("ahead",):
            warn.append(f"the new commit is not a descendant of the old one ({f['compare_status'] or 'unknown'})")
        if f["tag_now"] != f["new"]:
            warn.append(f"`{f['version']}` does not point at the new commit now")
        if not f["releases_pointing"] and not f["releases_mentioning"]:
            warn.append("no release points at the new commit or mentions it")
        lines += [
            f"### `{f['action']}` `{f['version']}`",
            "",
            "| Fact | Value |",
            "|---|---|",
            f"| Old commit | `{f['old']}` |",
            f"| New commit | `{f['new']}` |",
            f"| Comparison | [{f['compare_status'] or 'unknown'}, {f['ahead_by']} ahead, "
            f"{f['behind_by']} behind]({f['compare_url']}) |",
            f"| In the history of `{f['default_branch'] or '?'}` | {yes_no(f['on_default'])} |",
            f"| `{f['version']}` points at the new commit now | {yes_no(f['tag_now'] == f['new'] if f['tag_now'] else None)} |",
            f"| Releases at the new commit | {', '.join(f['releases_pointing']) or 'none'} |",
            f"| Release notes that mention it | {', '.join(f['releases_mentioning']) or 'none'} |",
            "",
            ("**Look closely:** " + "; ".join(warn) + "." if warn else
             "The new commit is a descendant of the old one, is on the default branch, and a "
             "release points at it."),
            "",
        ]
    return "\n".join(lines)


def review(repo, number):
    files = []
    out = gh("api", "--paginate", f"repos/{repo}/pulls/{number}/files")
    for chunk in re.split(r"(?<=\])\s*(?=\[)", out.stdout.strip()):
        if chunk:
            files.extend(json.loads(chunk))
    moved = moved_tags(files)
    if not moved:
        print(f"#{number}: no moved tag")
        return 0
    body = render([facts(*m) for m in moved])
    comments = json.loads(gh("api", f"repos/{repo}/issues/{number}/comments?per_page=100").stdout)
    mine = [c for c in comments if MARKER in (c.get("body") or "")]
    if mine:
        gh("api", "--method", "PATCH", f"repos/{repo}/issues/comments/{mine[0]['id']}", "-f", f"body={body}")
    else:
        gh("api", "--method", "POST", f"repos/{repo}/issues/{number}/comments", "-f", f"body={body}")
    print(f"#{number}: compared {len(moved)} moved tag(s)")
    return 0


def overdue(prs, days, now=None):
    now = now or time.time()
    late = []
    for p in prs:
        created = calendar.timegm(time.strptime(p["createdAt"], "%Y-%m-%dT%H:%M:%SZ"))
        age = (now - created) / 86400
        if age > days:
            late.append((p["number"], int(age), p.get("title", ""), p.get("url", "")))
    return late


def main(argv):
    if len(argv) == 3 and argv[0] == "review":
        return review(argv[1], argv[2])
    if len(argv) == 3 and argv[0] == "overdue":
        prs = json.loads(gh("pr", "list", "-R", argv[1], "--label", "moved-tag", "--state", "open",
                            "--json", "number,createdAt,title,url").stdout)
        for n, age, title, url in overdue(prs, float(argv[2])):
            print(f"#{n} has waited {age} days: {title} {url}")
        return 0
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
