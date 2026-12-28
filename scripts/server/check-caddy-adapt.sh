#!/usr/bin/env bash
#
# check-caddy-adapt.sh: load this server's Caddy configuration exactly as the
# Caddy container assembles it at start, and refuse it if Caddy would refuse
# it.
#
# The renderer checks each app's snippet on its own, but only Caddy can tell
# whether the assembled whole parses: an `import` of a snippet that no file
# defines (error_pages, role_gate_person from a newer gateway catalogue), a
# directive Caddy does not know, or a site address used twice. On the box any
# of those stops Caddy, and every site on the server, the sign-in gateway
# included, goes down with it. This check finds them before the deploy.
#
# It runs the Caddy image pinned in scaffold/docker/caddy.base.yml with no
# network, builds the configuration with the scaffold's own run-caddy.sh from
# the committed Caddyfile and .generated/caddy/apps.caddy, and runs
# `caddy adapt --validate` on it. No secret is read: {$VARS} in the routes get
# placeholder values.
#
#   bash scaffold/scripts/server/check-caddy-adapt.sh
#
# Needs Docker and python3. Run it after re-rendering the routes.
#
#   check-caddy-adapt.sh --compose-config FILE
#
# is how a server asks, before a deploy (vps-deploy-stack-gate). FILE is the
# release's stack as `docker compose config --format json` resolves it. The
# image, the memory limit, the settings and an app's own read-only files then
# come from the release's caddy service, so the configuration checked is the
# one it would load. The image must already be on the server; this check never
# pulls it.
#
#   check-caddy-adapt.sh [--compose-config FILE] --adapted OUT
#
# also writes the JSON that Caddy makes of an accepted configuration to OUT, for
# demogateway.py. With --compose-config it can hold settings, so OUT belongs in
# a private folder.
#
# The settings can be secrets. They go to the container through a pipe, so
# they are in no file, command line or container definition. When Caddy
# refuses, the check asks again with a made-up value for every setting, as
# another user, and prints only what Caddy says then, provided that it is the
# same answer. Otherwise it prints a fixed sentence.
#
# The server runs root's own copy of this script. Everything it takes from
# the release is data here: run-caddy.sh runs only inside the container.
#
# Exit 0: Caddy accepts the configuration, or the stack has no caddy service.
# Exit 1: Caddy refuses it; one line of the output reads
# "check-caddy-adapt: Caddy refuses this configuration because REASON".
# Exit 2: the check could not be made, which says nothing about the
# configuration.
# Exit 3: the same, because the configuration reads a file that only the
# running Caddy has (a volume, say). This is so at every deploy.

set -euo pipefail

# The server repo root: this file is installed at <server>/scaffold/scripts/server/,
# so three levels up, unless the calling shim says otherwise.
ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$ROOT_DIR"

fail() { echo "check-caddy-adapt: $*" >&2; exit 2; }

compose_config="" adapted=""
while [ $# -gt 0 ]; do
  case "$1" in
    --compose-config) compose_config="${2:?--compose-config needs a file}" ;;
    --adapted) adapted="${2:?--adapted needs a file}" ;;
    *) fail "usage: check-caddy-adapt.sh [--compose-config FILE] [--adapted OUT]" ;;
  esac
  shift 2
done

command -v docker >/dev/null 2>&1 || fail "Docker is needed to run Caddy for this check"
command -v python3 >/dev/null 2>&1 || fail "python3 is needed for this check"
CADDY_BASE="scaffold/docker/caddy.base.yml"
CADDY_IMAGE=""
if [ -z "$compose_config" ]; then
  [ -f "$CADDY_BASE" ] \
    || fail "the scaffold submodule is not checked out. Run: git submodule update --init"
  CADDY_IMAGE="$(grep -oE 'image: *caddy:[^ ]+@sha256:[0-9a-f]{64}' "$CADDY_BASE" | head -1 | sed 's/^image: *//')"
  [ -n "$CADDY_IMAGE" ] || fail "no digest-pinned caddy image found in $CADDY_BASE"
  docker image inspect "$CADDY_IMAGE" >/dev/null 2>&1 || docker pull -q "$CADDY_IMAGE" >/dev/null \
    || fail "$CADDY_IMAGE could not be pulled"
