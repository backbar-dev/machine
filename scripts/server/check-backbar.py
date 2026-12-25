#!/usr/bin/env python3
"""check-backbar.py -- check each copy's backbar.yaml and backbar-decisions.yaml.

A copy of an app lives in apps/<copy>/ of a server repo, with the app's
backbar.yaml and the server's backbar-decisions.yaml beside it
(scaffold/spec/backbar-yaml/v1/README.md). This check reads both strictly,
validates each against its schema, and makes the checks the definition marks
Tool check: within backbar.yaml, across the two files (an ask without a
grant, a grant without an ask) and against the server (its data class, the
subdomains and copies already on it).

    python3 scaffold/scripts/server/check-backbar.py              every copy in apps/
    python3 scaffold/scripts/server/check-backbar.py COPY...      the named copies
    python3 scaffold/scripts/server/check-backbar.py --files backbar.yaml [backbar-decisions.yaml]
                                                                  two files, without a server

Exit status: 0 when every copy passes, 1 when one is refused (each refusal is
printed), 2 when the check cannot run.
"""
import argparse
import importlib.util
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # a release stays as its manifest lists it


def load_lib():
    path = Path(__file__).resolve().parent / "backbarlib.py"
    spec = importlib.util.spec_from_file_location("backbarlib", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("copies", nargs="*", help="copies under apps/ (default: every folder with a backbar.yaml)")
    ap.add_argument("--root", default=".", help="the server repo (default: the current directory)")
    ap.add_argument("--files", nargs="+", metavar="FILE", help="backbar.yaml and, optionally, its decisions file")
    args = ap.parse_args(argv)
    lib = load_lib()
    try:
        validator = lib.Validator()
    except (OSError, ValueError) as e:
        print(f"check-backbar: the schemas cannot be read: {e}", file=sys.stderr)
        return 2
    if args.files:
        if len(args.files) > 2 or args.copies:
            ap.error("--files takes backbar.yaml and at most one decisions file, and no copies")
        copies = [lib.check_files(Path(args.files[0]), Path(args.files[1]) if len(args.files) == 2 else None,
                                  validator)]
    else:
        root = Path(args.root).resolve()
        names = args.copies or lib.declared_copies(root)
        if not names:
            print("check-backbar: no copy in apps/ has a backbar.yaml.")
            return 0
        copies = [lib.check_copy(root, n, validator) for n in names]
    refused = 0
    for c in copies:
        name = c.name
        if not name and args.files:
            name = lib.clean(args.files[0])
        if c.ok:
            print(f"check-backbar: {name}: OK")
            continue
        refused += 1
        for e in c.errors:
            print(f"check-backbar: refused: {name}: {lib.clean(e)}")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
