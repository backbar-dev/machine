#!/usr/bin/env python3
"""check-renovate-config.py -- hold a Renovate config to two lessons.

  python3 check-renovate-config.py CONFIG [--managed-workflow PATH ...]
                                   [--bumped-workflow PATH ...]
                                   [--scaffold-dir DIR [--fix]]

1. No packageRule that matches digest updates may set minimumReleaseAge,
   unless minimumReleaseAgeBehaviour is "timestamp-optional" (in the rule or
   at the top level), or the rule itself says "timestamp-required". Renovate
   dates a digest only for a version tag on Docker Hub, and under the default
   an age requirement leaves every other digest bump pending for ever. A rule
   that says so itself means it; the third-party digest group froze silently from July to
   September 2026 this way.

2. Each --managed-workflow path must be skipped by the config's ignorePaths.
   The scaffold's workflow copies change only through a scaffold bump and
   check-server-files.sh --fix; a Renovate bump inside one fails the drift
   check instead (the codeql-action bumps of November 2026).

   A workflow that names the scaffold commit in its `uses:` line (the ref
   files in server-files/MANIFEST) is named by --bumped-workflow. The
   scaffold update's post-upgrade step writes that commit, so the config
   must extend the shared preset and keep the Actions manager off the line.

3. GitHub Actions updates are staged (2026-12-07): an action runs with the
   workflow's token and secrets, so a release may automerge only after 14
   days, and a digest update (a moved tag, which cannot be dated) not at
   all. A packageRule that automerges github-actions updates is reported as
   a warning, on stderr, when it covers digest updates or waits less than
   14 days for a release. A warning never fails the check, because the server's Renovate
   config is its own; UPGRADING.md (2026-12-07) gives the rules to use.

4. Renovate must not merge by itself (2026-12-07). Renovate's own run merges
   a pull request marked for automerge once every check it can see has
   passed, which skips Renovate Automerge's REQUIRED_CHECKS. A config that
   automerges anything is warned about, on stderr, unless its top-level
   automergeType is "pr-comment" and no packageRule sets another.

A server extends renovate/server.json5, or server-demo.json5 on the platform's
demo server, as github>backbar-dev/machine//renovate/NAME.json5#TAG.
The checks above judge the config with those presets
applied, so a server that takes its ignorePaths and its Actions rules from the
preset is held to them as before. Three more things are held:

5. A preset the config names that this scaffold does not hold is a problem,
   not something to skip: the config would be judged without rules the server
   expects.

6. Every scaffold preset is named with a release tag (#vYYYY.MM.DD or
   #vYYYY.MM.DD.N), so that a change to a preset reaches a server only when its
   scaffold moves to a release that holds it. A preset that itself extends
   another scaffold preset without a tag is a problem too.

7. With --scaffold-dir, the tag must be the newest release tag the scaffold
   checkout contains (found from the tags the checkout holds, after one
   attempt to fetch them from the repository .gitmodules names). With --fix
   as well, the tag on each scaffold preset is written to that tag. A warning
   on stderr says so when the fetch fails or no tag can be found.

8. With --scaffold-dir, each preset is read at the tag the config names
   (git show TAG:renovate/NAME in the checkout, and the same for any preset it
   extends), because Renovate reads it there. A tag the checkout does not
   hold is a problem.

The config is JSON5 as Renovate writes it: comments and trailing commas are
removed before parsing.
"""
import fnmatch
import json
import os
import pathlib
import re
import runpy
import subprocess
import sys