fi

exec python3 -I -B - "$compose_config" "$CADDY_IMAGE" "${CADDY_CHECK_TIMEOUT:-120}" "$adapted" <<'PY'
import csv, fnmatch, io, json, os, re, select, shlex, signal, subprocess, sys, threading, time

compose_config, image, limit, adapted = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4]
root = os.path.realpath(".")
RUN_CADDY = "scaffold/docker/run-caddy.sh"
BUNDLE = ".generated/caddy/apps.caddy"
OUTPUT_LIMIT = 1 << (24 if adapted else 20)
ADAPTED = "check-caddy-adapt: the adapted configuration follows"
deadline = time.monotonic() + limit


def say(text):
    print(text, file=sys.stderr)


def fail(why, code=2):
    say(f"check-caddy-adapt: {why}")
    sys.exit(code)


def refuse(why, more=""):
    say(f"check-caddy-adapt: Caddy refuses this configuration because {why}")
    say("Caddy would not start on the server, and every site would go down.")
    if more:
        say(more)
    sys.exit(1)


def left():
    return max(0.01, deadline - time.monotonic())


def docker(*words, limit=10):
    """What a docker command prints, or nothing if it fails or is slow."""
    try:
        return subprocess.run(["docker", *words], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=max(0.01, limit)).stdout
    except subprocess.TimeoutExpired:
        return ""


def remove(name):
    # Stopping the docker client does not stop its container. If the client
    # was stopped while Docker was still creating the container, there is
    # nothing to remove yet, and --rm never applies to it.
    stop = time.monotonic() + 10
    while time.monotonic() < stop and name not in docker("rm", "-f", name, limit=stop - time.monotonic()):
        time.sleep(1)
        if time.monotonic() > stop - 7 and name not in docker("ps", "-a", "--format", "{{.Names}}", limit=3):
            break


def unexpected(kind, value, trace):
    # A traceback or a message could repeat a setting.
    say(f"check-caddy-adapt: the check stopped on an unexpected {kind.__name__}")
    sys.stderr.flush()
    os._exit(2)


sys.excepthook = unexpected
for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: sys.exit(2))

