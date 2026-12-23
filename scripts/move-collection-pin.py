#!/usr/bin/env python3
"""Move one Ansible collection to another version.

    move-collection-pin.py NAME VERSION

Downloads the archive from Galaxy, prints the old and the new checksum, and
replaces the file and its pins. It commits nothing: a person reviews the change
(docs/12, "Moving an Ansible collection").
"""
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GALAXY = "https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/collections/artifacts"


def move(root, name, version, data):
    folder = root / "ansible/roles/host-apply/files/collections"
    sums = folder / "SHA256SUMS"
    prefix = name.replace(".", "-") + "-"
    old = [line for line in sums.read_text().splitlines() if re.search(rf"  {re.escape(prefix)}\d[^ ]*\.tar\.gz$", line)]
    if len(old) != 1:
        sys.exit(f"move-collection-pin: {name} is not one of the collections in {sums}")
    before, old_file = old[0].split()
    old_version = old_file[len(prefix):-len(".tar.gz")]
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        info = json.load(tar.extractfile("MANIFEST.json"))["collection_info"]
        licences = [n for n in tar.getnames() if re.match(r"(\./)?(COPYING|LICEN[CS]E)", n)]
    if (f"{info['namespace']}.{info['name']}", info["version"]) != (name, version):
        sys.exit(f"move-collection-pin: the archive holds {info['namespace']}.{info['name']} {info['version']}")
    if not licences:
        sys.exit("move-collection-pin: the archive holds no licence")
    after = hashlib.sha256(data).hexdigest()
    print(f"{name}\n  old  {old_version}  {before}\n  new  {version}  {after}\n"
          f"  licences: {', '.join(info.get('license') or licences)}\n  needs: {info.get('dependencies') or 'nothing'}")
    new_file = f"{prefix}{version}.tar.gz"
    (folder / old_file).unlink()
    (folder / new_file).write_bytes(data)
    sums.write_text(sums.read_text().replace(old[0], f"{after}  {new_file}"))
    pin = re.compile(rf'(- name: {re.escape(name)}\n\s*version: "){re.escape(old_version)}(")')
    for path in ("ansible/requirements.yml", "molecule/requirements.yml", "ansible/roles/host-apply/defaults/main.yml"):
        path = root / path
        path.write_text(pin.sub(rf"\g<1>{version}\2", path.read_text()).replace(before, after))


def main():
    if len(sys.argv) != 3 or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", sys.argv[1]) \
            or not re.fullmatch(r"\d+\.\d+\.\d+", sys.argv[2]):
        sys.exit("usage: move-collection-pin.py NAME VERSION")
    name, version = sys.argv[1:]
    with urllib.request.urlopen(f"{GALAXY}/{name.replace('.', '-')}-{version}.tar.gz", timeout=120) as r:
        data = r.read()
    move(ROOT, name, version, data)
    print("Read the collection's changelog, run python3 scripts/check-scaffold-invariants.py, and commit the change.")


if __name__ == "__main__":
    main()