# The presets this scaffold ships (renovate/*.json5). A server's config names
# one as github>backbar-dev/machine//renovate/NAME.json5, and the checks
# below judge the config as Renovate would assemble it, preset first.
PRESET_DIR = pathlib.Path(__file__).resolve().parents[2] / "renovate"
presets = runpy.run_path(str(pathlib.Path(__file__).resolve().with_name("presets.py")))
server_file = runpy.run_path(str(pathlib.Path(__file__).resolve().with_name("server-file.py")))
PRESET_REF = presets["PRESET_REF"]
strip_json5 = presets["strip_json5"]
release_tag_key = presets["release_tag_key"]
# Lists that Renovate joins rather than replaces when a preset and a config
# both set them (its mergeChildConfig, checked against Renovate 45). Every
# other list, ignorePaths included, is replaced by the config that sets it.
JOINED = ("packageRules", "customManagers")


def read_preset(name, tag, scaffold):
    """The text of a scaffold preset, or None when it is not held.

    With a scaffold checkout and a release tag, the text is the file as the tag
    holds it (git show TAG:renovate/NAME), because Renovate reads the preset at
    that tag, not at the checkout's HEAD. Otherwise it is this scaffold's own
    renovate/ file.
    """
    if scaffold and tag:
        if not release_tag_key(tag):
            return None
        try:
            done = subprocess.run(["git", "-C", scaffold, "show", f"{tag}:renovate/{name}"],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None
    file = PRESET_DIR / name
    return file.read_text(encoding="utf-8") if file.is_file() else None


# A scaffold preset names another in its own folder as "./NAME.json5", which
# Renovate reads at the release tag of the preset that names it.
RELATIVE_REF = re.compile(r"^\./([A-Za-z0-9_-]+\.json5)\Z")
# The shared presets a server extends, exactly one of them.
SERVER_PRESETS = ("server.json5", "server-demo.json5")


def with_presets(config, seen=(), problems=None, scaffold=None, parent_tag=None):
    """The config with the scaffold's presets applied, as Renovate assembles it.

    Each preset named in `extends` is read (see read_preset) and merged beneath the config that names it: a later value
    replaces an earlier one, and the lists in JOINED are joined with the
    preset's entries first; any other list is replaced, as Renovate does.
    Presets that are not this scaffold's
    (config:recommended and the like) are left alone.
    """
    merged = {}
    for ref in as_list(config.get("extends")):
        m = PRESET_REF.match(ref) if isinstance(ref, str) else None
        if seen and not m and isinstance(ref, str) and (rel := RELATIVE_REF.match(ref)):
            name, tag = rel.group(1), parent_tag
        elif m:
            name, tag = m.group(1), m.group(2)
        else:
            continue
        if name in seen:
            continue
        text = read_preset(name, tag, scaffold)
        if text is None:
            if problems is not None:
                at = f" at {tag}" if scaffold and tag and release_tag_key(tag) else ""
                problems.append(
                    f"extends names the scaffold preset {name}, which this scaffold does not "
                    f"hold{at}, so the config would be judged without the rules the server expects from it. "
                    "Move the scaffold to a release that has the preset, or correct the name.")
            continue
        if seen and m and not tag and problems is not None:
            problems.append(
                f"the preset {seen[-1]} extends {name} without a release tag, so it would be "
                "read from the moving main branch beside its pinned parent; name it as \"./"
                f"{name}\" instead.")
        preset = with_presets(json.loads(strip_json5(text)), seen + (name,), problems, scaffold, tag)
        merged = merge_config(merged, preset)
    return merge_config(merged, config)


def merge_config(base, over):
    out = dict(base)
    for key, value in over.items():
        if key == "extends":
            continue
        if key in JOINED:
            out[key] = as_list(base.get(key)) + as_list(value)
        elif isinstance(value, dict) and isinstance(base.get(key), dict):
            out[key] = {**base[key], **value}
        else:
            out[key] = value
    return out


def scaffold_release_tag(scaffold, url=None):
    """The newest release tag contained in the scaffold checkout, or None.

    Tags are not part of a submodule checkout, so one attempt is made to fetch
    them (commit history only, no file contents) from URL, the repository
    .gitmodules names. A failed fetch, offline say, falls back to the tags the
    checkout already holds.
    """
    def git(*args):
        return subprocess.run(["git", "-C", scaffold, *args], capture_output=True, text=True, timeout=180)
    if url:
        try:
            shallow = git("rev-parse", "--is-shallow-repository").stdout.strip() == "true"
            done = git("fetch", "--quiet", "--tags", "--no-recurse-submodules", "--filter=blob:none",
                       *(["--unshallow"] if shallow else []), url)
            failed = done.returncode != 0
        except (OSError, subprocess.SubprocessError):
            failed = True
        if failed:
            print("check-renovate-config: warning: the release tags could not be fetched from "
                  f"{url}, so the scaffold's newest tag is judged from the tags this checkout already "
                  "holds, which may be out of date. Run `git -C scaffold fetch --tags` when the "
                  "network is available.", file=sys.stderr)
    try:
        out = git("tag", "--merged", "HEAD", "--list", "v[0-9]*").stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    tags = [t for t in out if release_tag_key(t)]
    return max(tags, key=release_tag_key) if tags else None


def scaffold_url(scaffold):
    """The https URL of the repository .gitmodules names for the scaffold, or None."""
    root = os.path.dirname(os.path.abspath(scaffold))
    try:
        raw = subprocess.run(["git", "config", "--file", os.path.join(root, ".gitmodules"),
                              "--get", "submodule.scaffold.url"],
                             capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.fullmatch(r"(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?", raw)
    return f"https://github.com/{m.group(1)}" if m else None


def pin_problems(path, raw_config, scaffold_tag):
    """Scaffold presets in the config's own extends that are not pinned to the scaffold's release tag."""
    problems = []
    for ref in as_list(raw_config.get("extends")):
        m = PRESET_REF.match(ref) if isinstance(ref, str) else None
        if not m:
            continue
        name, tag = m.group(1), m.group(2)
        if not tag or not release_tag_key(tag):
            problems.append(
                f"{path}: the preset {name} is named without a release tag"
                + (f" (\"#{tag}\" is not one)" if tag else "")
                + ". A preset read from the moving main branch changes every server at its next "
                "Renovate run; end the line with #" + (scaffold_tag or "vYYYY.MM.DD")
                + " (check-server-files.sh --fix writes it).")
        elif scaffold_tag and tag != scaffold_tag:
            problems.append(
                f"{path}: the preset {name} is pinned to {tag}, but the scaffold is at {scaffold_tag}. "
                f"Change the tag to #{scaffold_tag} (check-server-files.sh --fix writes it).")
    return problems


def write_pins(path, scaffold_tag):
    """Set the release tag on every scaffold preset named in the file; True if it changed.

    check-server-files.sh gives PATH relative to the server repository, its
    working folder. server-file.py refuses a path that is not an ordinary file."""
    text = open(path, encoding="utf-8").read()
    new = re.sub(
        r"(github>backbar-dev/machine//renovate/[A-Za-z0-9_-]+\.json5)(#[^\"'\s]*)?(?=[\"'])",
        lambda m: m.group(1) + "#" + scaffold_tag, text)
    if new == text:
        return False
    root, rel = os.path.split(path) if os.path.isabs(path) else (".", path)
    server_file["write"](root, rel, new.encode("utf-8"))
    return True


# The Machine update path belongs to the shared preset alone: the scaffold
# moves through the preset's own release rule.
MACHINE_DATASOURCES = {"github-releases", "github-tags", "git-refs", "git-tags"}
MACHINE_MANAGERS = {"custom.regex", "regex", "git-submodules"}
MACHINE_NAMES = ("backbar-dev/machine", "scaffold", "https://github.com/backbar-dev/machine",
                 "https://github.com/backbar-dev/machine.git")
MACHINE_TOP_LEVEL = ("git-submodules", "cloneSubmodules", "cloneSubmodulesFilter")


def selector_excludes(values, candidates):
    """True only if a literal or simple glob selector certainly leaves out every candidate."""
    values = as_list(values)
    for value in values:
        # Renovate ignores case in globs. Regex, negation and extended
        # globs (including **/ for zero directories) need its matcher.
        if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9@*_?./:-]+", value)
                or value.startswith("/") or "**/" in value):
            return False
        if any(fnmatch.fnmatchcase(name, value.lower()) for name in candidates):
            return False
    return bool(values)