# --- What the release would run ---------------------------------------------
memory = 256 << 20
settings, binds, unseen = {}, [], ["/data", "/config", "/var/log/caddy", "/tmp", "/run"]
if compose_config:
    with open(compose_config) as f:
        svc = (json.load(f).get("services") or {}).get("caddy")
    if svc is None:
        print("check-caddy-adapt: this stack has no caddy service, so there is nothing to check.")
        sys.exit(0)
    if "/usr/local/bin/run-caddy.sh" not in (svc.get("command") or []):
        fail("the caddy service does not start with run-caddy.sh")
    image = svc.get("image") or ""
    # The release's own limit, because run-caddy.sh derives settings from it.
    memory = max(64 << 20, min(512 << 20, int(svc.get("mem_limit") or memory)))
    # Compose writes $ as $$. A setting with no value is not set at all.
    settings = {k: str(v).replace("$$", "$") for k, v in (svc.get("environment") or {}).items() if v is not None}
    # The files that an app adds to Caddy. A volume, a file outside the
    # release and a link that leads out of it are not given to the check.
    for m in svc.get("volumes") or []:
        target = os.path.normpath(m.get("target") or "/")
        if target in ("/etc/caddy/Caddyfile", "/etc/caddy/apps.caddy", "/usr/local/bin/run-caddy.sh"):
            continue
        source = (m.get("source") or "").replace("$$", "$")
        real = os.path.realpath(source)
        if m.get("type") == "bind" and m.get("read_only") and real.startswith(root + os.sep) and os.path.exists(real):
            binds.append((real, target))
        else:
            unseen.append(target)
    # A name carries the time after which nothing can still be using it.
    for name in docker("ps", "-a", "--filter", "name=^caddy-check-", "--format", "{{.Names}}", limit=min(10, left())).split():
        if name.split("-")[2].isdigit() and int(name.split("-")[2]) < time.time():
            docker("rm", "-f", name, limit=min(10, left()))
    try:
        found = subprocess.run(["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=min(30, left())).returncode == 0
    except subprocess.TimeoutExpired:
        fail("Docker did not answer in time")
    if not found:
        fail(f"the Caddy image {image} is not on this server")

for path, why in ((RUN_CADDY, None),
                  ("Caddyfile", "there is no Caddyfile at the repository root; the server template ships one, so restore it from the template"),
                  (BUNDLE, f"{BUNDLE} is missing. Run: bash scaffold/docker/render-caddy-routes.sh && git add .generated")):
    if not os.path.lexists(path):
        if why:
            refuse(why)
        fail("the scaffold submodule is not checked out. Run: git submodule update --init")
    # scaffold itself may be a link in a test tree; on a server it is not.
    if os.path.islink(path) or (compose_config and os.path.realpath(path) != os.path.join(root, path)) \
            or not os.path.isfile(path):
        fail(f"{path} is a link or not a file, so this check does not read it")
binds += [(os.path.join(root, "Caddyfile"), "/etc/caddy/Caddyfile"), (os.path.join(root, BUNDLE), "/etc/caddy/apps.caddy")]

with open("Caddyfile", errors="replace") as f, open(BUNDLE, errors="replace") as g:
    routes = f.read() + "\n" + g.read()
if not compose_config:
    # Every {$VAR} the routes read gets a placeholder; DOMAIN gets a
    # real-looking domain so the site addresses parse.
    settings = {name: "ci-placeholder" for name in re.findall(r"\{\$([A-Za-z_][A-Za-z0-9_]*)", routes)}
    settings["DOMAIN"] = "example.com"
for name in [n for n in settings if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n)]:
    # A shell cannot set a name with a dot, say. It matters only if a route
    # reads it.
    if "{$" + name in routes:
        fail("a route reads a setting whose name has a dot or another character that this check cannot pass on; "
             "rename the setting to end this alert")
    del settings[name]

# run-caddy.sh assembles /tmp/Caddyfile and then starts Caddy. The copy here
# stops at the assembly and adapts instead, so the configuration checked is
# the one production builds. If run-caddy.sh no longer ends that way, this
# check must be updated with it, so that case never counts as a pass.
# Exit 10 is Caddy's own refusal, apart from every other way to fail (Docker
# uses 125 to 127, and a killed process exits 137).
RUN_LINE = 'exec caddy run --config "$generated_config" --adapter caddyfile'
with open(RUN_CADDY) as f:
    script = f.read().splitlines()
if script.count(RUN_LINE) != 1:
    fail(f"{RUN_CADDY} no longer ends with the line this check replaces; update check-caddy-adapt.sh to match it")
script[script.index(RUN_LINE)] = (
    'rc=0; caddy adapt --config "$generated_config" --adapter caddyfile --validate >/tmp/adapted.json || rc=$?\n'
    '[ "$rc" -ne 1 ] || rc=10\n'
    + (f'[ "$rc" -ne 0 ] || {{ echo; echo "{ADAPTED}"; cat /tmp/adapted.json; }}\n' if adapted else '')
    + 'exit "$rc"')
script = "\n".join(script) + "\n"


def mount(source, target):
    row = io.StringIO()
    csv.writer(row, lineterminator="").writerow(["type=bind", f"source={source}", f"target={target}", "readonly"])
    return ["--mount", row.getvalue()]


def ask(values, uid):
    """Run Caddy on the configuration: (exit code, output)."""
    name = f"caddy-check-{int(time.time() + left()) + 60}-{os.urandom(4).hex()}"
    owned = f"mode=0700,uid={uid},gid={uid}"   # as caddy-init leaves the volumes
    # The settings and the script go in on stdin. The container ends itself
    # soon after the limit even if this check is killed, which needs an init
    # process, as the caddy service has. Some official images (2.10.2 is one)
    # mark the program as needing NET_BIND_SERVICE, and it does not start
    # without that. The container has no network, so it can bind nothing that
    # anyone reaches. If the host runs short of memory, the kernel ends this
    # container before any app. --log-driver none keeps Caddy's output, which
    # can repeat a setting, out of the server's logs.
    command = ["docker", "run", "--rm", "-i", "--init", "--name", name, "--pull", "never",
               "--network", "none", "--user", f"{uid}:{uid}", "--read-only",
               "--cap-drop", "ALL", "--cap-add", "NET_BIND_SERVICE", "--security-opt", "no-new-privileges:true",
               "--memory", str(memory), "--memory-swap", str(memory), "--pids-limit", "128",
               "--cpu-shares", "128", "--oom-score-adj", "1000", "--log-driver", "none",
               "--tmpfs", "/tmp", "--tmpfs", f"/data:{owned}", "--tmpfs", f"/config:{owned}",
               "--tmpfs", f"/var/log/caddy:{owned}"]
    for source, target in binds:
        command += mount(source, target)
    command += ["--entrypoint", "timeout", image, "-s", "KILL", str(int(left()) + 5), "/bin/sh", "-s"]
    stdin = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in values.items()) + script
    out, code, ended = b"", None, False
    client = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def feed():
        try:
            client.stdin.write(stdin.encode())
            client.stdin.close()
        except OSError:
            pass
    try:
        threading.Thread(target=feed, daemon=True).start()
        fd = client.stdout.fileno()
        while time.monotonic() < deadline:
            if select.select([fd], [], [], min(1, left()))[0]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    code = client.wait(timeout=left())
                    ended = True
                    break
                out += chunk
                if len(out) > OUTPUT_LIMIT:
                    fail("the check was stopped, because it printed more than Caddy does")
    except subprocess.TimeoutExpired:
        pass
    finally:
        if not ended:
            client.kill()
            remove(name)
    return (137 if code is None else code), out.decode(errors="replace")


