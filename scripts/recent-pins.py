#!/usr/bin/env python3
"""recent-pins.py FILE IMAGE -- the earlier versions of IMAGE that a server could be running.

Prints, newest first, each version of IMAGE that FILE pinned on main in the
last 90 days, apart from the current one, and the version that was in force
when the 90 days began. A digest that moved under an unchanged tag is the same
version. This repository's history begins on 14 December 2026, so until it
covers the 90 days the versions published before then are added.

A server may skip releases, so an update has to be able to go back to any of
these and not only to the last (docker/tests/test-image-updates.sh, and
design-docs/decisions/unattended-component-updates.md for the 90 days).
"""
import pathlib
import re
import subprocess
import sys
import time

DAYS = 90
BEGAN = 1797206400  # 14 December 2026, UTC
# What each publisher released in the 90 days to the first pins here, and the
# version then in force, newest first.
BEFORE = {
    "caddy": (
        "caddy:2.11.8-alpine@sha256:f6228111e5fafa1a5238258d0858e103f10599b8d1659a146e7726681a002bb9",
        "caddy:2.11.7-alpine@sha256:e70b164da81ef698b3ad19af799ea6086ce6d9e48ed4079eb9fe26f6fbf14ee5",
        "caddy:2.11.6-alpine@sha256:d44355d3c2149dc580ce2cac735955d1c08d3d00882c30489c241aa51a5c10d9",
        "caddy:2.11.4-alpine@sha256:6aeddd44c3078b0f9a35206472a11420648a79c184603ef95957d0a20044cb2b",
    ),
    "nginx": (
        "nginx:1.30.7-alpine-slim@sha256:8c950211a641ec5b23f265450517001f6bcca533666120ebe36cb4cff3d00a55",
        "nginx:1.30.6-alpine-slim@sha256:e2355aa95529a7999dad94ddcb45a8768abf6fb0b204c93b1a3ffce477d7b893",
        "nginx:1.30.5-alpine-slim@sha256:32463212baf0e7d91aded2e9b843a4f2b9e017804b8c9d5bae7b51dcef64389c",
    ),
}


def pins(text, image):
    return sorted(set(re.findall(rf"^ *image: ({re.escape(image)}:[^\s@]+@sha256:[0-9a-f]{{64}})$", text, re.M)))


def recent(root, file, image, now=None):
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout
    if git("rev-parse", "--is-shallow-repository").strip() != "false":
        raise SystemExit("recent-pins: the versions come from history, so the checkout needs fetch-depth: 0")
    current = pins((pathlib.Path(root) / file).read_text(), image)
    if len(current) != 1:
        raise SystemExit(f"recent-pins: {file} must pin one version of {image}")
    seen, found = {current[0].split("@")[0]}, []
    start = (now or time.time()) - DAYS * 86400
    for line in git("log", "--first-parent", "--format=%H %ct", "--", file).splitlines():
        commit, when = line.split()
        if git("ls-tree", commit, "--", file):
            for pin in pins(git("show", f"{commit}:{file}"), image):
                if pin.split("@")[0] not in seen:
                    seen.add(pin.split("@")[0])
                    found.append(pin)
        if int(when) < start:
            break
    # After that, the newest of them stands in while the history has no other.
    before = [p for p in BEFORE[image] if p.split("@")[0] not in seen]
    return found + (before if start < BEGAN else [] if found else before[:1])


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print("\n".join(recent(pathlib.Path(__file__).resolve().parent.parent, *sys.argv[1:])))