def extends_local(config):
    return any(isinstance(r, str) and r.startswith("local>") for r in as_list(config.get("extends")))


def machine_override_problems(path, raw_config):
    """The server's own settings that could reach the Machine update or the scaffold.

    Only a server config, one that extends a shared server preset, is held to
    this, and it must extend exactly one of them."""
    problems = []
    shared = [r for r in as_list(raw_config.get("extends"))
              if isinstance(r, str) and (m := PRESET_REF.match(r)) and m.group(1) in SERVER_PRESETS]
    if not shared:
        return problems
    if len(shared) > 1:
        problems.append(f"{path}: extends names {' and '.join(shared)}; a server extends exactly one "
                        "shared preset, server.json5 (server-demo.json5 is for the platform's demo "
                        "server alone), so keep one.")
    # A demo preset extends the standard preset at the same tag.
    # Renovate drops exact ignorePresets matches before applying any rules.
    ignored = as_list(raw_config.get("ignorePresets"))
    overrides = [key for key in MACHINE_TOP_LEVEL if key in raw_config]
    if extends_local(raw_config):
        overrides.append("extends: local>")
    if any(ref in ignored or ref.replace("/server-demo.json5#", "/server.json5#") in ignored for ref in shared):
        overrides.append("ignorePresets")
    for key in overrides:
        problems.append(f'{path}: "{key}" is set by the shared preset alone; remove it, so that '
                        'the scaffold follows Machine releases on the one path (docs/12, '
                        '"How a server follows Machine").')
    for n, rule in enumerate(as_list(raw_config.get("packageRules"))):
        if not isinstance(rule, dict):
            continue
        # A nested preset can add values to a selector before matching.
        if not extends_local(rule) and (
                selector_excludes(rule.get("matchDatasources"), MACHINE_DATASOURCES)
                or selector_excludes(rule.get("matchManagers"), MACHINE_MANAGERS)
                or selector_excludes(rule.get("matchDepNames"), MACHINE_NAMES)
                or selector_excludes(rule.get("matchPackageNames"), MACHINE_NAMES)):
            continue
        label = rule.get("description") or rule.get("groupName") or f"packageRules[{n}]"
        problems.append(f"{path}: the rule '{label}' could match the Machine release or the scaffold, whose "
                        "update and wait belong to the shared preset alone. Narrow it with "
                        "\"matchDatasources\": [\"docker\"] or the image names it is for.")
    return problems