def caddy_error(text):
    """Caddy's error alone, without its start-up log."""
    errors = []
    for line in text.splitlines():
        if line.startswith("Error:"):
            errors.append(line)
        elif line.startswith("{"):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("level") in ("error", "fatal", "panic"):
                errors.append(f"Error: {entry.get('msg')} {entry.get('error', '')}".rstrip())
    return re.sub(r"[^\n\x20-\x7e]", " ", "\n".join(errors or text.splitlines()[-5:]))


def named(text, values):
    """The text with each setting's value replaced by the setting's name."""
    for name, value in sorted(values.items(), key=lambda e: -len(e[1])):
        if len(value) > 2:
            text = re.sub(re.escape(value), lambda m: "{$" + name + "}", text, flags=re.I)
    return text


def resolved(path, hops=0):
    """A path in Caddy's container, with the links in an app's files followed."""
    done, parts = "/", [p for p in path.split("/") if p]
    for i, part in enumerate(parts):
        done = os.path.normpath(os.path.join(done, part))
        for real, target in binds:
            if (done + "/").startswith(target + "/") and hops < 9:
                host = real + done[len(target):]
                if os.path.islink(host):
                    link = os.path.join(os.path.dirname(done), os.readlink(host))
                    return resolved("/".join([link, *parts[i + 1:]]), hops + 1)
    return done


def not_given(pattern, places):
    """Whether a path, perhaps with a wildcard, can lie in one of the places
    that only the running Caddy has."""
    parts = resolved(pattern.replace("[^", "[!")).split("/")[1:]

    def under(target):
        names = target.split("/")[1:]
        return len(names) <= len(parts) and all(map(fnmatch.fnmatchcase, names, parts))
    given = max((len(t) for _, t in binds if parts[:t.count("/")] == t.split("/")[1:]), default=0)
    return any(under(t) and len(t) > given for t in places)


print(f"Adapting the assembled Caddy configuration with {image}", flush=True)
code, output = ask(settings, 65531)
if code == 0:
    if adapted:
        with open(adapted, "w") as f:
            f.write(output.rpartition(f"\n{ADAPTED}\n")[2])
    print("check-caddy-adapt: Caddy accepts the assembled configuration.")
    sys.exit(0)
if code == 137:
    fail("the check was ended before Caddy answered: it ran out of time or memory")
if code != 10:
    fail(f"the check could not run (exit {code})")
error = caddy_error(output)

