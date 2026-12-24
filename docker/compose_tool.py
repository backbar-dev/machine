"""Which Docker Compose reads this server's stack on this computer.

server-push, new-server and the renderers' checks load this file by path. Reading
a configuration contacts no daemon, so Docker's plugin and the separate program
docker-compose serve equally. A server takes Compose from Docker's own packages.

Standard library only.
"""
import re
import shutil
import subprocess

# Compose 2.40.3 refuses the stack: the rendered files add networks to services
# that other included files define ("conflicts with imported resource").
NEEDED = "5.0.0"


def numbers(version):
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def find(env=None):
    """(command, version) of the first Compose that is new enough. When there is
    none, (None, the version found), with an empty version when there is no
    Compose at all."""
    older = ""
    for cmd in (["docker", "compose"], ["docker-compose"]):
        if not shutil.which(cmd[0], path=(env or {}).get("PATH")):
            continue
        p = subprocess.run([*cmd, "version", "--short"], capture_output=True, text=True, env=env, check=False)
        m = re.match(r"v?(\d+\.\d+\.\d+)", p.stdout.strip())
        if p.returncode != 0 or not m:
            continue
        if numbers(m[1]) >= numbers(NEEDED):
            return cmd, m[1]
        older = older or m[1]
    return None, older


def problem(found):
    """Why no Compose can be used, for a person."""
    has = f"Docker Compose {found} is installed on this computer" if found else "Docker Compose is not installed on this computer"
    return f"{has}, and version {NEEDED} or later is needed. To install it, run: scripts/new-server setup-laptop"