def path_ignored(workflow, pattern):
    """True if an ignorePaths entry covers the workflow, as Renovate reads it."""
    return (workflow == pattern or fnmatch.fnmatch(workflow, pattern)
            or workflow.startswith(pattern.rstrip("/") + "/"))


def resolve(rules, manager, datasource, filename, update_type):
    """The settings Renovate would take from the rules for one dependency; later rules win.

    Only the match keys read here are judged. A rule with any other match key is
    left out, so a narrower rule is never assumed to apply."""
    known = {"matchManagers", "matchDatasources", "matchFileNames", "matchUpdateTypes"}
    out = {}
    for r in rules:
        keys = [k for k in r if k.startswith("match") or k.startswith("exclude")]
        if not keys or any(k not in known for k in keys):
            continue
        if "matchManagers" in r and manager not in as_list(r["matchManagers"]):
            continue
        if "matchDatasources" in r and datasource not in as_list(r["matchDatasources"]):
            continue
        if "matchUpdateTypes" in r and update_type not in as_list(r["matchUpdateTypes"]):
            continue
        if "matchFileNames" in r and not any(path_ignored(filename, f) for f in as_list(r["matchFileNames"])):
            continue
        out.update({k: v for k, v in r.items() if k in ("groupName", "enabled", "automerge")})
    return out


