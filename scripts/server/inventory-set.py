#!/usr/bin/env python3
"""inventory-set.py — set host variables in the tracked inventory, keeping its comments.

Usage: inventory-set.py INVENTORY_YML NAME=VALUE [NAME=VALUE]...

restore.sh uses it to write a rebuilt box's address into ansible/inventory.yml
and, for a drill, the drill settings (docs/09), in the same signed commit as
the re-key. Only scalar values are written: VALUE true or false becomes a
boolean, a whole number stays a number, and anything else is written as a
quoted string. A variable already on the host is replaced in place, together
with any lines of a value that runs over several lines; a new variable is
added after the host's last variable. The result is read back with PyYAML
and must hold exactly the values asked for, or the file is left unchanged.

Prints the names it changed, never the values, and "unchanged" when the
file already held them.
"""
import json
import os
import re
import sys

try:
    import yaml
except ImportError:
    sys.exit("inventory-set: PyYAML is not installed (pip install pyyaml)")

NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


def die(msg):
    sys.exit(f"inventory-set: {msg}")


def parse_value(text):
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    return text


def render(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return json.dumps(value)  # a JSON string is a valid double-quoted YAML scalar


def host_vars(data):
    hosts = (((data or {}).get("all") or {}).get("children") or {}).get("servers", {}).get("hosts") or {}
    if len(hosts) != 1:
        die("the inventory must list exactly one host under all.children.servers.hosts")
    (host, hv), = hosts.items()
    return host, dict(hv or {})


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def main(argv):
    if len(argv) < 2:
        die(__doc__.strip().splitlines()[2])
    path, pairs = argv[0], argv[1:]
    want = {}
    for p in pairs:
        name, sep, value = p.partition("=")
        if not sep or not NAME.match(name):
            die(f"not NAME=VALUE: {name!r}")
        want[name] = parse_value(value)

    text = open(path, encoding="utf-8").read()
    host, current = host_vars(yaml.safe_load(text))
    if all(name in current and current[name] == v and type(current[name]) is type(v) for name, v in want.items()):
        print("inventory-set: unchanged")
        return

    lines = text.splitlines(keepends=True)
    # Find the host's own line, then the indentation of its variables.
    host_re = re.compile(r"^(\s*)" + re.escape(host) + r"\s*:\s*(#.*)?$")
    starts = [i for i, l in enumerate(lines) if host_re.match(l.rstrip("\n"))]
    if len(starts) != 1:
        die(f"cannot find the line for host {host}")
    h = starts[0]
    host_indent = indent_of(lines[h])
    var_indent, end = None, h + 1
    for i in range(h + 1, len(lines)):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind = indent_of(lines[i])
        if ind <= host_indent:
            break
        if var_indent is None:
            var_indent = ind
        end = i + 1
    if var_indent is None:
        die(f"host {host} has no variables to place new ones beside")

    def var_line(i):
        m = re.match(r"^ {%d}([a-z_][a-z0-9_]*)\s*:" % var_indent, lines[i])
        return m.group(1) if m else None

    changed = []
    for name, value in want.items():
        new_line = " " * var_indent + f"{name}: {render(value)}\n"
        found = None
        for i in range(h + 1, end):
            if var_line(i) == name:
                found = i
                break
        if found is not None:
            # The value may run over the following, deeper-indented lines.
            j = found + 1
            while j < end and (not lines[j].strip() or lines[j].lstrip().startswith("#")
                               or indent_of(lines[j]) > var_indent):
                j += 1
            # Keep trailing blank or comment lines that belong to what follows.
            while j > found + 1 and (not lines[j - 1].strip() or lines[j - 1].lstrip().startswith("#")):
                j -= 1
            lines[found:j] = [new_line]
            end -= (j - found) - 1
        else:
            lines.insert(end, new_line)
            end += 1
        changed.append(name)

    out = "".join(lines)
    _, after = host_vars(yaml.safe_load(out))
    for name, value in want.items():
        if name not in after or after[name] != value or type(after[name]) is not type(value):
            die(f"{name} did not read back as written; the file is unchanged")
    for name, value in current.items():
        if name not in want and after.get(name) != value:
            die(f"{name} changed although it was not asked for; the file is unchanged")

    tmp = path + ".inventory-set.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(out)
    os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
    print("inventory-set: set " + ", ".join(changed))


if __name__ == "__main__":
    main(sys.argv[1:])
