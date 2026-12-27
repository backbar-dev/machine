"""Updates that change data (docs/deploy-engine.md, section 7), with the real
vps-deployd, Docker, Compose and Caddy, and an app that keeps SQLite data.
Runs inside the machine test-data-updates.sh starts. While each update runs, a
person saves something through Caddy as often as the app answers. After it,
every save that was acknowledged must be in the live data."""
import base64, datetime, glob, hashlib, html, http.client, json, os, re, secrets, shutil, signal, sqlite3, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request

STATE, RELEASES, VOLUME = "/var/lib/vps-deploy", "/opt/deploy-releases", "/var/lib/docker/volumes/deploy_notes/_data"
SNAPSHOTS = "/var/lib/docker/backbar-snapshots"
REG = "localhost:5000"
CADDY = re.search(r"image: (caddy:\S+)", open("/e2e/caddy.base.yml").read())[1]  # the one a server runs
PYTHON = "python:3-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b"
BUSYBOX = "busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c"
REGISTRY = "registry:2.8.3@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373"
failed = []


def sh(*a, check=True, **k):
    r = subprocess.run(a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **k)
    if check and r.returncode:
        sys.exit(f"{' '.join(a)}: exit {r.returncode}\n{r.stdout}")
    return r


def check(ok, what, detail=""):
    print(("[PASS] " if ok else "[FAIL] ") + what + ("" if ok else f"\n{detail}"), flush=True)
    if not ok:
        failed.append(what)


# ---- images and releases ---------------------------------------------------

def value(v):
    return "sha256:" + hashlib.sha256(v.encode()).hexdigest()


def build(name, version, fault="", **labels):
    labels = {"run.backbar.data": value(version), **labels}
    if labels.pop("vendor", ""):
        del labels["run.backbar.data"]
    args = [x for k, v in labels.items() for x in ("--label", f"{k}={v}")]
    ref = f"{REG}/{name}:1"
    sh("docker", "build", "-q", "-t", ref, *args, "--build-arg", f"VERSION={version}", "--build-arg", f"FAULT={fault}", "-f", "-", "/e2e",
       input=f"FROM {PYTHON}\nARG VERSION\nARG FAULT\nENV VERSION=$VERSION FAULT=$FAULT\nCOPY notes.py /\nRUN mkdir /data && chown 10001:10001 /data\nCMD [\"python3\", \"-u\", \"/notes.py\"]\n")
    sh("docker", "push", "-q", ref)
    return json.loads(sh("docker", "image", "inspect", "-f", "{{json .RepoDigests}}", ref).stdout)[0]


def images():
    sh("docker", "run", "-d", "--name", "registry", "-p", "127.0.0.1:5000:5000", REGISTRY)
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://{REG}/v2/", timeout=2)
            break
        except OSError:
            time.sleep(1)
    sh("docker", "build", "-q", "-t", f"{REG}/caddy:1", "-", input=f"FROM {CADDY}\nRUN apk add --no-cache curl\n")
    sh("docker", "push", "-q", f"{REG}/caddy:1")
    out = {"caddy": json.loads(sh("docker", "image", "inspect", "-f", "{{json .RepoDigests}}", f"{REG}/caddy:1").stdout)[0]}
    declared = json.dumps([{"migration": "0002_change.sql", "sha256": hashlib.sha256(b"0002").hexdigest(), "targets": ["notes.state"]}])
    out["v1"], out["good"] = build("v1", "1"), build("good", "2")
    for f in ("fails", "hangs", "corrupts", "opens-badly", "removes-late"):
        out[f] = build(f, "2", f)
    out["declared"] = build("declared", "2", "declared", **{"run.backbar.data-changes": declared})
    out["same"] = build("same", "1", "", other="1")
    out["good again"] = build("good-again", "2", "", other="1")
    out["no label"] = build("no-label", "2", "", **{"run.backbar.data": ""})
    out["vendor1"] = build("vendor1", "1", vendor="1", other="vendor")
    out["vendor"] = build("vendor", "2", vendor="1")
    for f in ("corrupts", "empties", "network", "expires"):
        out["vendor-" + f] = build("vendor-" + f, "2", f, vendor="1")
    sh("docker", "build", "-q", "-t", f"{REG}/caddy:2", "-", input=f"FROM {CADDY}\nRUN apk add --no-cache curl\nLABEL tested=next\n")
    sh("docker", "push", "-q", f"{REG}/caddy:2")
    out["caddy2"] = json.loads(sh("docker", "image", "inspect", "-f", "{{json .RepoDigests}}", f"{REG}/caddy:2").stdout)[0]
    sh("docker", "pull", "-q", BUSYBOX)
    return out


COMPOSE = """name: deploy
services:
  caddy:
    image: %s
    ports: ["80:80"]
    tmpfs: [/run/caddy-admin]
    configs: [{source: caddyfile, target: /etc/caddy/Caddyfile}]
    networks: [notes_proxy]
    restart: unless-stopped
  notes:
    image: %s
    user: "10001:10001"
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    mem_limit: 96m
    pids_limit: 64
    restart: unless-stopped
    volumes: ["notes:/data"]
    networks: [notes_proxy]
    healthcheck: {test: [CMD, python3, -c, "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/readyz', timeout=2)"], interval: 2s, timeout: 3s, retries: 5, start_period: 5s}
configs:
  caddyfile:
    content: |
      { 
        admin unix//run/caddy-admin/admin.sock|0600
        auto_https off
      }
      :80 {
        header {
          +Content-Security-Policy "style-src 'self'"
          defer
        }
        respond /sign-in "sign in first" 401
        respond /other "another app" 503
        reverse_proxy notes:8080
      }
networks: {notes_proxy: {name: notes_proxy}}
volumes: {notes: {name: deploy_notes}}
"""


# A vendor's app as register-app.py writes it: a one-shot service gives the
# volume to the app's uid before the app starts.
VENDOR = COMPOSE.replace("""  notes:
    image""", """  notes--init:
    image: %s
    user: "0:0"
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE]
    network_mode: none
    volumes: ["notes:/data"]
    command: [chown, "10001:10001", /data]
  notes:
    depends_on: {notes--init: {condition: service_completed_successfully}}
    image""" .replace("%s", BUSYBOX))

# Caddy as every server has it: Machine's own base file, included.
BASE = """name: deploy
include: [{path: [scaffold/docker/caddy.base.yml, networks.yml]}]
services:
  # %s
""" + VENDOR[VENDOR.index("  notes--init:"):VENDOR.index("\nconfigs:") + 1] + VENDOR[VENDOR.index("networks: {notes"):]
FILES = {}


def release(caddy, notes, text=COMPOSE):
    """Commits and exports a release, and makes it the branch's tip."""
    w = "/root/work"
    if not os.path.isdir(w):
        sh("git", "init", "-q", "-b", "main", w)
        sh("git", "init", "-q", "--bare", "-b", "main", STATE + "/repo.git")
    open(w + "/docker-compose.yml", "w").write(text % (caddy, notes))
    for path, body in FILES.items():
        os.makedirs(os.path.dirname(f"{w}/{path}"), exist_ok=True)
        open(f"{w}/{path}", "w").write(body)
    g = ("git", "-C", w, "-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid")
    sh(*g, "add", "-A"); sh(*g, "commit", "-q", "--allow-empty", "-m", "release")
    sh(*g, "push", "-q", "-f", STATE + "/repo.git", "main")
    c = sh(*g, "rev-parse", "HEAD").stdout.strip()
    d = f"{RELEASES}/{c}"
    shutil.copytree(w, d, ignore=shutil.ignore_patterns(".git"))
    open(d + "/.release", "w").write(f"commit={c}\n")
    open(d + "/.manifest", "w").write(hashlib.sha256((text % (caddy, notes) + repr(FILES)).encode()).hexdigest() + "\n")
    open(STATE + "/tip", "w").write(c)
    return c


