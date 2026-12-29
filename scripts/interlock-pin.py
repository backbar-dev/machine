#!/usr/bin/env python3
"""Print the Interlock commit that Machine pins.

    python3 scripts/interlock-pin.py

Fails when the new server seed, the containment fixture or the security lab
names another commit than pins/interlock.json.
"""

import json
import re
from pathlib import Path


def pinned_interlock(machine: Path) -> str:
    """One reviewed CI suite, fixture image and guard contract."""
    data = json.loads((machine / "pins/interlock.json").read_text())
    pin, digest, version = data["commit"], data["image_digest"], data["guard_contract"]
    if not (re.fullmatch("[0-9a-f]{40}", pin) and re.fullmatch("sha256:[0-9a-f]{64}", digest)
            and type(version) is int and version > 0):
        raise SystemExit("interlock-pin: invalid pins/interlock.json")

    def line(path, prefix):
        matches = [s.strip() for s in (machine / path).read_text().splitlines() if s.strip().startswith(prefix)]
        if len(matches) != 1:
            raise SystemExit(f"interlock-pin: expected one {prefix} in {path}")
        return matches[0]

    seed = "server-files/.scaffold-server.yml"
    if (line(seed, "gateway_repo:") != "gateway_repo: backbar-dev/interlock"
            or line(seed, "gateway_ref:") != f"gateway_ref: {pin}"):
        raise SystemExit(f"interlock-pin: {seed} must select Interlock at {pin}")
    fixture = "scripts/containment/fixture/apps/auth/docker-compose.yml"
    if line(fixture, "image:") != f"image: ghcr.io/backbar-dev/interlock:sha-{pin}@{digest}":
        raise SystemExit(f"interlock-pin: {fixture} must use the pinned Interlock image")
    module = "scripts/security-lab/labctl/go.mod"
    if not line(module, "require github.com/backbar-dev/interlock ").endswith("-" + pin[:12]):
        raise SystemExit(f"interlock-pin: {module} must use Interlock at {pin}")
    sources = "scripts/containment/sources.tsv"
    row = line(sources, "apps/auth/auth.caddy\t").split("\t")
    url = f"https://raw.githubusercontent.com/backbar-dev/interlock/{pin}/deploy/auth.caddy"
    if len(row) != 3 or row[1] != url or not re.fullmatch("[0-9a-f]{64}", row[2]):
        raise SystemExit(f"interlock-pin: {sources} must use the catalogue at {pin}")
    return pin


if __name__ == "__main__":
    print(pinned_interlock(Path(__file__).resolve().parent.parent))