# A shortage on the server, or the absence of a network, is about this check
# and not a verdict.
if re.search(r"too many open files|cannot allocate memory|no space left on device|"
             r"resource temporarily unavailable|: (dial|lookup) ", error, re.I):
    fail("Caddy ran short of a resource or needed the network during the check, so its answer is not a verdict")
lacking = []
if re.search(r"no such file or directory|permission denied|read-only file system", error):
    lacking = re.findall(r"/[^\s:,;'\"\])]+", re.sub(r"/tmp/Caddyfile(:\d+)?", "", error))
elsewhere = any(not_given(path, unseen) for path in lacking)
# An import names its file as the route wrote it. A wildcard that matches
# nothing is only a warning to Caddy, but what the files would have defined is
# then missing. /tmp and /run are as empty in the running Caddy as here.
imports = re.findall(r"File to import not found: (.*?)(?:, at |\n|$)", error)
for line in output.splitlines():
    if "No files matching import glob pattern" in line:
        try:
            imports.append(str(json.loads(line).get("pattern")))
        except (ValueError, AttributeError):
            pass
kept = [t for t in unseen if t not in ("/tmp", "/run")]
# A relative import starts from the folder of the file that holds it: the
# assembled file, or a file that an app adds. A plain name is a snippet's.
folders = ["/tmp"] + [t for _, t in binds] + [os.path.dirname(t) for _, t in binds]
for name in [n for n in imports if re.search(r"[/*?\[]", n)]:
    for folder in ["/"] if name.startswith("/") else folders:
        elsewhere = elsewhere or not_given(os.path.join(folder, name), kept)
if elsewhere:
    fail("the configuration reads a file that only the running Caddy has, on a volume or outside the "
         "release, so Caddy could not be asked about it", 3)

# --- What may be printed ------------------------------------------------------
shown = error
if compose_config:
    made_up = {k: f"setting-{i}.invalid" if v else "" for i, (k, v) in enumerate(settings.items())}
    code, output = ask(made_up, 65532)
    shown = caddy_error(output) if code == 10 else None
    if shown is not None and shown != error:
        shown = named(shown, made_up) if named(shown, made_up) == named(error, settings) else None
    elif shown is not None:
        shown = named(shown, made_up)
if shown is None:
    kinds = ("ambiguous site definition", "unrecognized directive", "matcher is defined more than once",
             "unrecognized matcher name", "server block without any key", "File to import not found",
             "no such file or directory", "permission denied", "invalid IP address", "parsing upstream",
             "wrong argument count", "unrecognized subdirective")
    kind = next((f'. The answer includes "{k}"' for k in kinds if k in error), "")
    line = re.search(r"/tmp/Caddyfile:(\d{1,6})\b", error)
    at = f". It points to line {line[1]} of the assembled file" if line else ""
    reason = ("Caddy reports an error that this check does not repeat, because it could contain a setting's value or "
              "the contents of a private file" + kind + at)
else:
    shown = shown[:2000]
    say(shown + "\n")
    snippet = re.search(r'File to import not found: ([^,"\n]*)', shown)
    matcher = re.search(r"matcher is defined more than once: (@[^ ,\n]*)", shown)
    if snippet:
        refuse(f"a route imports the snippet '{snippet[1]}', which no file on this server defines", """\
Either define the snippet (the role guards come from the gateway's
catalogue, apps/auth/auth.caddy, copied from vps-scaffold-auth's
deploy/auth.caddy; error_pages comes with the site builder, apps/orchestrator/
orchestrator.caddy) or remove the import from the app's .caddy file.
Then re-render with: bash scaffold/docker/render-caddy-routes.sh""")
    if matcher:
        reason = f"the matcher '{matcher[1]}' is defined more than once in one site"
    else:
        first = next((l[7:] for l in shown.splitlines() if l.startswith("Error: ")), "no reason")
        reason = f"Caddy reports {first[-300:]}"
refuse(reason, """\
A line number counts from the top of the assembled file (the global options,
then the Caddyfile, then .generated/caddy/apps.caddy). Correct the app's
.caddy file, or the setting that it reads. For an app declared in
backbar.yaml, run scaffold/scripts/server/render-backbar-compose.py, which
writes that file. Then re-render with:
bash scaffold/docker/render-caddy-routes.sh""")
PY
