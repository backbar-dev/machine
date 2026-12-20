#!/usr/bin/env python3
"""inventory-to-ini.py — write a temporary INI ansible/hosts from the tracked inventory.

Usage: inventory-to-ini.py INVENTORY_YML SECRETS_DOTENV OUT [--set NAME=VALUE]...

restore.sh and the provisioning helpers read ansible/hosts as INI. A server
whose inventory is tracked (ansible/inventory.yml, docs/05 "Where the
inventory lives") keeps its secret variables in secrets/host/vars.env.sops;
the caller decrypts that file to SECRETS_DOTENV (or passes /dev/null) and this
script merges both into OUT, mode 0600, with every variable on the host line
so that it keeps host-variable precedence (a [servers:vars] group variable is
outranked by the scaffold's playbook group_vars).

--set NAME=VALUE overrides one variable in OUT only; the tracked inventory is
not changed. restore.sh --real uses it to set vps_drill_box=false explicitly
(docs/09). VALUE true or false becomes a boolean. A name that starts with
ansible_ may not be overridden, so the connection always comes from the
inventory.

The output holds secrets: it is gitignored, and the caller removes it once the
rebuild is done. Nothing is printed but the path and the counts.
"""
import json
import os
import re
import shlex
import sys

try:
    import yaml
except ImportError:
    sys.exit("inventory-to-ini: PyYAML is not installed (pip install pyyaml)")

NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


def die(msg):
    sys.exit(f"inventory-to-ini: {msg}")


def main(argv):
    if "--rebuild" in argv:
        die("--rebuild is retired: restore.sh builds onto the release tree with the inventory as it stands (docs/09)")
    overrides, args = {}, []
    it = iter(argv)
    for a in it:
        if a == "--set":
            pair = next(it, None)
            if pair is None or "=" not in pair:
                die("--set needs NAME=VALUE")
            name, value = pair.split("=", 1)
            if not NAME.match(name) or name.startswith("ansible_"):
                die(f"--set: {name!r} may not be overridden")
            overrides[name] = {"true": True, "false": False}.get(value, value)
        else:
            args.append(a)
    if len(args) != 3:
        die(__doc__.strip().splitlines()[2])
    inv_path, secrets_path, out_path = args

    data = yaml.safe_load(open(inv_path)) or {}
    hosts = (((data.get("all") or {}).get("children") or {}).get("servers") or {}).get("hosts") or {}
    if len(hosts) != 1:
        die(f"{inv_path} must list exactly one host under all.children.servers.hosts")
    (host, hostvars), = hosts.items()
    hostvars = dict(hostvars or {})

    secrets = {}
    for line in open(secrets_path).read().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or not NAME.match(name):
            die(f"{secrets_path}: a line that is not name=value")
        if name.startswith(("ansible_", "vps_")):
            die(f"{secrets_path}: {name} may not come from the secrets file")
        if name in hostvars:
            die(f"{name} is set both in {inv_path} and in the secrets file")
        secrets[name] = value
    hostvars.update(secrets)

    hostvars.update(overrides)

    tokens = [host]
    for name, value in hostvars.items():
        if not NAME.match(name):
            die(f"{name!r} is not a variable name")
        if name == "notify_heartbeat_cloudwatch" and str(value).strip().lower() in ("true", "yes", "1", "on"):
            # Match check-inventory.sh before provision.sh reads the flag.
            text = "true"
        elif isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, (int, float)):
            text = str(value)
        elif isinstance(value, str):
            text = value
        else:
            text = json.dumps(value)  # lists: Ansible reads a quoted literal back as a list
        tokens.append(f"{name}={shlex.quote(text)}")

    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Written by inventory-to-ini.py from ansible/inventory.yml and\n")
        f.write("# secrets/host/vars.env.sops. Holds secrets; do not commit it.\n")
        f.write("[servers]\n" + " ".join(tokens) + "\n")
    os.chmod(out_path, 0o600)
    print(f"inventory-to-ini: wrote {out_path} for {host} ({len(hostvars)} variables, "
          f"{len(secrets)} from the secrets file{f', {len(overrides)} set for this run' if overrides else ''})")


if __name__ == "__main__":
    main(sys.argv[1:])