def as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


ACTIONS_MIN_AGE_DAYS = 14
UNIT_DAYS = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365}


def age_days(value):
    """Days in a Renovate age such as "14 days" or "2 weeks"; None if unreadable."""
    if value in (None, ""):
        return 0
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(minute|hour|day|week|month|year)s?\s*", str(value))
    return float(m.group(1)) * UNIT_DAYS[m.group(2)] if m else None


def actions_warnings(path, config):
    """Rules that automerge GitHub Actions updates without the high-risk wait."""
    warnings = []
    top_age = config.get("minimumReleaseAge")
    for n, rule in enumerate(config.get("packageRules") or [], 1):
        if not isinstance(rule, dict) or rule.get("automerge") is not True:
            continue
        if "github-actions" not in as_list(rule.get("matchManagers")):
            continue
        label = rule.get("description") or rule.get("groupName") or f"packageRules[{n - 1}]"
        types = as_list(rule.get("matchUpdateTypes"))
        if not types or {"digest", "pinDigest"} & set(types):
            warnings.append(
                f"{path}: the rule '{label}' automerges GitHub Actions digest updates. "
                "A digest update on an unchanged version is a moved tag, so a person "
                "should read it; set \"automerge\": false for github-actions digest "
                "updates (UPGRADING.md, 2026-12-07).")
        days = age_days(rule.get("minimumReleaseAge", top_age))
        releases = not types or set(types) - {"digest", "pin", "pinDigest"}
        if releases and (days is None or days < ACTIONS_MIN_AGE_DAYS):
            warnings.append(
                f"{path}: the rule '{label}' automerges GitHub Actions updates after "
                f"\"{rule.get('minimumReleaseAge', top_age) or 'no wait'}\". An action runs "
                "with the workflow's token and secrets, so its updates are high risk; "
                f"set \"minimumReleaseAge\": \"{ACTIONS_MIN_AGE_DAYS} days\" or "
                "\"automerge\": false (UPGRADING.md, 2026-12-07).")
    return warnings


def merge_path_warnings(path, config):
    """Configs that let Renovate merge by itself, around the named-check gate."""
    rules = [r for r in config.get("packageRules") or [] if isinstance(r, dict)]
    automerges = config.get("automerge") is True or any(r.get("automerge") is True for r in rules)
    if not automerges:
        return []
    others = [r.get("description") or r.get("groupName") or "a packageRule"
              for r in rules if r.get("automergeType") not in (None, "pr-comment")]
    if config.get("automergeType") == "pr-comment" and not others:
        return []
    where = f" (also set in: {', '.join(others)})" if others else ""
    return [f"{path}: Renovate may merge by itself{where}. Its own run merges once every check it "
            "can see has passed, which skips Renovate Automerge's REQUIRED_CHECKS; set "
            "\"automergeType\": \"pr-comment\" at the top of the config, and in no packageRule "
            "another value, so that only the gate merges (UPGRADING.md, 2026-12-07)."]


# Temporary Theatre migration. Platform retires this entry and the fourth
# manager at the first authenticated protected calendar release. There is no
# command line, repository setting or environment switch. The trusted runner
# must provide a fresh independent observation for the exact staged tree.
THEATRE_PRESET = "dce61b6947d352c0194765c274b772f344894026c72c3cb294187488b7d2253e"
THEATRE_OVERLAY = "eb261dbcaf315e445e5490452242768d4aa9088eed828916cfce98bb1d7844ca"