# ---- the person who saves things -------------------------------------------

class Person(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.acked, self.closed, self.page, self.other, self.stopped = [], 0, None, [], threading.Event()
        self.pauses, self.since = [], None  # each time without a save, from the first 503

    def run(self):
        n = 0
        while not self.stopped.is_set():
            n += 1
            what = f"save-{id(self)}-{n}"
            try:
                with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1/", what.encode(), method="POST"), timeout=10) as r:
                    r.read()  # an answer that is cut short raises
                    if r.status == 200:
                        self.acked.append(what)
                        if self.since:
                            self.pauses.append(time.monotonic() - self.since)
                            self.since = None
            except urllib.error.HTTPError as e:
                if e.code == 503:
                    self.closed += 1
                    self.since = self.since or time.monotonic()
                    try:
                        self.page = (dict(e.headers), e.read().decode())
                    except (OSError, http.client.HTTPException) as cut:
                        self.other.append({"at": time.time(), "save": what, "error": repr(cut)})
                else:
                    self.other.append({"at": time.time(), "save": what, "error": e.code})
            except (OSError, http.client.HTTPException) as e:
                # RemoteDisconnected: the connection, a new one for each save,
                # ended before the first byte of an answer.
                self.other.append({"at": time.time(), "save": what, "error": repr(e), "silent": isinstance(e, http.client.RemoteDisconnected)})
            time.sleep(0.03)

    def end(self):
        self.stopped.set()
        self.join()


# ---- Caddy's fault at a reload ----------------------------------------------

# This Caddy can close a new connection without an answer while it loads a
# configuration (https://github.com/caddyserver/caddy/issues/8233; "Known
# limits" in docs/deploy-engine.md). The exception below is for it alone.
FAULTY_CADDY = "caddy:2.11.9-"


def loads(steps):
    """When Caddy had just loaded a configuration, by the engine's journal: it
    writes stopping straight after the page is closed, and opened straight
    after the app is open."""
    return [(datetime.datetime.fromisoformat(s["at"]).timestamp(), s["note"]) for s in steps
            if s["name"] == "data-update" and s["note"] in ("notes stopping", "notes opened")]


def excuse(errors, steps, saved, image):
    """Splits the errors a person met into those that count and the one, at
    most, that is Caddy's fault: no byte of an answer, within a second of a
    load, and a save that never reached the app."""
    count, excused = [], []
    for e in errors:
        near = [note for at, note in loads(steps) if abs(e["at"] - at) <= 1]
        if image.startswith(FAULTY_CADDY) and e.get("silent") and near and e["save"] not in saved and not excused:
            excused.append({**e, "phase": near[0]})
        else:
            count.append(e)
    return count, excused


def exception_holds():
    """The exception takes the exact case and nothing else."""
    at = 1000000.0
    step = lambda t, note: {"at": datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat().replace("+00:00", "123Z"), "name": "data-update", "note": note}
    steps = [step(at - 0.9 + 0.000001, "notes closing"), step(at + 0.000001, "notes stopping"), step(at + 9.000001, "notes opened")]
    one = {"at": at + 0.5, "save": "a", "error": "ended", "silent": True}
    image = FAULTY_CADDY + "alpine"
    n = lambda errors, saved=(), image=image, steps=steps: tuple(map(len, excuse(errors, steps, saved, image)))
    check(n([one]) == (0, 1) and n([{**one, "at": at + 9.5}]) == (0, 1), "exception: one silent end at a load is Caddy's fault")
    check(n([one, {**one, "save": "b"}]) == (1, 1), "exception: a second one counts")
    check(n([{**one, "at": at + 3}]) == (1, 0) and n([one], steps=[]) == (1, 0), "exception: one away from a load counts")
    check(n([{**one, "silent": False}]) == (1, 0) and n([{"at": at, "save": "a", "error": 502}]) == (1, 0), "exception: any other error counts")
    check(n([one], saved={"a"}) == (1, 0), "exception: a save that reached the app counts")
    check(n([one], image="caddy:2.11.10-alpine") == (1, 0), "exception: with another Caddy it counts")


# ---- one scenario ----------------------------------------------------------

def deploy(*args, kill="", at="", do=None):
    """Runs the engine. kill names a phase: the engine gets SIGKILL as soon as
    this run's record on disk holds it, and not an earlier run's that is still
    to be reconciled. do() runs once the record holds at."""
    earlier = current()
    log = open("/tmp/engine.log", "w+")
    p = subprocess.Popen(["/usr/local/sbin/vps-deployd", "deploy", *args], stdout=log, stderr=subprocess.STDOUT)
    while (kill or at) and p.poll() is None:
        seen = phase(earlier)
        if kill and seen == kill:
            p.send_signal(signal.SIGKILL)
            break
        if at and seen == at:
            do()
            break
        time.sleep(0.002)
    rc = p.wait()
    log.seek(0)
    return rc, log.read()


def current():
    try:
        return open(STATE + "/journal/current").read().strip()
    except OSError:
        return None


def phase(earlier):
    name = current()
    if not name or name == earlier:
        return None
    try:
        rec = json.load(open(f"{STATE}/journal/{name.removesuffix('.json')}.json"))
        return (rec.get("safe") or {}).get("notes", {}).get("phase")
    except (OSError, ValueError):
        return None


# SQLite makes a database's -wal and -shm files when they are missing. Made by
# root, they are root's for an instant, and an app that opens them then can
# save nothing for as long as it runs. So a child process opens the database
# as its owner, with its folder as the root folder, as sqlite-snapshot.py does.
READ = """import json, os, sqlite3, sys
folder, name, sql = sys.argv[1:]
os.chdir(folder)
found = os.stat(name)
os.chroot(".")
os.setgroups([])
os.setgid(found.st_gid)
os.setuid(found.st_uid)
db = sqlite3.connect(f"file:{name}?mode=ro", uri=True, timeout=10)
print(json.dumps([r[0] for r in db.execute(sql)]))
db.close()
"""


def rows(sql, path=VOLUME + "/notes.db"):
    r = subprocess.run([sys.executable, "-I", "-c", READ, *os.path.split(path), sql], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RuntimeError(f"{path} could not be read: {r.stderr}")
    return json.loads(r.stdout)


def notes_image():
    r = sh("docker", "inspect", "-f", "{{.Config.Image}} {{.State.Running}} {{.HostConfig.RestartPolicy.Name}}", "deploy-notes-1", check=False)
    return r.stdout.strip()


def volume():
    """Docker's record of the volume, less the date it shows: Docker reads that
    from the folder, so a restore moves it."""
    s = os.stat(VOLUME)
    v = json.loads(sh("docker", "volume", "inspect", "deploy_notes").stdout)[0]
    del v["CreatedAt"]
    return v, s.st_uid, s.st_gid, oct(s.st_mode)


def reset(img, first="v1", text=COMPOSE):
    if os.path.lexists("/opt/deploy"):
        sh("docker", "compose", "down", "-v", "-t", "2", cwd=os.path.realpath("/opt/deploy"))
        os.unlink("/opt/deploy")
    sh("docker", "volume", "rm", "-f", "deploy_notes", "deploy_other")  # one that the last release no longer names
    for p in glob.glob(STATE + "/*") + glob.glob(RELEASES + "/*") + glob.glob(SNAPSHOTS + "/*") + ["/root/work", "/tmp/alerts", "/tmp/fail-probes"]:
        shutil.rmtree(p) if os.path.isdir(p) else os.path.lexists(p) and os.unlink(p)
    commit = release(img["caddy"], img[first], text)
    rc, log = deploy("--auto")
    if rc:
        sys.exit(f"the first version did not deploy: exit {rc}\n{log}\n{sh('docker', 'logs', 'deploy-notes-1', check=False).stdout}")
    return commit


def alerts():
    return open("/tmp/alerts").read() if os.path.exists("/tmp/alerts") else ""


def whole(name, person, log):
    """What must hold after every scenario."""
    person.end()
    have = set(rows("SELECT what FROM saves"))
    lost = [a for a in person.acked if a not in have]
    print(f"[PAUSE] {name}: " + (", ".join(f"{p:.1f} s" for p in person.pauses) or "none"), flush=True)
    check(person.acked and not lost, f"{name}: all {len(person.acked)} acknowledged saves are in the live data", f"lost {lost[:5]}\n{log}")
    check(rows("SELECT count(*) FROM jobs WHERE private=1") == [0], f"{name}: no job of a rehearsal reached the live data", log)
    left = sh("docker", "ps", "-a", "--filter", "label=vps-scaffold.private-check-of", "--format", "{{.Names}}").stdout.split()
    check(not left, f"{name}: no private container is left", str(left))
    routes = sh("docker", "exec", "deploy-caddy-1", "curl", "-s", "--unix-socket", "/run/caddy-admin/admin.sock", "http://caddy-admin/config/").stdout
    check('"srv0"' in routes and "ackbar-" not in routes, f"{name}: Caddy's configuration has nothing of the closed page's", routes)


def scenario(img, name, tip, *args, first="v1", text=COMPOSE, **during):
    reset(img, first, text)
    before = volume()
    person = Person(); person.start()
    time.sleep(1)
    c = release(img["caddy"], img[tip], text)
    rc, log = deploy("--auto", *args, **during)
    time.sleep(1)
    return before, person, c, rc, log


# ---- the sign-in gateway ----------------------------------------------------

GATEWAY = """name: deploy
services:
  caddy:
    image: %%s
    ports: ["80:80"]
    tmpfs: [/run/caddy-admin]
    configs: [{source: caddyfile, target: /etc/caddy/Caddyfile}]
    networks: [signin_proxy]
    restart: unless-stopped
  signin:
    image: %%s
    user: "65532:65532"
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    mem_limit: 128m
    pids_limit: 128
    restart: unless-stopped
    environment:
      DOMAIN: e2e.test
      AUTH_PUBLIC_URL: https://auth.e2e.test
      ADMIN_EMAILS: boss@admins.example
      SESSION_SECRET: "%s"
      DATA_ENCRYPTION_KEY: "%s"
      EMAIL_BACKEND: log
      EMAIL_FROM: Sign-in <auth@e2e.test>
      COOKIE_INSECURE: "true"
      TOTP_ENABLED: "true"
      RESTORE_GUARD_DIR: /guard
      APP_ROLES_FILE: /etc/app-roles.tsv
    volumes: ["auth_data:/data", "auth_guard:/guard", "/etc/app-roles.tsv:/etc/app-roles.tsv:ro"]
    networks: [signin_proxy]
    healthcheck: {test: [CMD, /app, -healthcheck], interval: 2s, timeout: 5s, retries: 3, start_period: 10s}
configs:
  caddyfile:
    content: |
      {
        admin unix//run/caddy-admin/admin.sock|0600
        auto_https off
      }
      :80 {
        reverse_proxy signin:8080 {
          header_up X-Forwarded-Proto https
        }
      }
networks: {signin_proxy: {name: signin_proxy}}
volumes: {auth_data: {}, auth_guard: {}}
""" % (secrets.token_hex(32), secrets.token_hex(32))


class Browser:
    def __init__(self):
        self.cookies = {}

    def go(self, path, form=None):
        head = {"Host": "auth.e2e.test", "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        if form is not None:
            head |= {"Origin": "https://auth.e2e.test", "Sec-Fetch-Site": "same-origin"}
        stay = type("Stay", (urllib.request.HTTPRedirectHandler,), {"redirect_request": lambda *a: None})
        try:
            r = urllib.request.build_opener(stay).open(urllib.request.Request("http://127.0.0.1" + path, None if form is None else urllib.parse.urlencode(form).encode(), head), timeout=10)
        except urllib.error.HTTPError as e:
            r = e
        for c in r.headers.get_all("Set-Cookie") or []:
            k, v = c.split(";")[0].split("=", 1)
            self.cookies.pop(k, None)
            if v:
                self.cookies[k] = v
        return r.status, r.read().decode()

    def sign_in(self):
        hidden = lambda page: {m[1]: html.unescape(m[2]) for m in re.finditer(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', page)}
        page = self.go("/request", hidden(self.go("/login")[1]) | {"email": "boss@admins.example"})[1]
        time.sleep(1)
        code = re.findall(r'"subject":"(\d+) is your sign-in code"', gateway_log())[-1]
        return self.go("/verify-code", hidden(page) | {"code": code})[0]

    def signed_in(self):
        return self.go("/sessions")[0] == 200


def gateway_log():
    return sh("docker", "logs", "deploy-signin-1").stdout


def gateway(img):
    """The real gateway, with a fingerprint that the update does not change.
    The new version starts on the live data and never becomes healthy, so the
    engine goes back to the old one by itself."""
    real = json.load(open("/e2e/interlock.json"))
    ref = "ghcr.io/backbar-dev/interlock@" + real["image_digest"]
    label = f"LABEL run.backbar.data={value('gateway')} org.backbar.gateway.build=standard\n"
    for name, text in {"gw1": f"FROM {ref}\n{label}",
                       "gw2": f"FROM {ref} AS real\nFROM {BUSYBOX}\nCOPY --from=real /app /gateway\n{label}"
                              "RUN printf '#!/bin/sh\\n[ \"$1\" != -healthcheck ] || exit 1\\nexec /gateway \"$@\"\\n' > /app && chmod 755 /app\nENTRYPOINT [\"/app\"]\n",
                       "gw3": f"FROM {ref}\nLABEL run.backbar.data={value('gateway, changed')} org.backbar.gateway.build=standard\n"}.items():
        sh("docker", "build", "-q", "-t", f"{REG}/{name}:1", "-", input=text)
        sh("docker", "push", "-q", f"{REG}/{name}:1")
        img[name] = json.loads(sh("docker", "image", "inspect", "-f", "{{json .RepoDigests}}", f"{REG}/{name}:1").stdout)[0]
    open("/etc/app-roles.tsv", "w").write("lab\tuser\tUser\tlab.e2e.test\n")
    reset(img, "gw1", GATEWAY)
    kept, left = Browser(), Browser()
    check(kept.sign_in() == 302 and left.sign_in() == 302 and kept.signed_in() and left.signed_in(), "gateway: two people are signed in", gateway_log())
    old = dict(left.cookies)
    left.go("/_backbar/sign-out", {})
    left.cookies = dict(old)
    check(not left.signed_in(), "gateway: a session that was ended is refused before the update")
    sh("docker", "exec", "deploy-signin-1", "/app", "-totp-enroll", "boss@admins.example")
    sh("docker", "exec", "deploy-signin-1", "/app", "-totp-remove", "boss@admins.example")
    release(img["caddy"], img["gw2"], GATEWAY)
    watch = threading.Event()
    answers, seen = [], []

    def ask():
        while not watch.is_set():
            try:
                answers.append((time.monotonic(), urllib.request.urlopen("http://127.0.0.1/healthz", timeout=3).status))
            except (OSError, urllib.error.HTTPError) as e:
                answers.append((time.monotonic(), str(e)))
            seen.append(sh("docker", "logs", "deploy-signin-1", check=False).stdout)
            time.sleep(0.1)
    t = threading.Thread(target=ask, daemon=True)
    t.start()
    rc, log = deploy("--auto")
    watch.set()
    t.join()
    now = sh("docker", "inspect", "-f", "{{.Config.Image}} {{.State.Health.Status}}", "deploy-signin-1").stdout.strip()
    check(rc == 7 and now == img["gw1"] + " healthy", "gateway: the failed update went back to the old version by itself", f"exit {rc} {now}\n{log}")
    check(any("listening" in s and s != seen[0] for s in seen), "gateway: the new version did run on the live data", log)
    check(not glob.glob(SNAPSHOTS + "/*") and not any("being updated" in str(a[1]) for a in answers), "gateway: it was not closed and no snapshot was taken", log)
    time.sleep(65)  # it looks for a restore at its start and then each minute
    check(kept.signed_in(), "gateway: the person is still signed in", gateway_log())
    left.cookies = dict(old)
    check(not left.signed_in(), "gateway: the ended session is still refused")
    r = sh("docker", "exec", "deploy-signin-1", "/app", "-check-revocations", check=False)
    check(r.returncode == 0 and "holds 1 entries" in r.stdout and "has not handled a restore" in r.stdout and "Every recorded removal holds" in r.stdout, "gateway: the recorded removal still holds, and no restore was found", r.stdout)
    every = "\n".join(seen) + gateway_log()
    check("signed out after a restore" not in every and "restored from a backup" not in every, "gateway: no restore email went out", every[-3000:])

    # An update that changes the gateway's data waits, and then keeps a snapshot.
    serves = lambda: sh("docker", "inspect", "-f", "{{.Config.Image}} {{.State.Health.Status}}", "deploy-signin-1").stdout.strip()
    release(img["caddy"], img["gw3"], GATEWAY)
    rc, log = deploy("--auto")
    check(rc == 3 and serves() == img["gw1"] + " healthy" and not glob.glob(SNAPSHOTS + "/*"), "gateway: an unattended update of its data waits", f"exit {rc} {serves()}\n{log}")
    rc, log = deploy()
    snap = glob.glob(SNAPSHOTS + "/*")
    check(rc == 0 and serves() == img["gw3"] + " healthy", "gateway: a person's update goes ahead", f"exit {rc} {serves()}\n{log}")
    check(len(snap) == 1 and sorted(os.listdir(snap[0] + "/volumes")) == ["deploy_auth_data", "deploy_auth_guard"], "gateway: a snapshot of both volumes is kept", str(snap))
    check(kept.signed_in(), "gateway: the person is still signed in after the update", gateway_log())

    # The steps in docs/deploy-engine.md for going back to that snapshot.
    old = dict(kept.cookies)
    kept.go("/_backbar/sign-out", {})
    sh("docker", "exec", "deploy-signin-1", "/app", "-totp-enroll", "boss@admins.example")
    sh("docker", "exec", "deploy-signin-1", "/app", "-totp-remove", "boss@admins.example")
    sh("docker", "stop", "deploy-signin-1")
    live, aside = "/var/lib/docker/volumes/deploy_auth_data/_data", "/root/gateway-data-aside"
    os.makedirs(aside, 0o700)
    for n in os.listdir(live):
        shutil.move(f"{live}/{n}", aside)
    sh("cp", "-a", snap[0] + "/volumes/deploy_auth_data/.", live)
    release(img["caddy"], img["gw1"], GATEWAY)
    rc, log = deploy()
    check(rc == 0 and serves() == img["gw1"] + " healthy", "gateway: the previous version serves from the snapshot", f"exit {rc} {serves()}\n{log}\n{gateway_log()}")
    time.sleep(65)
    kept.cookies = dict(old)
    check(not kept.signed_in(), "gateway: a session that ended after the snapshot is still refused", gateway_log())
    r = sh("docker", "exec", "deploy-signin-1", "/app", "-check-revocations", check=False)
    check(r.returncode == 0 and "Every recorded removal holds" in r.stdout, "gateway: the removals since the snapshot hold", r.stdout)


# ---- Caddy ------------------------------------------------------------------

def caddy(img):
    """Machine's own Caddy service, as a server includes it."""
    real = open("/e2e/caddy.base.yml").read()
    routes = re.search(r"\.\./\.\./(\S+/apps\.caddy):", real)[1]  # where a server's rendered routes are

    def tip(one, changed=False):
        FILES.update({"scaffold/docker/caddy.base.yml": re.sub(r"image: caddy:\S+", "image: " + img[one], real),
                      "scaffold/docker/run-caddy.sh": open("/e2e/run-caddy.sh").read(), "Caddyfile": "{\n\tauto_https off\n}\n",
                      routes: ":80 {\n\treverse_proxy notes:8080\n}\n", ".env": "DOMAIN=e2e.test\n",
                      "networks.yml": "services:\n  caddy:\n    networks: [notes_proxy]\n" + ("    volumes: [caddy_more:/more]\nvolumes: {caddy_more: {}}\n" if changed else "")})
    now = lambda: sh("docker", "inspect", "-f", "{{.Config.Image}} {{.State.Health.Status}}", "deploy-caddy-1").stdout.strip()
    tip("caddy")
    reset(img, "vendor1", BASE)
    check(now() == img["caddy"] + " healthy", "caddy: Machine's own service runs", now())
    tip("caddy2")
    release("", img["vendor1"], BASE)
    rc, log = deploy("--auto")
    check(rc == 0 and now() == img["caddy2"] + " healthy", "caddy: the image that Machine moves to is applied by itself", f"exit {rc} {now()}\n{log}\n{alerts()}")
    tip("caddy", changed=True)
    release("", img["vendor1"], BASE)
    rc, log = deploy("--auto")
    check(rc == 3 and now() == img["caddy2"] + " healthy" and "update of caddy waits for you" in alerts(), "caddy: with a volume that the server adds, it waits for a person", f"exit {rc} {now()}\n{log}\n{alerts()}")
    FILES.clear()


# ---- ntfy, which has no Caddy route ------------------------------------------

NTFY = {"old": "binwiederhier/ntfy:v2.38.2@sha256:ca35419d29a834824db2440fa9320897fbe40b026c5fc2360c76ed3501b5e716",
        "new": "binwiederhier/ntfy:v2.38.4@sha256:921f9adcb8687d2e72904519b572f7dafdcba51fc37984d0df5466c88ec15559"}
NTFY_TOKEN = "tk_" + "a1" * 14 + "b"
NTFY_CACHE = "/var/lib/docker/volumes/deploy_ntfy_cache/_data/cache.db"

# As Theatre ships it: no route, a port on the server alone, and its volumes'
# owner set by an init in the form that Machine writes. %% is a literal %.
NTFY_COMPOSE = """name: deploy
services:
  caddy:
    image: %s
    tmpfs: [/run/caddy-admin]
    configs: [{source: caddyfile, target: /etc/caddy/Caddyfile}]
    restart: unless-stopped
  ntfy--init:
    image: BUSYBOX
    restart: "no"
    user: "0:0"
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE]
    security_opt: ["no-new-privileges:true"]
    read_only: true
    network_mode: none
    entrypoint: ["/bin/sh", "-c", '[ "$$(stat -c %%u:%%g /var/cache/ntfy)" = "10011:10011" ] || chown -R 10011:10011 /var/cache/ntfy; [ "$$(stat -c %%u:%%g /var/lib/ntfy)" = "10011:10011" ] || chown -R 10011:10011 /var/lib/ntfy']
    volumes: ["ntfy_cache:/var/cache/ntfy", "ntfy_lib:/var/lib/ntfy"]
  ntfy:
    image: %s
    depends_on: {ntfy--init: {condition: service_completed_successfully}}
    command: [serve]
    restart: unless-stopped
    user: "10011:10011"
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: [/tmp]
    mem_limit: 128m
    pids_limit: 128
    environment:
      NTFY_LISTEN_HTTP: ":8080"
      NTFY_AUTH_FILE: /var/lib/ntfy/user.db
      NTFY_AUTH_DEFAULT_ACCESS: deny-all
      NTFY_AUTH_USERS: 'admin:HASH:admin'
      NTFY_AUTH_TOKENS: "admin:<token>"
      NTFY_CACHE_FILE: /var/cache/ntfy/cache.db
    ports: ["127.0.0.1:8080:8080"]
    volumes: ["ntfy_cache:/var/cache/ntfy", "ntfy_lib:/var/lib/ntfy"]
    networks: [ntfy_proxy]
    healthcheck: {test: [CMD-SHELL, "wget -q -O - http://127.0.0.1:8080/v1/health | grep -q healthy.:true || exit 1"], interval: 30s, timeout: 5s, retries: 3, start_period: 10s}
configs:
  caddyfile:
    content: |
      {
        admin unix//run/caddy-admin/admin.sock|0600
        auto_https off
      }
      :80 {
        respond "no route to ntfy"
      }
networks: {ntfy_proxy: {name: ntfy_proxy}}
volumes: {ntfy_cache: {}, ntfy_lib: {}}
"""


def ntfy_compose():
    r = subprocess.run(["docker", "run", "--rm", "-i", NTFY["new"], "user", "hash"], input="trial-only\ntrial-only\n", capture_output=True, text=True)
    found = re.search(r"\$2[aby]\$\d+\$[./A-Za-z0-9]{53}", r.stdout + r.stderr)
    if not found:
        sys.exit(f"ntfy made no hash: {r}")
    return NTFY_COMPOSE.replace("BUSYBOX", BUSYBOX).replace("HASH", found[0].replace("$", "$$")).replace("<token>", NTFY_TOKEN)


def ntfy_ask(path, body=None):
    head = {"Authorization": "Bearer " + NTFY_TOKEN}
    with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8080" + path, body and body.encode(), head), timeout=5) as r:
        return r.read().decode()


def ntfy_wait():
    for _ in range(60):
        try:
            return ntfy_ask("/v1/health")
        except OSError as e:
            last = e
            time.sleep(0.5)
    sys.exit(f"ntfy did not answer within 30 seconds: {last}\n" + sh("docker", "ps", "-a").stdout + sh("docker", "logs", "deploy-ntfy-1", check=False).stdout)


def ntfy_messages():
    return {json.loads(line)["message"] for line in ntfy_ask("/alerts/json?poll=1&since=all").splitlines()}


class Publisher(threading.Thread):
    """Publishes as the server's own programs do, on ntfy's local port. It
    stays below ntfy's limit of one request in five seconds after the first 60."""
    def __init__(self):
        super().__init__(daemon=True)
        self.acked, self.gap, self.stopped = set(), 0.0, threading.Event()

    def run(self):
        n, last = 0, time.monotonic()
        while not self.stopped.is_set():
            n += 1
            try:
                ntfy_ask("/v1/health")
                self.gap, last = max(self.gap, time.monotonic() - last), time.monotonic()
                if n % 25 == 1:
                    ntfy_ask("/alerts", f"m{n}")
                    self.acked.add(f"m{n}")
            except OSError:
                pass
            time.sleep(0.2)

    def end(self):
        self.stopped.set()
        self.join()


def ntfy(img):
    text, run = ntfy_compose(), {"caddy": img["caddy"], **NTFY}

    def image():
        return sh("docker", "inspect", "-f", "{{.Config.Image}} {{.State.Running}}", "deploy-ntfy-1", check=False).stdout.strip()

    reset(run, "old", text)
    ntfy_wait()
    p = Publisher()
    p.start()
    time.sleep(3)
    release(img["caddy"], NTFY["new"], text)
    rc, log = deploy("--auto")
    time.sleep(2)
    p.end()
    print(f"[PAUSE] ntfy: {p.gap:.1f} s without an answer", flush=True)
    check(rc == 0 and image() == NTFY["new"] + " true" and "Deploy" not in alerts(), "ntfy: the update needs no person, although Caddy has no route to it", f"exit {rc} {image()}\n{log}\n{alerts()}")
    check("passed on the copy" in log and len(glob.glob(SNAPSHOTS + "/*--ntfy")) == 1, "ntfy: it was tried on a copy, and a snapshot is kept", log)
    check(p.acked and p.acked <= ntfy_messages(), f"ntfy: all {len(p.acked)} accepted messages are there, and the token works", str(p.acked - ntfy_messages()))

    # Theatre's init had ntfy's own image and another name until December 2026.
    # The change of name waits for a person once, and the next update does not.
    before = re.sub(r"image: busybox\S+\n(.*?)entrypoint: .*?\n", lambda m: f'image: {NTFY["old"]}\n{m[1]}entrypoint: ["/bin/sh", "-c", "chown -R 10011:10011 /var/cache/ntfy /var/lib/ntfy"]\n', text, count=1, flags=re.S).replace("ntfy--init", "ntfy-init")
    if before.count("ntfy-init") != 2 or "busybox" in before:
        sys.exit("the earlier form of the init was not made:\n" + before)
    reset(run, "old", before)
    ntfy_wait()
    ntfy_ask("/alerts", "before")
    release(img["caddy"], NTFY["old"], text)
    rc, log = deploy("--auto")
    check(rc == 3 and "ntfy" in alerts() and ntfy_messages() == {"before"}, "ntfy: the new name of the init waits for a person", f"exit {rc}\n{log}\n{alerts()}")
    rc, log = deploy()
    check(rc == 0 and ntfy_messages() == {"before"}, "ntfy: sudo vps-deploy makes the change, and the messages and the token are kept", f"exit {rc}\n{log}")
    check(len(glob.glob(SNAPSHOTS + "/*")) == 1, "ntfy: the server has a snapshot from before it", log)
    check("ntfy-init" not in sh("docker", "ps", "-a", "--format", "{{.Names}}").stdout, "ntfy: the earlier init is gone", log)
    os.path.exists("/tmp/alerts") and os.unlink("/tmp/alerts")
    release(img["caddy"], NTFY["new"], text)
    rc, log = deploy("--auto")
    check(rc == 0 and image() == NTFY["new"] + " true" and "Deploy" not in alerts() and ntfy_messages() == {"before"}, "ntfy: the update after that needs no person", f"exit {rc} {image()}\n{log}\n{alerts()}")

    # Every message has expired. ntfy deletes them a minute after it starts,
    # and the trial has ended by then.
    reset(run, "old", text)
    ntfy_wait()
    for n in range(3):
        ntfy_ask("/alerts", f"old {n}")
    time.sleep(2)
    sh("docker", "stop", "deploy-ntfy-1")
    db = sqlite3.connect(NTFY_CACHE)
    old = db.execute("UPDATE messages SET expires=1").rowcount
    db.commit()
    db.close()
    sh("docker", "start", "deploy-ntfy-1")
    release(img["caddy"], NTFY["new"], text)
    rc, log = deploy("--auto")
    check(old == 3 and rc == 0 and image() == NTFY["new"] + " true" and "Deploy" not in alerts(), "ntfy: messages that have all expired do not hold the update", f"{old} exit {rc} {image()}\n{log}\n{alerts()}")

    # The new version refuses its settings, so the trial fails.
    reset(run, "old", text)
    ntfy_wait()
    ntfy_ask("/alerts", "before")
    release(img["caddy"], NTFY["new"], text.replace(":admin'", ":boss'"))
    rc, log = deploy("--auto")
    check(rc == 3 and image() == NTFY["old"] + " true" and ntfy_messages() == {"before"}, "ntfy: a version that does not start is found in the trial, and the old one serves", f"exit {rc} {image()}\n{log}")
    check("Deploy" in alerts() and " page " not in alerts(), "ntfy: the alert speaks of no page", alerts())
    left = sh("docker", "ps", "-a", "--filter", "label=vps-scaffold.private-check-of", "--format", "{{.Names}}").stdout.split()
    check(not left, "ntfy: no private container is left", str(left))


def main():
    img = images()
    want = sys.argv[1:]
    run = lambda n: not want or n in want

    exception_holds()
    if run("good"):
        before, person, c, rc, log = scenario(img, "good", "good")
        check(rc == 0 and notes_image() == img["good"] + " true unless-stopped", "good: the new version serves", f"exit {rc} {notes_image()}\n{log}\n{alerts()}")
        whole("good", person, log)
        check(rows("PRAGMA user_version") == [2], "good: the data is up to date", log)
        head, page = person.page or ({}, "")
        check(person.closed > 0 and head.get("Retry-After") == "60" and "Please try again in a few minutes" in page, f"good: people saw the closed page ({person.closed} answers)", str(person.page))
        style = base64.b64encode(hashlib.sha256(page.split("<style>")[1].split("</style>")[0].encode()).digest()).decode() if "<style>" in page else "none"
        check(f"style-src 'sha256-{style}'" in head.get("Content-Security-Policy", "") and "'self'" not in str(head) and "Backbar-Closed" not in head, "good: the site's own policy does not block the page's style", str(head))
        steps = [s for f in glob.glob(STATE + "/journal/*.json") for s in json.load(open(f)).get("history") or []]
        errors, excused = excuse(person.other, steps, set(rows("SELECT what FROM saves")), CADDY)
        again = "" if CADDY.startswith(FAULTY_CADDY) else f"Look again at the exception for caddyserver/caddy#8233 in drill.py: it is for {FAULTY_CADDY}*, and the pinned Caddy is {CADDY.split('@')[0]}."
        if again:
            print("[LOOK] " + again, flush=True)
        for e in excused:
            print(f"[KNOWN] good: Caddy 2.11.9 ended a new connection without an answer (caddyserver/caddy#8233) at {datetime.datetime.fromtimestamp(e['at'], datetime.timezone.utc):%H:%M:%S.%f} UTC, near '{e['phase']}': {e}", flush=True)
        check(len(loads(steps)) == 2, "good: the journal shows both loads of Caddy's configuration", str(steps))
        check(not errors, "good: nobody met any other error", f"{errors}\n{again}\n{steps}")
        s = glob.glob(SNAPSHOTS + "/*")
        check(len(s) == 1 and oct(os.stat(SNAPSHOTS).st_mode)[-3:] == "700" and oct(os.stat(s[0]).st_mode)[-3:] == "700", "good: one snapshot is kept, for root alone", str(s))
        old = glob.glob(SNAPSHOTS + "/*/volumes/deploy_notes/notes.db")
        check(len(old) == 1 and rows("PRAGMA user_version", old[0]) == [1], "good: the snapshot holds the data from before", str(old))
        print("  " + "\n  ".join(l for l in log.splitlines() if "notes" in l), flush=True)

    if run("same"):
        before, person, c, rc, log = scenario(img, "same", "same")
        check(rc == 0 and img["same"] in notes_image() and "snapshot" not in log, "same: an equal value is swapped with no snapshot", f"exit {rc}\n{log}")
        whole("same", person, log)

    # The rehearsal finds these while the old version serves; without one (no
    # room), the private check finds them after the snapshot.
    for tip in ("fails", "hangs", "corrupts"):
        for rehearse in (True, False):
            name = tip + ("" if rehearse else " with no rehearsal")
            if not run(name):
                continue
            open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=12\n" + ("" if rehearse else "DEPLOY_MEMORY_RESERVE_MB=9000000\n"))
            before, person, c, rc, log = scenario(img, name, tip)
            open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\n")
            check(rc == 3 and notes_image() == img["v1"] + " true unless-stopped", f"{name}: the old version serves", f"exit {rc} {notes_image()}\n{log}")
            whole(name, person, log)
            check(rows("PRAGMA user_version") == [1] and rows("SELECT count(*) FROM notes WHERE state='open'") == [415], f"{name}: the data is as it was", log)
            check((person.closed == 0) == rehearse, f"{name}: the app was {'never closed' if rehearse else 'closed and opened again'}", f"{person.closed}\n{log}")
            check(volume() == before, f"{name}: Docker's record of the volume, its owner and its mode are unchanged", f"{before}\n{volume()}")
            check("Deploy stopped" in alerts() and not glob.glob(SNAPSHOTS + "/*"), f"{name}: an alert was sent, and no copy is left", alerts())

    # The copy is made before this save, so only the data itself can show the loss.
    if run("saved during the trial"):
        name = "saved during the trial"

        def late():
            until = time.monotonic() + 60
            while not sh("docker", "ps", "-q", "--filter", "label=vps-scaffold.private-check-of").stdout and time.monotonic() < until:
                time.sleep(0.05)
            urllib.request.urlopen(urllib.request.Request("http://127.0.0.1/", b"late-1", method="POST"), timeout=10).close()
        before, person, c, rc, log = scenario(img, name, "removes-late", at="rehearsing", do=late)
        check(rc == 3 and notes_image() == img["v1"] + " true unless-stopped", f"{name}: the old version serves", f"exit {rc} {notes_image()}\n{log}")
        whole(name, person, log)
        check(rows("SELECT count(*) FROM saves WHERE what='late-1'") == [1] and rows("PRAGMA user_version") == [1], f"{name}: the save is in the live data", log)
        check("the new version passed on the copy" in log and person.closed > 0, f"{name}: the trial passed, and the app was closed and opened again", f"{person.closed}\n{log}")
        check("remove 1 of" in alerts() and "The trial on a copy of the data did not show this." in alerts() and not glob.glob(SNAPSHOTS + "/*"), f"{name}: the alert says so, and no copy is left", alerts())
        print("  " + alerts().replace("\n", "\n  "), flush=True)

    if run("declared"):
        before, person, c, rc, log = scenario(img, "declared", "declared")
        check(rc == 0 and rows("SELECT count(*) FROM notes WHERE state='closed'") == [412], "declared: a declared change to existing rows is made", f"exit {rc}\n{log}")
        whole("declared", person, log)

    if run("accepted"):
        before, person, c, rc, log = scenario(img, "accepted", "corrupts")
        check(rc == 3 and f"--accept-data-changes={c}" in alerts(), "accepted: the alert gives the command", alerts())
        rc, log = deploy(f"--accept-data-changes={c}")
        check(rc == 0 and rows("SELECT count(*) FROM notes WHERE state='closed'") == [412], "accepted: a person's acceptance lets that commit through", f"exit {rc}\n{log}")
        whole("accepted", person, log)

    if run("opens-badly"):
        before, person, c, rc, log = scenario(img, "opens-badly", "opens-badly")
        check(rc == 8 and rows("PRAGMA user_version") == [2] and len(glob.glob(SNAPSHOTS + "/*")) == 1, "opens-badly: the data is not put back, and the snapshot is kept", f"exit {rc}\n{log}")
        n = len(person.acked)
        time.sleep(1)
        check(len(person.acked) == n and person.closed > 0, "opens-badly: the page stays closed", str(person.other[-3:]))
        for path, code, says in (("sign-in", 401, "sign in first"), ("other", 503, "another app")):
            try:
                urllib.request.urlopen("http://127.0.0.1/" + path, timeout=10)
                got = None
            except urllib.error.HTTPError as e:
                got = (e.code, e.read().decode(), e.headers.get("Content-Security-Policy"))
            check(got == (code, says, "style-src 'self'"), f"opens-badly: while it is closed, an answer {code} that is not the page's is as before", str(got))
        head, page = person.page
        check("not available at the moment" in page and "has been sent an alert" in page and "Retry-After" not in head, "opens-badly: the page says that a person is needed", str(person.page))
        print("  " + alerts().replace("\n", "\n  "), flush=True)
        release(img["caddy"], img["good"])
        rc, log = deploy("--auto")
        time.sleep(1)
        check(rc == 0 and img["good"] in notes_image() and len(person.acked) > n, "opens-badly: a corrected release opens on the same data", f"exit {rc}\n{log}")
        whole("opens-badly", person, log)

    for ph in ("rehearsing", "rehearsed", "closing", "stopping", "snapshotting", "checking", "checked", "opening", "restoring", "restored"):
        name = f"killed at {ph}"
        if not run(name):
            continue
        back = ph.startswith("restor")
        if back:
            open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\nDEPLOY_MEMORY_RESERVE_MB=9000000\n")
        reset(img)
        before = volume()
        person = Person(); person.start()
        time.sleep(1)
        release(img["caddy"], img["fails" if back else "good"])
        rc, log = deploy("--auto", kill=ph)
        check(rc == -9, f"{name}: the engine was killed there", f"exit {rc}\n{log}")
        rc, log2 = deploy("--auto")
        open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\n")
        time.sleep(1)
        if back:
            check(rc == 3 and notes_image() == img["v1"] + " true unless-stopped" and rows("PRAGMA user_version") == [1], f"{name}: the next run serves the old version", f"exit {rc} {notes_image()}\n{log}\n{log2}")
            check(volume() == before, f"{name}: Docker's record of the volume is unchanged", str(volume()))
        else:
            check(rc == 0 and notes_image() == img["good"] + " true unless-stopped" and rows("PRAGMA user_version") == [2], f"{name}: the next run finishes the update", f"exit {rc} {notes_image()}\n{log}\n{log2}")
        n = len(person.acked)
        time.sleep(1)
        check(len(person.acked) > n, f"{name}: people can save again", f"{person.other[-3:]}\n{log2}")
        whole(name, person, log + log2)

    if run("vendor"):
        before, person, c, rc, log = scenario(img, "vendor", "vendor", first="vendor1", text=VENDOR)
        check(rc == 0 and img["vendor"] in notes_image() and rows("PRAGMA user_version") == [2], "vendor: an image with no fingerprint is updated by itself", f"exit {rc} {notes_image()}\n{log}\n{alerts()}")
        check(person.closed > 0 and len(glob.glob(SNAPSHOTS + "/*")) == 1, "vendor: it was closed, and a snapshot is kept", log)
        whole("vendor", person, log)

    if run("vendor-corrupts"):
        before, person, c, rc, log = scenario(img, "vendor-corrupts", "vendor-corrupts", first="vendor1", text=VENDOR)
        check(rc == 0 and rows("SELECT count(*) FROM notes WHERE state='closed'") == [412] and "412 of 415" in log, "vendor-corrupts: a vendor's change to its own rows goes ahead, and the log has it", f"exit {rc}\n{log}")
        whole("vendor-corrupts", person, log)

    if run("vendor-expires"):
        slow = VENDOR.replace("interval: 2s, timeout: 3s", "interval: 60s, timeout: 3s")
        check(slow != VENDOR, "vendor-expires: its health check runs every minute")
        before, person, c, rc, log = scenario(img, "vendor-expires", "vendor-expires", first="vendor1", text=slow)
        check(rc == 0 and img["vendor-expires"] in notes_image(), "vendor-expires: rows that expire later do not hold the update", f"exit {rc} {notes_image()}\n{log}\n{alerts()}")
        whole("vendor-expires", person, log)

    for tip, says in (("vendor-empties", "empty the table notes, which holds 415 rows"), ("vendor-network", "sudo vps-deploy")):
        if not run(tip):
            continue
        open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=20\n")
        before, person, c, rc, log = scenario(img, tip, tip, first="vendor1", text=VENDOR)
        check(rc == 3 and img["vendor1"] in notes_image() and person.closed == 0 and says in alerts(), f"{tip}: it waits for a person, and was never closed", f"exit {rc} {notes_image()}\n{log}\n{alerts()}")
        if tip == "vendor-network":
            rc, log = deploy()
            time.sleep(1)
            check(rc == 0 and img[tip] in notes_image() and len(glob.glob(SNAPSHOTS + "/*")) == 1, f"{tip}: a person's own run updates it, with a snapshot first", f"exit {rc}\n{log}")
        whole(tip, person, log)
        print("  " + alerts().replace("\n", "\n  "), flush=True)
        open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\n")

    if run("caddy"):
        caddy(img)

    # ---- the rules about going back, and about the closed page ----
    if run("no way back"):
        reset(img)
        first = os.path.realpath("/opt/deploy")
        person = Person(); person.start()
        time.sleep(1)
        release(img["caddy"], img["good"])
        open(STATE + "/break", "w").write(first + "/docker-compose.yml")
        rc, log = deploy("--auto")
        time.sleep(1)
        check(rc == 5 and "could not be started again" in alerts() and "backup set" in alerts(), "no way back: a person is told", f"exit {rc}\n{log}\n{alerts()}")
        check("has been sent an alert" in (person.page or ("", ""))[1], "no way back: the page says that a person is needed", str(person.page))
        check(len(glob.glob(SNAPSHOTS + "/*")) == 1 and not os.path.exists(STATE + "/journal/current") and rows("PRAGMA user_version") == [1], "no way back: the snapshot's files are kept, the data is as it was, and nothing waits to be finished", log)
        os.unlink(STATE + "/break")
        os.rename(STATE + "/taken-away", first + "/docker-compose.yml")
        rc, log = deploy()
        time.sleep(1)
        check(rc == 0 and notes_image() == img["good"] + " true unless-stopped", "no way back: the next run finishes the update", f"exit {rc} {notes_image()}\n{log}")
        whole("no way back", person, log)

    if run("rollback past an opening"):
        before, person, c, rc, log = scenario(img, "rollback past an opening", "opens-badly")
        first = open(STATE + "/previous").read()
        open(STATE + "/previous-that-served", "w").write(first)
        n = len(person.acked)
        release(img["caddy"], img["good again"])
        open("/tmp/fail-probes", "w").close()
        rc2, log = deploy("--auto")
        time.sleep(1)
        check(rc == 8 and rc2 == 8 and notes_image() == img["good again"] + " true unless-stopped", "rollback past an opening: the old version is not started on the new data", f"exit {rc} then {rc2} {notes_image()}\n{log}")
        check(len(person.acked) > n, "rollback past an opening: people can save", str(person.other[-3:]))
        whole("rollback past an opening", person, log)

    if run("a database beside it"):
        text = COMPOSE.replace('volumes: ["notes:/data"]\n    networks: [notes_proxy]', 'tmpfs: ["/data:uid=10001,gid=10001"]\n    networks: [notes_proxy, notes_backend]')
        text = text.replace("configs:\n  caddyfile:\n    content", f"""  notes-db:
    image: {BUSYBOX}
    command: [sleep, infinity]
    init: true
    volumes: ["notes:/data"]
    networks: [notes_backend]
configs:
  caddyfile:
    content""").replace("notes_proxy: {name: notes_proxy}", "notes_proxy: {name: notes_proxy}, notes_backend: {internal: true}")
        reset(img, text=text)
        release(img["caddy"], img["good"], text)
        rc, log = deploy("--auto")
        check(rc == 3 and notes_image() == img["v1"] + " true unless-stopped" and "Deploy needs you" in alerts(), "a database beside it: the update waits for a person", f"exit {rc} {notes_image()}\n{log}\n{alerts()}")
        rc, log = deploy()
        word = re.search(r"--no-snapshot=[0-9a-f]{40}:notes\b", alerts())
        check(rc == 3 and word and notes_image() == img["v1"] + " true unless-stopped", "a database beside it: a person's own run is refused, because no snapshot covers the database", f"exit {rc} {notes_image()}\n{log}\n{alerts()}")
        rc, log = deploy(word.group() if word else "")
        check(rc == 0 and img["good"] in notes_image(), "a database beside it: the person's word lets it go on", f"exit {rc} {notes_image()}\n{log}")

    if run("Caddy refuses to open"):
        reset(img)
        person = Person(); person.start()
        time.sleep(1)
        release(img["caddy"], img["good"])
        move = lambda a, b: sh("docker", "exec", "deploy-caddy-1", "mv", f"/run/caddy-admin/{a}", f"/run/caddy-admin/{b}")
        rc, log = deploy("--auto", at="opening", do=lambda: move("admin.sock", "away.sock"))
        n = len(person.acked)
        time.sleep(1)
        check(rc == 8 and len(person.acked) == n and rows("PRAGMA user_version") == [2], "Caddy refuses to open: the page stays closed", f"exit {rc}\n{log}")
        move("away.sock", "admin.sock")
        rc, log = deploy()
        time.sleep(1)
        check(rc == 0 and len(person.acked) > n, "Caddy refuses to open: the next run opens the page", f"exit {rc}\n{log}")
        whole("Caddy refuses to open", person, log)

    if run("no label on the correction"):
        before, person, c, rc, log = scenario(img, "no label on the correction", "opens-badly")
        n = len(person.acked)
        release(img["caddy"], img["no label"])
        rc2, log = deploy("--auto")
        time.sleep(1)
        check(rc == 8 and rc2 == 0 and img["no label"] in notes_image() and len(person.acked) > n, "no label on the correction: the page opens", f"exit {rc} then {rc2}\n{log}")
        whole("no label on the correction", person, log)

    if run("killed twice with no rehearsal"):
        open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\nDEPLOY_MEMORY_RESERVE_MB=9000000\n")
        reset(img)
        person = Person(); person.start()
        time.sleep(1)
        release(img["caddy"], img["good"])
        codes = [deploy("--auto", kill="checking")[0] for _ in range(2)]
        rc, log = deploy("--auto")
        open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\n")
        time.sleep(1)
        check(codes == [-9, -9] and rc == 3 and "interrupted twice" in alerts() and notes_image() == img["v1"] + " true unless-stopped", "killed twice with no rehearsal: the third run holds the update", f"{codes} {rc} {notes_image()}\n{log}\n{alerts()}")
        rc, log = deploy()
        time.sleep(1)
        check(rc == 0 and img["good"] in notes_image(), "killed twice with no rehearsal: a person may try again", f"exit {rc} {notes_image()}\n{log}")
        whole("killed twice with no rehearsal", person, log)

    if run("the old version stops"):
        # It starts again after the way back, runs for three seconds, and exits.
        text = COMPOSE.replace("    healthcheck: {test: [CMD, python3,", "    command: [sh, -c, 'if [ $$VERSION = 1 ] && [ -e /data/broken ]; then sleep 3; exit 1; fi; exec python3 -u /notes.py']\n    healthcheck: {test: [CMD, python3,")
        for checked in (True, False):
            t = text if checked else re.sub(r"    healthcheck: .*\n", "", text)
            name = "the old version stops" + ("" if checked else ", and has no health check")
            reset(img, text=t)
            person = Person(); person.start()
            time.sleep(1)
            open(VOLUME + "/broken", "w").write("x")
            release(img["caddy"], img["fails"], t)
            open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\nDEPLOY_MEMORY_RESERVE_MB=9000000\n")  # no rehearsal
            rc, log = deploy("--auto")
            open("/etc/vps-scaffold/release.env", "w").write("DEPLOY_PRIVATE_CHECK_SEC=60\n")
            check(rc == 5 and "is not running" in alerts() and "serving again" not in log and rows("PRAGMA user_version") == [1], name + ": a person is told", f"exit {rc}\n{log}\n{alerts()}")
            check(person.since is not None and len(glob.glob(SNAPSHOTS + "/*--notes")) == 1, name + ": the page stays closed, and the snapshot's files stay", log)
            os.unlink(VOLUME + "/broken")
            release(img["caddy"], img["good again"], t)
            rc, log = deploy("--auto")
            time.sleep(1)
            check(rc == 0 and img["good again"] in notes_image() and person.since is None, name + ": a corrected release opens", f"exit {rc} {notes_image()}\n{log}")
            whole(name, person, log)

    if run("a new name on the same data"):
        for how, text in (("service", COMPOSE.replace("\n  notes:\n", "\n  notebook:\n").replace("reverse_proxy notes:", "reverse_proxy notebook:")),
                          ("volume", COMPOSE.replace("{name: deploy_notes}", "{name: deploy_other}"))):
            name = f"a new name for the {how}"
            reset(img)
            person = Person(); person.start()
            time.sleep(1)
            release(img["caddy"], img["good"], text)
            rc, log = deploy("--auto")
            check(rc == 3 and ("would start to use" in alerts() or "would no longer use" in alerts()) and notes_image() == img["v1"] + " true unless-stopped" and not glob.glob(SNAPSHOTS + "/*"), name + ": it waits for a person", f"exit {rc}\n{log}\n{alerts()}")
            whole(name, person, log)
            rc, log = deploy()
            kept = glob.glob(SNAPSHOTS + "/*--notes/volumes/deploy_notes/notes.db")
            check(rc == 0 and len(kept) == 1 and rows("PRAGMA user_version", kept[0]) == [1], name + ": a person's deploy keeps a snapshot first", f"exit {rc} {kept}\n{log}")

    if run("gateway"):
        gateway(img)

    if run("ntfy"):
        ntfy(img)

    print(f"{len(failed)} failed" if failed else "All passed.")
    sys.exit(bool(failed))


main()
