#!/usr/bin/env python3
"""Install the pinned Ansible collections from this repository.

    install-collections.py [--molecule] [-p DIR]

The archives are in ansible/roles/host-apply/files/collections, and each is
checked against SHA256SUMS there before any is installed. Nothing is downloaded:
an archive that is missing or wrong stops the install. --molecule adds the
collections that only Molecule uses. -p names the folder to install into, and
otherwise Ansible's own setting does.
"""
import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r'^\s*- name:\s*(\S+)\s*\n\s*version:\s*"([^"]+)"', re.M)


def archives(root, molecule):
    """The checked archives of the collections that the requirements pin."""
    folder = root / "ansible/roles/host-apply/files/collections"
    lists = [root / "ansible/requirements.yml"] + ([root / "molecule/requirements.yml"] if molecule else [])
    try:
        sums = {name: value for value, name in
                (line.split(None, 1) for line in (folder / "SHA256SUMS").read_text().splitlines())}
        pins = [pin for path in lists for pin in PIN.findall(path.read_text())]
        if not pins:
            sys.exit(f"install-collections: {lists[0]} pins no collection")
        found = []
        for name, version in pins:
            path = folder / f"{name.replace('.', '-')}-{version}.tar.gz"
            if hashlib.sha256(path.read_bytes()).hexdigest() != sums.get(path.name):
                sys.exit(f"install-collections: {path} does not match its checksum in SHA256SUMS, so nothing was "
                         "installed. Restore the file from Git.")
            found.append(str(path))
    except (OSError, ValueError) as e:
        sys.exit(f"install-collections: the collections cannot be read, so nothing was installed: {e}. "
                 "Restore the files from Git.")
    return found


def main():
    p = argparse.ArgumentParser(description="Install the pinned Ansible collections from this repository.")
    p.add_argument("--molecule", action="store_true")
    p.add_argument("-p", dest="folder")
    args = p.parse_args()
    # --no-deps and --offline: only these files, and no question to Galaxy.
    command = ["ansible-galaxy", "collection", "install", "--offline", "--no-deps", "--force",
               *(["-p", args.folder] if args.folder else []), *archives(ROOT, args.molecule)]
    try:
        os.execvp(command[0], command)
    except OSError as e:
        sys.exit(f"install-collections: ansible-galaxy could not be run: {e}")


if __name__ == "__main__":
    main()