def theatre_git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "--no-lazy-fetch", "-C", repo, *args],
        timeout=20, env={"PATH": os.environ["PATH"], "GIT_ALLOW_PROTOCOL": "",
                         "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})


def theatre_require(ok, reason):
    if not ok:
        raise ValueError(reason)


def theatre_binding(root):
    import hashlib
    machine = root / "scaffold"
    check = theatre_require
    check(not machine.is_symlink() and machine.is_dir(), "scaffold checkout")
    tree = theatre_git(root, "write-tree").decode().strip()
    sha = theatre_git(machine, "rev-parse", "--verify", "HEAD").decode().strip()
    check(re.fullmatch("[0-9a-f]{40}", sha), "full Machine revision")
    check(theatre_git(root, "ls-tree", tree, "scaffold") ==
          f"160000 commit {sha}\tscaffold\n".encode(), "gitlink differs")
    check(not theatre_git(machine, "status", "--porcelain", "--ignored", "--untracked-files=all"),
          "scaffold checkout changed")
    refs = theatre_git(machine, "for-each-ref", "--format=%(refname)").decode().splitlines()
    check(not any(r.endswith("/" + sha) or
                  (r.startswith("refs/tags/") and release_tag_key(r[10:])) for r in refs),
          "ambiguous revision or local calendar tag")
    check(not theatre_git(root, "diff-files", "--name-only", "--ignore-submodules=none"),
          "unstaged changes")

    def blob(path):
        entry = theatre_git(root, "ls-tree", tree, path)
        check(entry.startswith(b"100644 blob "), "missing or nonregular " + path)
        data = theatre_git(root, "cat-file", "blob", f"{tree}:{path}")
        check((root / path).read_bytes() == data, "checkout differs " + path)
        return data

    check(hashlib.sha256(blob(".gitmodules")).hexdigest() ==
          "2aa9f3512d136ce4f908c972cc060ddab19bf0043eeceb1b207475a690a685c7",
          "expected the non-ring Theatre submodule")
    raw = blob("renovate.json5")
    check(raw.count(sha.encode()) == 1 and
          hashlib.sha256(raw.replace(sha.encode(), b"MACHINE_REVISION")).hexdigest() == THEATRE_OVERLAY,
          "unreviewed Theatre overlay")
    config = json.loads(raw)
    check(config["extends"] == ["config:recommended", f"github>backbar-dev/machine//renovate/server.json5#{sha}"],
          "preset revision mismatch")
    preset = theatre_git(machine, "cat-file", "blob", sha + ":renovate/server.json5")
    check(hashlib.sha256(preset).hexdigest() == THEATRE_PRESET, "unreviewed preset")
    base = json.loads(strip_json5(preset.decode()))
    check("extends" not in base, "nested preset")
    merged = merge_config(base, config)
    callers = [".github/workflows/" + name + ".yml" for name in ("ci", "secret-scan")]
    gate = ".github/workflows/renovate-automerge.yml"
    check(hashlib.sha256(blob(gate)).hexdigest() ==
          "4a0624715753741dd32bcb6d8d66395d40d2f6e3adf8ff3170613a6d191fcd9e",
          "merge gate changed")
    for path in callers + [gate]:
        source = theatre_git(machine, "cat-file", "blob", sha + ":server-files/" + path)
        if path in callers:
            check(source.count(b"SCAFFOLD_COMMIT") == 1, "caller shape")
            source = source.replace(b"SCAFFOLD_REPO", b"backbar-dev/machine").replace(
                b"SCAFFOLD_COMMIT", sha.encode())
        check(blob(path) == source, "noncanonical " + path)
    for path in [".gitmodules", *callers, "renovate.json5"]:
        manager = "git-submodules" if path == ".gitmodules" else "custom.regex"
        rule = resolve(merged["packageRules"], manager, "git-refs", path, "digest")
        check(rule.get("groupName") == "scaffold" and rule.get("enabled") is not False
              and rule.get("automerge") is True and not any(
                  path_ignored(path, p) for p in merged["ignorePaths"]), "split or hidden update")
    check(gitmodules_visible(merged) and not merge_path_warnings("renovate.json5", merged),
          "merge path")
    return tree, sha, config, merged, callers


def check_theatre(root, observe):
    """Only a trusted external caller may supply observe. No default authority.

    The observer must check current independent records outside the candidate,
    including permanent closure after first protected calendar release. It must
    bind the actual fetched preset, complete grouped plan and reviewed tree.
    A passing configuration check does not authorise a merge or replace CI.
    """
    try:
        tree, sha, raw, merged, callers = theatre_binding(pathlib.Path(root).resolve())
        managed = [".github/workflows/" + n + ".yml" for n in
                   ("deploy-ping", "codeql", "scorecard", "update-pipeline-freshness")]
        if check_policy("renovate.json5", raw, merged, managed, callers, False, []):
            return 1
        # A trusted, out-of-checkout operator must authenticate this fresh
        # response, including a non-rewindable first-release record. Neither
        # the checkout nor this checker can attest that a release never existed.
        challenge = os.urandom(32).hex()
        answer = observe(tree, sha, challenge)
        theatre_require(type(answer) is dict, "no independent evidence")
        previous = answer.get("previous_group_revision")
        theatre_require(isinstance(previous, str) and re.fullmatch("[0-9a-f]{40}", previous)
                        and previous not in (sha, "0" * 40), "no distinct reviewed base")
        targets = [".gitmodules", *callers, "renovate.json5"]
        plan = [{"path": target, "group": "scaffold", "from": previous, "to": sha,
                 "writer": "git-submodules" if target == ".gitmodules" else "custom.regex"}
                for target in targets]
        expected = {
            "challenge": challenge, "resolved_default_head": sha,
            "previous_group_revision": previous,
            "first_protected_calendar_tag": "never-issued",
            "repository": "backbar-dev/theatre", "theatre_tree": tree,
            "machine": "backbar-dev/machine", "verified_main": sha,
            "verified_signed_commit": sha, "anonymous_machine": sha,
            "default_branch": "main", "fetched_preset_sha256": THEATRE_PRESET,
            "window": "approved-before-first-release", "calendar_releases": "never",
            "ring": "none", "resolution": "unambiguous", "reviewed_tree": tree,
            "grouped_digest_plan": plan,
        }
        theatre_require(answer == expected, "missing or inconsistent independent evidence")
        theatre_require(theatre_binding(pathlib.Path(root).resolve())[:2] == (tree, sha),
                        "checkout changed during observation")
    except (ValueError, KeyError, OSError, TypeError, subprocess.SubprocessError) as exc:
        print(f"check-renovate-config: Theatre held ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if argv else 2
    path, rest = argv[0], argv[1:]
    managed, bumped = [], []
    scaffold_dir, fix = None, False
    while rest:
        if rest[0] == "--managed-workflow" and len(rest) > 1:
            managed.append(rest[1])
            rest = rest[2:]
        elif rest[0] == "--bumped-workflow" and len(rest) > 1:
            bumped.append(rest[1])
            rest = rest[2:]
        elif rest[0] == "--scaffold-dir" and len(rest) > 1:
            scaffold_dir = rest[1]
            rest = rest[2:]
        elif rest[0] == "--fix":
            fix = True
            rest = rest[1:]
        else:
            print(f"check-renovate-config: unknown argument {rest[0]}", file=sys.stderr)
            return 2
    try:
        raw_config = json.loads(strip_json5(pathlib.Path(path).read_text(encoding="utf-8")))
        scaffold_tag = scaffold_release_tag(scaffold_dir, scaffold_url(scaffold_dir)) if scaffold_dir else None
        if fix and scaffold_tag and write_pins(path, scaffold_tag):
            print(f"check-renovate-config: set the preset tag in {path} to {scaffold_tag}")
            raw_config = json.loads(strip_json5(pathlib.Path(path).read_text(encoding="utf-8")))
        preset_problems = []
        config = with_presets(raw_config, (), preset_problems, scaffold_dir if scaffold_tag else None)
    except server_file["Refused"] as exc:
        print(f"check-renovate-config: refused: {exc}; put an ordinary file there, then run this check again.")
        return 1
    except (OSError, ValueError) as exc:
        print(f"check-renovate-config: {path} could not be read as JSON5 ({exc}); "
              "correct the syntax, then run this check again.")
        return 1

    problems = [f"{path}: {p}" for p in preset_problems]
    problems += pin_problems(path, raw_config, scaffold_tag)
    problems += machine_override_problems(path, raw_config)
    if scaffold_dir and not scaffold_tag and any(
            isinstance(r, str) and PRESET_REF.match(r) for r in as_list(raw_config.get("extends"))):
        print("check-renovate-config: warning: no release tag could be read from the scaffold "
              "checkout, so the tag on the Renovate preset was checked for its format only, and the "
              "preset was read from this scaffold's working tree, not at its tag. Run `git -C scaffold "
              "fetch --tags`, then this check again.", file=sys.stderr)
    return check_policy(path, raw_config, config, managed, bumped, ring, problems)


def check_policy(path, raw_config, config, managed, bumped, ring, problems):
    top_behaviour = config.get("minimumReleaseAgeBehaviour")
    for n, rule in enumerate(config.get("packageRules") or [], 1):
        if not isinstance(rule, dict):
            continue
        types = as_list(rule.get("matchUpdateTypes"))
        age = rule.get("minimumReleaseAge")
        behaviour = rule.get("minimumReleaseAgeBehaviour", top_behaviour)
        if ("digest" in types and age not in (None, "", "0", "0 days")
                and behaviour != "timestamp-optional"
                and rule.get("minimumReleaseAgeBehaviour") != "timestamp-required"):
            label = rule.get("description") or rule.get("groupName") or f"packageRules[{n - 1}]"
            problems.append(
                f"{path}: the rule '{label}' matches digest updates and sets "
                f"minimumReleaseAge \"{age}\". Renovate cannot date every digest, so a "
                "bump could wait for ever; remove minimumReleaseAge from that rule, "
                "or set \"minimumReleaseAgeBehaviour\": \"timestamp-optional\" at "
                "the top of the config. A rule that is meant to hold them says "
                "\"timestamp-required\" itself.")

    ignored = [p for p in as_list(config.get("ignorePaths")) if isinstance(p, str)]
    for wf in managed:
        if not any(path_ignored(wf, p) for p in ignored):
            problems.append(
                f"{path}: ignorePaths does not list \"{wf}\". That workflow is the "
                "scaffold's managed copy, and a Renovate bump inside it fails the "
                "shared-files drift check; add \"" + wf + "\" to ignorePaths "
                "(the scaffold keeps its action digests current).")

    if bumped and not any(isinstance(r, str) and PRESET_REF.match(r) for r in as_list(raw_config.get("extends"))):
        problems.append(
            f"{path}: this config does not extend the shared preset. The scaffold update "
            "comes from the preset's rule on the Machine release tag, so extend "
            "github>backbar-dev/machine//renovate/server.json5#TAG (docs/12, "
            "\"Moving a server to the preset\").")
    for wf in bumped:
        rules = [r for r in as_list(config.get("packageRules")) if isinstance(r, dict)]
        gha = resolve(rules, "github-actions", "github-tags", wf, "digest")
        if gha.get("enabled") is not False:
            problems.append(
                f"{path}: the Actions manager is not disabled for \"{wf}\", so a rule of this config "
                "could edit the commit on the same line; keep the preset's rule that disables it.")

    for w in actions_warnings(path, config) + merge_path_warnings(path, config):
        print(f"check-renovate-config: warning: {w}", file=sys.stderr)
    for p in problems:
        print(f"check-renovate-config: {p}")
    if problems:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
