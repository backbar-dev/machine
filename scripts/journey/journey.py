#!/usr/bin/env python3
"""journey.py -- walk the whole way of a server, as the person who runs it does.

  journey.py server            set up a server, install three copies of Gas, save records, update, cut the
                               power in the middle of an update, let the server apply a setting by itself, back
                               up twice, and keep what a rebuild needs
  journey.py rebuild drill     rebuild on a new server as a drill, and compare every record
  journey.py rebuild real      the old server is gone: rebuild, move DNS, sign in again, and compare
  journey.py leaks PATH        refuse to publish an archive or a folder while it holds a credential of the runner
  journey.py summary           write the result for the workflow's page

The Whole journey workflow (.github/workflows/whole-journey.yml) runs it every
night and by hand. It blocks no merge and no release. The servers are virtual
machines on the runner. The operator is a container that holds only what
SETTING-UP.md tells a person to have, and everything that the person needs
beyond that comes from the commands that the scripts print. PRODUCT is the
Machine commit under test, which must be on main, and STAND_IN_TAG the release
tag that it would get if it has none yet; THEATRE and GAS name the commits of
the other two repositories. THEATRE_UPDATE, if it is set, names a second
Theatre commit with the same Machine pin, and the server moves to it before the
power is cut.

From the first saved record on, every step begins with a look at the records of
all three copies: each one that the journey has seen must still be there,
unchanged and in its place.

The three copies of Gas are:
  notes       from backbar.yaml, with the backup plan that Machine generates
  starterapp  from Gas's own Compose file and its published backup example
  olderapp    the same Compose file, with a backup that names only the folder
              of the hourly snapshot, as a server with older settings has

After the last backup, the administrator takes a role and a membership away
and suspends a person. A real rebuild gets the gateway's record of removals
from the log bucket and must repeat them. A drill gets no such record, as
restore.sh says, and must show the gateway as the backup held it. The journey
reads the gateway's tables; the removed person does not try to sign in.

What stands in for the outside world, and what that leaves unproven:
  S3        versitygw at Amazon's hostnames: not IAM, lifecycle rules, object
            lock or what Amazon refuses. The person sets the backup and log
            settings by hand, so the AWS set-up scripts do not run.
  email     mailpit, with STARTTLS and a password: not delivery, spam filters,
            Amazon SES or its records.
  DNS       dnsmasq, also at 1.1.1.1 and 8.8.8.8: not a registrar, Route 53,
            old answers in caches or IPv6.
  TLS       Pebble: not Let's Encrypt's limits or its own trust. The server's
            Caddyfile names it, and the gateway's Compose file adds the test
            authority for the mail service. The blank image trusts both, so the
            check of the image stops once, and the journey goes on only when
            its report holds nothing else. The two settings are the only
            ones in the server's repository that a real one does not have.
  GitHub    github.py for the repository, its deploy keys and Git over SSH:
            not branch protection, pull requests, Actions or the sign-in in a
            browser. Its host key is added to the server's known hosts beside
            GitHub's own. Every image comes from the real GitHub, and so does
            a Machine release. For a Machine commit that is not released yet,
            github.py serves a copy of Machine's repository in which the
            commit has the tag: not the release itself, its record at GitHub
            or the check of who published it.
  alerts    ntfy at ntfy.sh, and an answer at hc-ping.com: not a phone, and
            not the alarm when the server falls silent.
  server    QEMU: not a provider's image, console, firewall or network. The
            power cut resets the machine. What the server had already written
            to its virtual disk survives, also when it was still in the disk's
            cache, so the cut does not show what a real disk could lose.
"""
import calendar
import io
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
WORLD = "/srv/journey"
LOG = WORLD + "/log"
DOMAIN, ALIAS, OWNER = "clinic.example", "clinic-example", "owner@clinic.example"
# STAYS and LEAVES are in a group, AWAY is suspended before the last backup, and GONE after it.
STAYS, LEAVES, AWAY, GONE = (f"{n}@{DOMAIN}" for n in ("stays", "leaves", "away", "gone"))
STAND_INS, FIRST, SECOND = "192.88.99.2", "192.88.99.10", "192.88.99.11"
REGION, MAIL_HOST, SLUG = "ap-southeast-2", "smtp.mail.example", "clinic/server"
OPERATOR = "journey-operator"
APPS = ("notes", "starterapp", "olderapp")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
FAULT = re.compile(r"FAILED!|^fatal:|fatal: \[|\bERROR\b|\[FAIL\]|✗|^E: |^failed to |^vps-deployd: .*failed|new-server has stopped|panicked")


class Failure(Exception):
    pass


# --- steps and their record -----------------------------------------------------------
STEPS, NOTES = [], []


def record():
    with open(LOG + "/result.json", "w", encoding="utf-8") as f:
        json.dump({"steps": STEPS, "notes": NOTES}, f, indent=1)


def step(name):
    """Run a function as one named step. The first that fails ends the journey."""
    def wrap(f):
        def run(*a, **kw):
            print(f"::group::{name}", flush=True)
            row = {"name": name, "minutes": None, "result": "failed", "error": ""}
            STEPS.append(row)
            record()
            begun = time.time()
            try:
                if KNOWN:
                    still_there()
                out = f(*a, **kw)
                row["result"] = "passed"
                return out
            except Exception as e:
                row["error"] = first_error(e)
                raise
            finally:
                row["minutes"] = round((time.time() - begun) / 60, 1)
                record()
                print(f"::endgroup::\n{row['result'].upper()} {name} ({row['minutes']} min) {row['error']}", flush=True)
        return run
    return wrap


def first_error(e):
    lines = [ANSI.sub("", ln).strip() for ln in str(e).splitlines()]
    lines = [ln for ln in lines if ln]
    trace = next((i for i, ln in enumerate(lines) if ln.startswith("Traceback")), None)
    found = next((i for i, ln in enumerate(lines) if FAULT.search(ln)), None)
    if trace is not None and (found is None or trace < found):
        found = next((i for i in range(trace + 1, len(lines)) if re.match(r"[\w.]+(Error|Exception|Exit)\b", lines[i])), trace)
    if found is None:
        found = max(len(lines) - 2, 0)
    return " ".join(lines[found:found + 2])[:600] if lines else type(e).__name__


def note(text):
    """Something that a person should read, although the journey goes on."""
    print("NOTE " + text, flush=True)
    NOTES.append(text)
    record()


# --- running things ---------------------------------------------------------------------
def sh(argv, *, stdin=None, env=None, cwd=None, ok=(0,), on_line=None, quiet=False):
    """Run a command, show what it prints, and return it."""
    p = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace", cwd=cwd, env={**os.environ, **(env or {})})
    if stdin is not None:
        threading.Thread(target=lambda: (p.stdin.write(stdin), p.stdin.close()), daemon=True).start()
    lines = []
    for line in p.stdout:
        lines.append(line)
        if not quiet:
            sys.stdout.write(line)
            sys.stdout.flush()
        if on_line:
            on_line(line)
    text, code = "".join(lines), p.wait()
    if ok is not None and code not in ok:
        raise Failure(f"{text}\nstatus {code}: {' '.join(argv)[-300:]}" if not FAULT.search(text) and "Traceback" not in text else text)
    return Result(text, code)


class Result(str):
    def __new__(cls, text, code):
        r = super().__new__(cls, ANSI.sub("", text))
        r.code = code
        return r


def world(*args):
    return sh(["bash", HERE + "/world.sh", args[0], WORLD, *args[1:]], env=SETTINGS)


def op(command, *, where="server", **kw):
    """Run a command in the operator's shell, in the clone named by where."""
    out = sh(["docker", "exec", "-i", OPERATOR, "bash", "-c", f"[ ! -f ~/.journey ] || . ~/.journey; cd ~/{where} && {command}"], **kw)
    if "scripts/" in command:
        printed(out)
    return out


def person(name, command, rules=(), where="server", **kw):
    """Run a command at a terminal, with a person who answers what it asks."""
    quoted = " ".join("'" + r.replace("'", "'\\''") + "'" for r in rules)
    inner = command.replace("'", "'\\''")
    return op(f"python3 -I /journey/person.py ~/logs/{name}.log {quoted} -- bash -c '{inner}'", where=where, **kw)


def box(ip, command, **kw):
    """Run a command on the server as its administrator, without the server's sign-in banner."""
    return op(f"ssh -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 "
              f"-i ~/.ssh/{ALIAS}-admin -o IdentitiesOnly=yes admin@{ip} {quote(command)}", where=".", **kw)


def quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


def browser(command, **kw):
    contract = "$(sed -n '1s/^# guard-contract: //p' server/apps/auth/auth.caddy)"
    return op(f"DOMAIN={DOMAIN} MAILBOX=http://{STAND_INS}:8025 CONTRACT={contract} python3 -I /journey/browser.py {command}", where=".", **kw)


def until(what, minutes, probe, every=10):
    end = time.time() + minutes * 60
    while not (got := probe()):
        if time.time() > end:
            raise Failure(f"ERROR: {what} did not happen within {minutes} minutes")
        time.sleep(every)
    return got


# --- the commands that the scripts print for a person -----------------------------------
PROGRAM = r"(?:sudo |pipx |scripts/|bash |python3 |git |ssh |ssh-(?:add|keygen|keyscan|copy-id) |sops |curl |gh |cat |rm |scp |printf )"
COMMAND = re.compile(rf"^\s{{2,}}({PROGRAM}\S*.*)$")
# At the end of a sentence with a colon, up to the next sentence.
INLINE = re.compile(rf": ({PROGRAM}\S.*?)(?= [A-Z][a-z]+ [a-z]+ |$)")


def printed(text):
    """Every command on a line of its own or after a colon. Each must be one that a shell can
    read, with no empty value and nothing left for the person to fill in."""
    found = []
    for line in text.splitlines():
        m = COMMAND.match(line) or INLINE.search(line)
        if not m or m[1] in found:
            continue
        c = m[1].strip()
        c = re.split(r"\s{3,}\(", c)[0]  # a remark in brackets, set apart from the command
        wrong = None
        if subprocess.run(["bash", "-n", "-c", c], capture_output=True, check=False).returncode:
            wrong = "a shell cannot read it"
        elif re.search(r"""\s--(host|s3-uri|out|answers|root-key|repo|title|region|profile)(=|\s+)(--|''|""|$)|\s--(host|s3-uri|out|answers|root-key|repo|title|region|profile)$""", c):
            wrong = "an option has no value"
        elif re.search(r"<[A-Za-z][^>]*>|\{[a-z_]+\}|\bNone\b|YOUR_|REPLACE|\bALIAS\b|OWNER/", c):
            wrong = "it holds a placeholder"
        elif re.search(r"@(\s|$)|https://(\s|/|$)|s3://(\s|/|$)", c):
            wrong = "a name in it is empty"
        if wrong and c not in BAD_COMMANDS:
            note(f"A printed command does not work as it stands, because {wrong}: {c}")
            BAD_COMMANDS.append(c)
        found.append(c)
    return found


BAD_COMMANDS = []


FAULTS = []


@step("Every printed command can be run as it stands")
def printed_commands():
    if BAD_COMMANDS:
        raise Failure("ERROR: " + BAD_COMMANDS[0])


@step("No script needed a second attempt")
def second_attempts():
    if FAULTS:
        raise Failure("ERROR: " + FAULTS[0])


def one(commands, pattern):
    for c in commands:
        if re.search(pattern, c):
            return c
    raise Failure(f"ERROR: the script printed no command that matches {pattern}")


# --- the outside world ------------------------------------------------------------------
SETTINGS = {}


@step("Start the network and the services outside the server")
def start_world(product):
    SETTINGS.update(DOMAIN=DOMAIN, MAIL_HOST=MAIL_HOST, MAIL_USER="journey-mailer", MAIL_PASSWORD=secrets.token_hex(16), S3_REGION=REGION,
                    S3_KEY_ID="JOURNEY" + secrets.token_hex(6).upper(), S3_SECRET=secrets.token_hex(20),
                    TOPIC="journey-" + secrets.token_hex(8), PING=str(uuid.uuid4()), PRODUCT=product, TAG=os.environ.get("STAND_IN_TAG", ""))
    os.makedirs(WORLD + "/github/repos", exist_ok=True)
    with open(WORLD + "/github/token", "w", encoding="utf-8") as f:
        f.write("gho_" + secrets.token_hex(18))
    sh(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "provider", "-f", WORLD + "/root-key"])
    machine_repository()
    server_repository(product)
    world("up")
    for bucket in ("backups", "logs"):
        sh(["aws", "--endpoint-url", "http://127.0.0.1:7073", "s3api", "create-bucket", "--bucket", f"{ALIAS}-{bucket}",
            "--create-bucket-configuration", f"LocationConstraint={REGION}"],
           env={"AWS_ACCESS_KEY_ID": SETTINGS["S3_KEY_ID"], "AWS_SECRET_ACCESS_KEY": SETTINGS["S3_SECRET"], "AWS_DEFAULT_REGION": REGION})


def machine_repository():
    """A server accepts only a Machine commit that carries a release tag. For one that is not released yet, world.sh answers
    for this one repository at github.com with a copy that has the tag, and passes everything else on to GitHub."""
    if not SETTINGS["TAG"]:
        return
    sh(["git", "clone", "-q", "--bare", "https://github.com/backbar-dev/machine", WORLD + "/machine.git"])
    sh(["git", "tag", SETTINGS["TAG"], SETTINGS["PRODUCT"]], cwd=WORLD + "/machine.git")
    note(f"Machine {SETTINGS['PRODUCT']} is not released yet, so a copy of Machine's repository in which it is {SETTINGS['TAG']} stands in for the real one")


def version(name, commit):
    """What the journey tested, for the summary of each job."""
    print(f"The journey uses {name} {commit}")
    # A text, because world.sh gets every setting in its environment.
    SETTINGS["TESTED"] = SETTINGS.get("TESTED", "") + f"- {name} `{commit}`\n"
    with open(WORLD + "/settings.json", "w", encoding="utf-8") as f:
        json.dump(SETTINGS, f)


def server_repository(product):
    """The private repository that GitHub makes from the template Theatre, at the Machine commit under test."""
    src, dst = WORLD + "/theatre", WORLD + "/github/repos/server.git"
    # The authority signs the mail stand-in's certificate, so it is made first.
    os.makedirs(WORLD + "/tls", exist_ok=True)
    sh(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "7", "-subj", "/CN=Journey test authority", "-addext",
        "keyUsage=critical,keyCertSign,cRLSign", "-keyout", WORLD + "/tls/ca.key", "-out", WORLD + "/tls/ca.pem"], quiet=True)
    sh(["git", "clone", "-q", "https://github.com/backbar-dev/theatre", src])
    sh(["git", "checkout", "-q", os.environ.get("THEATRE") or "origin/main"], cwd=src)
    sh(["git", "submodule", "update", "-q", "--init"], cwd=src)
    # The runner's own Docker Compose is older than the route renderer accepts.
    sh([sys.executable, "-c", "import runpy, sys; runpy.run_path(sys.argv[1])['install_compose'](sys.argv[2])",
        HERE + "/../host-tools.py", os.path.expanduser("~/.docker/cli-plugins")])
    pinned = sh(["git", "rev-parse", "HEAD"], cwd=src + "/scaffold").strip()
    if SETTINGS["TAG"]:
        sh(["git", "fetch", "-q", "--no-tags", WORLD + "/machine.git", f"refs/tags/{SETTINGS['TAG']}:refs/tags/{SETTINGS['TAG']}"], cwd=src + "/scaffold")
    if pinned != product or SETTINGS["TAG"]:
        sh(["git", "checkout", "-q", product], cwd=src + "/scaffold")
        sh(["git", "add", "scaffold"], cwd=src)
        sh(["bash", "scaffold/scripts/server/check-server-files.sh", "--fix"], cwd=src, ok=None)
        sh(["bash", "scaffold/docker/render-caddy-routes.sh"], cwd=src)
    with open(WORLD + "/tls/ca.pem", encoding="utf-8") as f:
        authority = f.read()
    # Caddy's container sees only the repository's Caddyfile, so the authority that vouches for the
    # stand-in's own HTTPS is in that file too, as a text that no site uses.
    edit(src + "/Caddyfile", r"\A\{\n", "{\n\t# The journey's certificate authority.\n\tacme_ca https://acme.journey.internal/dir\n"
         "\tacme_ca_root /etc/caddy/Caddyfile\n")
    with open(src + "/Caddyfile", "a", encoding="utf-8") as f:
        f.write(f"\n(journey_authority) {{\n\trespond <<AUTHORITY\n{authority}AUTHORITY\n}}\n")
    edit(src + "/apps/auth/docker-compose.yml", r"    volumes:\n      - auth_data:/data\n", """    volumes:
      - auth_data:/data
      # The authority behind the journey's mail service.
      - type: bind
        source: ./test-authority.crt
        target: /etc/ssl/certs/test-authority.pem
        read_only: true
        bind:
          create_host_path: false
""")
    with open(src + "/apps/auth/test-authority.crt", "w", encoding="utf-8") as f:
        f.write(authority)
    sh(["git", "add", "-A"], cwd=src)
    tree = sh(["git", "write-tree"], cwd=src).strip()
    first = sh(["git", "-c", "user.name=clinic-owner", "-c", f"user.email={OWNER}", "commit-tree", tree, "-m", "Initial commit"], cwd=src).strip()
    sh(["git", "init", "-q", "--bare", "-b", "main", dst])
    sh(["git", "push", "-q", dst, f"{first}:refs/heads/main"], cwd=src)
    version("Theatre", sh(["git", "rev-parse", "HEAD"], cwd=src, quiet=True).strip())
    version("Machine", f"{product} {SETTINGS['TAG'] and '(to be released as ' + SETTINGS['TAG'] + ')'}".strip())


def edit(path, pattern, new):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    text, n = re.subn(pattern, lambda _: new, text, count=1)
    if n != 1:
        raise Failure(f"ERROR: {path} has changed, and the journey no longer finds {pattern!r} in it")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def dns(names, ip):
    """Add records at the domain's DNS host, or move them."""
    path = WORLD + "/records"
    with open(path, encoding="utf-8") as f:
        rows = dict(reversed(ln.split()) for ln in f if ln.strip())
    rows.update({n: ip for n in names})
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(f"{a} {n}\n" for n, a in rows.items())
    sh(["sudo", "bash", "-c", f"kill -HUP $(cat {WORLD}/dnsmasq.pid)"])


def new_server(name, ip):
    world("vm", name, ip.rsplit(".", 1)[1])


class HostKey:
    """Once the server's own administrator can sign in, add the Git stand-in's
    host key beside GitHub's, each time that a play writes the file afresh."""
    UNIT = r'''
set -e
key="github.com $1 $2"
cat >/usr/local/sbin/journey-git-host <<X
#!/bin/sh
for f in /etc/vps-scaffold/known_hosts /home/deploy/.ssh/known_hosts; do
  [ ! -f "\$f" ] || grep -qxF "$key" "\$f" || echo "$key" >>"\$f"
done
X
chmod 0755 /usr/local/sbin/journey-git-host
printf '[Service]\nType=oneshot\nExecStart=/usr/local/sbin/journey-git-host\n' >/etc/systemd/system/journey-git-host.service
printf '[Path]\nPathChanged=/etc/vps-scaffold/known_hosts\nPathChanged=/home/deploy/.ssh/known_hosts\n[Install]\nWantedBy=multi-user.target\n' >/etc/systemd/system/journey-git-host.path
systemctl daemon-reload
systemctl enable --now journey-git-host.path
/usr/local/sbin/journey-git-host
echo "journey: the Git stand-in is known"
'''

    def __init__(self, ip, stage):
        self.ip, self.stage, self.done = ip, stage, False

    def __call__(self, line):
        m = re.search(r"== (\d+)/11 ", ANSI.sub("", line))
        if m and int(m[1]) >= self.stage and not self.done:
            self.done = True
            with open(WORLD + "/github/host_key.pub", encoding="utf-8") as f:
                kind, blob = f.read().split()[:2]
            box(self.ip, f"sudo -n bash -s {kind} {blob}", stdin=self.UNIT)


# --- the operator's computer ------------------------------------------------------------
def start_operator():
    sh(["docker", "build", "-q", "-t", OPERATOR, "-f", HERE + "/operator.Dockerfile", HERE])
    sh(["docker", "run", "-d", "--init", "--name", OPERATOR, "--hostname", "laptop", "--network", OPERATOR, "--dns", "192.88.99.1",
        "-v", HERE + ":/journey:ro", "-v", WORLD + "/tls/ca.pem:/usr/local/share/ca-certificates/journey.crt:ro",
        "-v", WORLD + "/tls/acme-root.pem:/usr/local/share/ca-certificates/journey-acme.crt:ro", OPERATOR])
    sh(["docker", "exec", "-u", "root", OPERATOR, "update-ca-certificates"], quiet=True)


def agent():
    op("rm -f ~/.ssh/agent.sock; ssh-agent -a ~/.ssh/agent.sock >/dev/null", where=".")
    person("ssh-add-github", "ssh-add ~/.ssh/id_ed25519", ["passphrase=@github-key"], where=".")


@step("Prepare the operator's computer with SETTING-UP.md, steps 1 to 3")
def operator():
    start_operator()
    with open(WORLD + "/github/token", encoding="utf-8") as f:
        token = f.read()
    op("""mkdir -p ~/logs ~/.ssh && chmod 700 ~/.ssh
cat >~/.journey <<'X'
export PATH="$HOME/.local/bin:$PATH" LANG=C.UTF-8 TERM=dumb SSH_AUTH_SOCK=$HOME/.ssh/agent.sock
X""", where=".")
    # Step 1. A person chooses SSH and lets gh make the key; the sign-in in a browser has no stand-in.
    person("github-key", "ssh-keygen -q -t ed25519 -f ~/.ssh/id_ed25519", ["passphrase=@github-key"], where=".")
    agent()
    pub = " ".join(op("cat ~/.ssh/id_ed25519.pub", where=".", quiet=True).split()[:2])
    with open(WORLD + "/github/keys.json", "w", encoding="utf-8") as f:
        json.dump([{"id": 0, "title": "the owner's computer", "key": pub, "read_only": False}], f)
    os.chmod(WORLD + "/github/keys.json", 0o644)
    op("gh auth login --with-token --git-protocol ssh --skip-ssh-key && gh auth status", where=".", stdin=token)
    # The guide does not say that Git needs a name and an address before the first commit.
    op(f"git config --global user.name 'Clinic Owner' && git config --global user.email {OWNER}", where=".")
    # Step 2. The first contact shows GitHub's fingerprint and asks.
    person("clone", f"gh repo clone {SLUG} -- --recurse-submodules", [r"continue connecting=yes"], where=".")
    install_tools()


def install_tools():
    """Step 3: run the commands that setup-laptop prints, until it has nothing left to ask for."""
    out = op("scripts/new-server setup-laptop", ok=None)
    if out.code == 0:
        raise Failure("ERROR: setup-laptop found nothing to install on a computer that has only git, gh and Python")
    commands = printed(out)
    for c in (one(commands, "apt-get install"), one(commands, "^pipx install")):
        op(c, quiet=True)
    release_tools()
    if "Every tool new-server needs is installed" not in op("scripts/new-server setup-laptop"):
        raise Failure("ERROR: setup-laptop still misses a tool after a person did what it says")


def release_tools():
    """sops, age and the AWS CLI, from the pages that setup-laptop names, in Machine's own pinned versions."""
    pins = {}
    with open(HERE + "/../../pins/host-tools.yml", encoding="utf-8") as f:
        for v, digest, repo in re.findall(r"amd64: \{version: (\S+), sha256: ([0-9a-f]{64})\}\s+# (\S+)", f.read()):
            pins[repo] = (v, digest)
    (sops, sops_sum), (age, age_sum) = pins["getsops/sops"], pins["FiloSottile/age"]
    op(f"""set -e
curl -fsSL -o sops https://github.com/getsops/sops/releases/download/{sops}/sops-{sops}.linux.amd64
curl -fsSL -o age.tgz https://github.com/FiloSottile/age/releases/download/{age}/age-{age}-linux-amd64.tar.gz
printf '%s  %s\\n' {sops_sum} sops {age_sum} age.tgz | sha256sum -c -
sudo install -m 0755 sops /usr/local/bin/sops
tar xzf age.tgz && sudo install -m 0755 age/age age/age-keygen /usr/local/bin/
sudo apt-get install -y -qq unzip >/dev/null
curl -fsSL -o aws.zip https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip && unzip -q aws.zip && sudo ./aws/install >/dev/null
rm -rf sops age age.tgz aws aws.zip""", where="logs")


@step("Set up signing and the settings of a server without AWS")
def repository_settings():
    # Step 5 of the guide.
    op("sed -i 's/@your-github-handle/@clinic-owner/' .github/CODEOWNERS")
    person("signing", "bash scripts/setup.sh signing", ["passphrase=@signing-key"])
    person("ssh-add-signing", "ssh-add ~/.ssh/git-signing", ["passphrase=@signing-key"])
    op("git add .github/CODEOWNERS && git commit -m 'Name the code owner' && git push origin main")
    # Without an AWS profile, docs/03 asks for the keys and these settings before the first run.
    out = op("bash scripts/setup.sh age-keys --recovery")
    recovery = re.search(r"written to (/\S+/recovery-key\.txt)", out)[1]
    op(f"""set -e
owner=$(age-keygen -y ~/.config/sops/age/keys.txt) recovery=$(age-keygen -y {recovery})
sed -i "s/<owner public key>/$owner/; s/<recovery public key>/$recovery/" .sops.yaml
mkdir -p ~/passwords && cp {recovery} ~/passwords/recovery-key && rm -r $(dirname {recovery})""")

    def put(where, value):
        op(f"bash scripts/set-app-secret.sh {where}", stdin=value, quiet=True)
    for key, value in (("AWS_ACCESS_KEY_ID", SETTINGS["S3_KEY_ID"]), ("AWS_SECRET_ACCESS_KEY", SETTINGS["S3_SECRET"]),
                       ("AWS_DEFAULT_REGION", REGION), ("KEEP_DAILY", "7"), ("KEEP_WEEKLY", "4"), ("KEEP_MONTHLY", "6")):
        put(f"--backup-config {key}", value)
    for app in ("ntfy", "auth"):
        backup_settings(app, op(f"cat backup/services/{app}.env.example", quiet=True))
    for key, value in (("log_export_s3_uri", f"s3://{ALIAS}-logs/logs"),
                       ("log_export_aws_access_key_id", SETTINGS["S3_KEY_ID"]), ("log_export_aws_secret_access_key", SETTINGS["S3_SECRET"]),
                       ("notify_fallback_url", "https://ntfy.sh/" + SETTINGS["TOPIC"])):
        put(f"--host {key}", value)
    op("git add .sops.yaml secrets && git commit -q -m 'Settings of this server' && git push origin main")


def backup_settings(app, example, **change):
    rows = dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.+)$", example, re.M))
    rows.update(RESTIC_REPOSITORY=f"s3:s3.amazonaws.com/{ALIAS}-backups/backups/{app}", RESTIC_PASSWORD=secrets.token_urlsafe(32), **change)
    for key, value in rows.items():
        op(f"bash scripts/set-app-secret.sh --backup --create {app} {key}", stdin=value, quiet=True)


@step("Set up the server with new-server")
def set_up_server():
    with open(WORLD + "/root-key", encoding="utf-8") as f:
        op("umask 077; cat >~/.ssh/provider-root", where=".", stdin=f.read())
    person("init", "scripts/new-server init --root-key-file ~/.ssh/provider-root", [
        f"The server's domain:={DOMAIN}", f"The owner's email address:={OWNER}", "The class of data=public",
        "Where the server comes from:=existing", f"public IPv4 address:={FIRST}", "The user that the provider=root",
        "How that user signs in=auto", "SSH private key for that user:=~/.ssh/provider-root", "host key fingerprint=",
        "The AWS CLI profile=", f"The SMTP server={MAIL_HOST}", "The sender address=", "DNS records are set:=manual",
        f"The ping URL=https://hc-ping.com/{SETTINGS['PING']}", "passphrase=@admin-key"])
    op("scripts/new-server run --dry-run")
    # The dry run writes the inventory. The region of the log bucket is a setting that the person adds there.
    op(f"sed -i 's/^        {ALIAS}:$/&\\n          log_export_aws_region: {REGION}/' ansible/inventory.yml && grep -n log_export_aws_region ansible/inventory.yml"
       " && git add ansible/inventory.yml && git commit -q -m 'Name the region of the log bucket' && git push origin main")
    watch = HostKey(FIRST, 2)
    out = new_server_run("run", "scripts/new-server run", watch, ok=(0, 3))
    if out.code == 3:
        out = new_server_run("run-reviewed", one(printed(out), "--image-findings-reviewed"), watch)
    rows = re.findall(r"^\s+Type:?\s+(\S+)\n\s+Name:?\s+(\S+)\n\s+Value:?\s+(\S+)", out, re.M)
    if not rows:
        raise Failure("ERROR: new-server printed no DNS records")
    print("records:", rows)
    dns([name for kind, name, _ in rows if kind == "A"], rows[0][2])
    again = one(printed(out), r"^scripts/new-server run")
    until("every hostname has its certificate", 25, lambda: box(FIRST, "sudo -n /usr/local/sbin/vps-dns-arrival status", ok=None).strip() == "done", 20)
    out = new_server_run("run-again", again)
    if "answers with a trusted TLS certificate" not in out:
        raise Failure("ERROR: new-server does not say that the site answers: " + out[-500:])
    return one(printed(out), "TOTP_SETUP_CODE")


def review_image(where):
    """The image check stops on the two authorities that this test puts into the
    blank image. A person reads the report, and goes on when it holds nothing else."""
    report = op("cat $(ls -t reports/image-verify-*/report.txt | head -n 1)", where=where, quiet=True)
    flags = [ln for ln in report.splitlines() if ln.startswith("FLAG")]
    print("the image check's findings:", *flags, sep="\n")
    if len(flags) != 1 or not re.fullmatch(r"FLAG\s+2 file\(s\) under /usr/local/share, which no package manages", flags[0].strip()):
        raise Failure("ERROR: the image check has findings that the test does not explain: " + "; ".join(flags))


def new_server_run(name, command, on_line=None, ok=(0,)):
    out = person(name, command, ["passphrase for .*admin=@admin-key", "[Pp]assphrase=@admin-key", "Value for SMTP_USERNAME=@mail-user", "Value for SMTP_PASSWORD=@mail-password"],
                 on_line=on_line, ok=ok)
    if out.code == 3:
        if "Stop code: image-finding" not in out:
            raise Failure(out)
        review_image("server")
    return out


@step("Restart the server and run the final check, as step 10 says")
def final_check(ip=FIRST):
    restart(ip)
    # The guide says to wait about two minutes, and gives this command to see that the server is back.
    time.sleep(120)
    op(f"ssh {ALIAS} true")
    op(f"bash scripts/post-provision-smoke-test.sh {ALIAS} --require-backup --strict")


def boot_id(ip):
    r = box(ip, "cat /proc/sys/kernel/random/boot_id", ok=None, quiet=True)
    return r.strip().splitlines()[-1] if r.code == 0 and r.strip() else ""


def restart(ip):
    was = boot_id(ip)
    op(f"ssh {ALIAS} sudo reboot", ok=None)
    until("the restart", 8, lambda: boot_id(ip) not in ("", was), 5)


# --- the apps ---------------------------------------------------------------------------
@step("Sign in for the first time, with the setup code and an authenticator")
def first_sign_in(command):
    code = op(command, quiet=True).strip()
    browser(f"setup {OWNER}", stdin=code)


def gas_images():
    """The newest commit of Gas that has a published image, and the one before it."""
    src = WORLD + "/gas"
    sh(["git", "clone", "-q", "https://github.com/backbar-dev/gas", src])
    sh(["git", "checkout", "-q", os.environ.get("GAS") or "origin/main"], cwd=src)
    found = []
    for commit in sh(["git", "log", "--first-parent", "--format=%H", "-20"], cwd=src, quiet=True).split():
        p = sh(["docker", "buildx", "imagetools", "inspect", f"ghcr.io/backbar-dev/gas:sha-{commit}", "--format", "{{.Manifest.Digest}}"], ok=None, quiet=True)
        if p.code == 0 and p.strip().startswith("sha256:"):
            found.append(f"ghcr.io/backbar-dev/gas:sha-{commit}@{p.strip()}")
        if len(found) == 2:
            return found
    raise Failure("ERROR: Gas has no two published images")


def push(message):
    """Check, sign and push a change as docs/16 says, and wait until the server runs it."""
    op("git add -A && python3 scripts/server-push check")
    op("cat >~/message && python3 scripts/server-push sign ~/message", stdin=message + "\n")
    return op("git rev-parse HEAD", quiet=True).strip()


def live(commit, ip=FIRST, minutes=40):
    def done():
        r = box(ip, "sudo -n vps-deployd status --summary", ok=None, quiet=True)
        try:
            d = json.loads(r[r.index("{"):])
        except ValueError:
            return False
        if d.get("new_head") != commit or d.get("exit_code") is None or d.get("state") == "skipped":
            return False
        held = [x for k in ("held_services", "held_apps", "precheck_held") for x in d.get(k) or []]
        if d["state"] != "committed" or d["exit_code"] != 0 or held:
            log = box(ip, "sudo -n journalctl -u auto-deploy.service -o cat --no-pager -n 60", ok=None)
            raise Failure(f"ERROR: the server did not take {commit[:7]}: {json.dumps(d)}\n{log}")
        return d
    return until(f"the deploy of {commit[:7]}", minutes, done)


def url(app):
    return f"https://{app}.{DOMAIN}/notes"


def put_file(path, text):
    op(f"mkdir -p $(dirname {path}) && cat >{path}", stdin=text, quiet=True)


def declared(image):
    with open(WORLD + "/gas/backbar.yaml", encoding="utf-8") as f:
        put_file("apps/notes/backbar.yaml", f.read())
    decisions = f"backbar-decisions: 1\nimage: {image}\n"
    put_file("apps/notes/backbar-decisions.yaml", decisions)
    # The check names each public page that the app asks for. A person reads the list, and grants it.
    asked = re.findall(r"Add under grants: public: \[\{ (path: \S+, methods: \[[A-Z, ]+\]), why", op("python3 scaffold/scripts/server/check-backbar.py notes", ok=None))
    if asked:
        put_file("apps/notes/backbar-decisions.yaml", decisions + "grants:\n  public:\n"
                 + "".join(f'    - {{ {a}, why: "The public pages of the notes app" }}\n' for a in asked))
    op("python3 scaffold/scripts/server/check-backbar.py notes && python3 scaffold/scripts/server/render-backbar-compose.py notes")


def composed(image):
    src = WORLD + "/gas/deploy/apps/starterapp/"
    for app, subnet in (("starterapp", "201"), ("olderapp", "202")):
        for name in ("docker-compose.yml", "starterapp.caddy", ".env.example"):
            with open(src + name, encoding="utf-8") as f:
                text = f.read().replace("starterapp", app).replace("10.232.201.", f"10.232.{subnet}.")
            put_file(f"apps/{app}/" + name.replace("starterapp", app), text.replace("ghcr.io/OWNER/REPO:main", image))


@step("Install three copies of Gas")
def install_apps(image):
    declared(image)
    composed(image)
    for app in ("starterapp", "olderapp"):
        op(f"bash scripts/set-app-secret.sh {app} PUBLIC_URL", stdin=f"https://{app}.{DOMAIN}", quiet=True)
        op(f"bash scripts/set-app-secret.sh {app} GATEWAY_ASSERTION", stdin="enforce" if app == "starterapp" else "warn", quiet=True)
    with open(WORLD + "/gas/deploy/apps/starterapp/backup.env.example", encoding="utf-8") as f:
        example = f.read()
    backup_settings("notes", "")
    backup_settings("starterapp", example)
    # A server that was set up earlier names the folder of the hourly copy, whatever the example says today.
    backup_settings("olderapp", "", SERVICE_NAME="olderapp", BACKUP_PATHS="/var/lib/docker/volumes/deploy_olderapp_data/_data/snapshot")
    op("printf '  - apps/%s/docker-compose.yml\\n' " + " ".join(APPS) + " >>docker-compose.yml && bash scaffold/docker/render-caddy-routes.sh")
    dns([f"{a}.{DOMAIN}" for a in APPS], FIRST)
    live(push("Install three copies of the notes app"))
    for app in APPS:
        until(f"https://{app}.{DOMAIN}", 10, lambda a=app: op(f"curl -sS -o /dev/null --max-time 10 https://{a}.{DOMAIN}/", ok=None).code == 0)
        browser(f"visitor {url(app)}")
        browser(f"give {app} user {OWNER}")


def marked(word, app):
    return [f"{word} {n} in {app} & <kept>" for n in range(1, 9)]


@step("Save marked records through the gateway")
def save_records(word):
    for app in APPS:
        for n, text in enumerate(marked(word, app)):
            browser(f"save {url(app)} '{text}'", quiet=n > 0)
    still_there()


ROWS = r'''
import json, sqlite3, subprocess, sys
names = subprocess.run(["docker", "ps", "-q", "--filter", "label=com.docker.compose.service=" + sys.argv[1]], capture_output=True, text=True, check=True).stdout.split()
data = {m["Source"] for c in json.loads(subprocess.run(["docker", "inspect", *names], capture_output=True, text=True, check=True).stdout) for m in c["Mounts"] if m["Destination"] == "/data"}
assert len(data) == 1, f"ERROR: {sys.argv[1]} has the data folders {data}"
db = sqlite3.connect(f"file:{data.pop()}/{sys.argv[2]}?mode=ro", uri=True)
print("ROWS " + json.dumps(db.execute("select id, body, created_at from notes order by id").fetchall()))
'''


def rows(ip, app, file="app.db"):
    """The records in the file that the running app has open."""
    out = box(ip, f"sudo -n python3 -I - {app} {file}", stdin=ROWS, quiet=True)
    return json.loads(out[out.index("ROWS ") + 5:].splitlines()[0])


# The records that the journey has seen in each app, in order. Empty until the first are saved.
KNOWN = {}


def still_there():
    """Require every record seen so far, unchanged and in its place, and remember the ones that came after them."""
    for app in APPS:
        now, seen = rows(FIRST, app), KNOWN.get(app, [])
        if not now or now[:len(seen)] != seen:
            lost = [r for r in seen if r not in now]
            raise Failure(f"ERROR: {app} no longer has the records that it had: {len(lost)} of {len(seen)} are gone or changed "
                          f"(first {lost[:1]}), and it holds {len(now)}")
        KNOWN[app] = now


# What the sign-in gateway keeps for good. The authenticator secrets, which it stores encrypted, are shown as hashes.
GATEWAY_ROWS = r'''
import hashlib, json, sqlite3, subprocess
def read(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    out = {}
    for t in ("groups", "group_members", "role_assignments", "suspensions", "totp_secrets", "admin_events"):
        found = [list(r) for r in db.execute(f"select * from {t} order by 1, 2")]
        out[t] = [[r[0], hashlib.sha256(str(r[1]).encode()).hexdigest()[:16]] for r in found] if t == "totp_secrets" else found
    return out
names = subprocess.run(["docker", "ps", "-q", "--filter", "label=com.docker.compose.service=auth"], capture_output=True, text=True, check=True).stdout.split()
data = {m["Source"] for c in json.loads(subprocess.run(["docker", "inspect", *names], capture_output=True, text=True, check=True).stdout) for m in c["Mounts"] if m["Destination"] == "/data"}
assert len(data) == 1, f"ERROR: the gateway has the data folders {data}"
print("ROWS " + json.dumps(read(data.pop() + "/auth.db")))
'''


def gateway_rows(ip):
    out = box(ip, "sudo -n python3 -I -", stdin=GATEWAY_ROWS, quiet=True)
    return json.loads(out[out.index("ROWS ") + 5:].splitlines()[0])


def check_gateway(ip, mode):
    """The gateway's groups, roles, authenticators and administrators' actions."""
    with open(WORLD + "/gateway.json", encoding="utf-8") as f:
        same_gateway(gateway_rows(ip), json.load(f)[mode])


def same_gateway(have, want):
    for table, rows_ in want.items():
        if table == "suspensions":
            # A suspension that the gateway repeats names the restore, and not the administrator.
            rows_, have[table] = [r[:1] for r in rows_], [r[:1] for r in have[table]]
        lost = [r for r in rows_ if r not in have[table]]
        new = [r for r in have[table] if r not in rows_]
        # Work after the rebuild adds actions, and nothing else.
        if lost or (new and table != "admin_events"):
            raise Failure(f"ERROR: the gateway's table {table} has lost {len(lost)} of {len(rows_)} rows (first {lost[:1]}) and gained {len(new)} (first {new[:1]})")
    if empty := [t for t, r in want.items() if not r]:
        raise Failure(f"ERROR: the gateway had nothing to compare in {empty}")
    print("the gateway has the same " + ", ".join(f"{len(r)} {t}" for t, r in want.items()))


def shown(app):
    return [json.loads(ln) for ln in browser(f"notes {url(app)}", quiet=True).splitlines() if ln.startswith('"')]


def compare(app, have, want, where):
    if have == want:
        print(f"{app}: {len(have)} records in {where}, each the same as before")
        return
    lost, new = [r for r in want if r not in have], [r for r in have if r not in want]
    raise Failure(f"ERROR: {app} has {len(have)} records in {where} and should have {len(want)}: "
                  f"{len(lost)} are missing (first {lost[:1]}), {len(new)} are not expected (first {new[:1]})")


def check_page(app, want):
    compare(app, shown(app), [r[1] for r in reversed(want)][:50], "its page")


def check_all(ip, want, page=True):
    wrong = []
    for app in APPS:
        try:
            compare(app, rows(ip, app), want[app], "its database file")
            if page:
                check_page(app, want[app])
        except Failure as e:
            print(e, flush=True)
            wrong.append(str(e))
    if wrong:
        raise Failure("\n".join(wrong))


def saving(app, word):
    """Save a record a second until stop() is called, and return each record with the app's answer."""
    path = f"logs/{word}-{app}"
    t = threading.Thread(target=lambda: browser(f"saves {url(app)} {word} ~/{path}", ok=None, quiet=True))
    t.start()

    def stop():
        op(f"touch ~/{path}.stop", where=".")
        t.join(60)
        answers = [ln.split() for ln in op(f"cat ~/{path}", where=".", quiet=True).splitlines()]
        return [(f"{word} {n}", code) for n, code in answers]
    return stop


# A save is sent every second, so these are the ones from after the change.
LAST = 3


def check_accepted(app, answers):
    """An accepted save is there once, one without that answer at most once, and the app accepts saves again at the end."""
    bodies = [r[1] for r in rows(FIRST, app)]
    accepted = [text for text, code in answers if code == "303"]
    wrong = [a for a in accepted if bodies.count(a) != 1]
    print(f"{app}: {len(accepted)} of {len(answers)} saves were accepted, and {len(accepted) - len(wrong)} of them are there once")
    if wrong or not accepted:
        raise Failure(f"ERROR: {app} accepted {len(accepted)} saves, and {len(wrong)} of them are not there exactly once (first {wrong[:1]})")
    if twice := [text for text, _ in answers if bodies.count(text) > 1]:
        raise Failure(f"ERROR: {app} holds {len(twice)} saves more than once (first {twice[:1]})")
    if len(answers) < LAST or any(code != "303" for _, code in answers[-LAST:]):
        raise Failure(f"ERROR: {app} did not accept the last {LAST} saves: {answers[-LAST:]}")


@step("Deploy an ordinary update while a person saves records")
def update(image):
    stop = saving("notes", "update")
    try:
        declared(image)
        composed(image)
        op("bash scaffold/docker/render-caddy-routes.sh")
        live(push("Update the notes app"))
        time.sleep(LAST + 2)
    finally:
        answers = stop()
    check_accepted("notes", answers)
    for app in APPS:
        got = box(FIRST, f"sudo -n sh -c \"docker inspect -f '{{{{.Config.Image}}}}' \\$(docker ps -q --filter label=com.docker.compose.service={app})\"", quiet=True)
        if image.split("@")[1] not in got:
            raise Failure(f"ERROR: {app} does not run the new image: {got}")
    still_there()


@step("Move the server to a newer Theatre while a person saves records")
def newer_theatre(commit):
    """Theatre's changes since the server was made, applied to its repository beside its own changes."""
    src, held, pinned = WORLD + "/theatre", gateway_rows(FIRST), {}
    commit = sh(["git", "rev-parse", "--verify", commit + "^{commit}"], cwd=src, quiet=True).strip()
    if sh(["git", "diff", "--name-only", "HEAD", commit, "--", "scaffold"], cwd=src, quiet=True).strip():
        raise Failure("ERROR: the two Theatre commits pin different Machine commits, which this step does not move")
    patch = sh(["git", "diff", "--full-index", "HEAD", commit], cwd=src, quiet=True)
    for app in ("auth", "ntfy"):
        text = sh(["git", "show", f"{commit}:apps/{app}/docker-compose.yml"], cwd=src, quiet=True)
        pinned[app] = re.search(r"^    image: \S*(?:interlock|ntfy):\S+@(sha256:[0-9a-f]{64})", text, re.M)[1]
    stop = saving("notes", "theatre")
    try:
        op("git apply --3way --index", stdin=patch)
        op("bash scaffold/docker/render-caddy-routes.sh")
        live(push("Take the changes of a newer Theatre"))
        time.sleep(LAST + 2)
    finally:
        answers = stop()
    check_accepted("notes", answers)
    for app, digest in pinned.items():
        got = box(FIRST, f"sudo -n sh -c \"docker inspect -f '{{{{.Config.Image}}}}' \\$(docker ps -q --filter label=com.docker.compose.service={app})\"", quiet=True)
        if digest not in got:
            raise Failure(f"ERROR: {app} does not run the image of the newer Theatre: {got}")
        print(f"{app} runs {digest}")
    still_there()
    same_gateway(gateway_rows(FIRST), held)
    browser(f"signin {OWNER}")
    version("Theatre after the update", commit)


# How each deploy of a commit ended, from the engine's own journal (docs/deploy-engine.md, "The journal and reconcile").
DEPLOYS = r'''
import glob, json, sys
records = [json.load(open(p)) for p in glob.glob("/var/lib/vps-deploy/journal/*.json")]
print("DEPLOYS " + json.dumps([r["state"] for r in sorted(records, key=lambda r: r.get("seq", 0)) if r.get("new_head") == sys.argv[1]]))
'''


def deploys(ip, commit):
    out = box(ip, f"sudo -n python3 -I - {commit}", stdin=DEPLOYS, quiet=True)
    return json.loads(out[out.index("DEPLOYS ") + 8:].splitlines()[0])


@step("Cut the power in the middle of an update while a person saves records")
def power_cut():
    was = boot_id(FIRST)
    stop = saving("notes", "cut")
    try:
        op("sed -i 's#default: \"UTC\"#default: \"Australia/Melbourne\"#' apps/notes/backbar.yaml && grep -q Melbourne apps/notes/backbar.yaml"
           " && python3 scaffold/scripts/server/render-backbar-compose.py notes && bash scaffold/docker/render-caddy-routes.sh")
        ended = threading.Event()

        def wait():
            box(FIRST, "sudo -n timeout 2400 bash -c \"read -r _ < <(docker events --filter label=com.docker.compose.service=notes --filter event=die --format die)\"", ok=None)
            ended.set()
        threading.Thread(target=wait, daemon=True).start()
        commit = push("Set the time zone of the notes app")
        if not ended.wait(2400):
            raise Failure("ERROR: the update did not replace the running app within 40 minutes")
        world("cut", "first")
        until("the restart after the power cut", 8, lambda: boot_id(FIRST) not in ("", was), 5)
        ended_at = live(commit)["updated"]
        until("the app answers again", 10, lambda: op(f"curl -sS -o /dev/null -w '%{{http_code}}' --max-time 10 {url('notes')}", ok=None).strip().endswith("302"))
        time.sleep(LAST + 2)
    finally:
        answers = stop()
    # The engine closes the record of the deploy that the cut stopped as interrupted, and a new deploy finishes the work.
    if "interrupted" not in (states := deploys(FIRST, commit)):
        raise Failure(f"ERROR: the server has no interrupted deploy of {commit[:7]}, so the cut interrupted nothing: {states}")
    started = int(box(FIRST, "awk '/^btime /{print $2}' /proc/stat", quiet=True).split()[-1])
    if calendar.timegm(time.strptime(ended_at[:19], "%Y-%m-%dT%H:%M:%S")) <= started:
        raise Failure(f"ERROR: the deploy had already ended at {ended_at}, before the power was cut, so the cut interrupted nothing")
    print(f"\nthe cut interrupted a deploy of this commit, and the newest deploy of this commit ended at {ended_at}, after the restart")
    env = box(FIRST, "sudo -n sh -c \"docker inspect -f '{{.Config.Env}}' \\$(docker ps -q --filter label=com.docker.compose.service=notes)\"", quiet=True)
    if "Australia/Melbourne" not in env:
        raise Failure("ERROR: the app does not have the new setting after the power cut")
    check_accepted("notes", answers)
    still_there()


@step("Back up the server and send its logs away")
def back_up():
    # The hourly copy that olderapp's backup names is written when the app starts.
    box(FIRST, "sudo -n sh -c 'docker restart $(docker ps -q --filter label=com.docker.compose.service=olderapp)'")

    def written():
        try:
            return rows(FIRST, "olderapp", "snapshot/app.db") == rows(FIRST, "olderapp")
        except Failure:
            return False
    until("the hourly copy of the restarted app", 5, written, 5)
    start_unit("backup")
    start_unit("log-export")


def start_unit(unit):
    r = box(FIRST, f"sudo -n systemctl start {unit}.service; systemctl show {unit}.service -p Result --value")
    if r.strip().splitlines()[-1] != "success":
        raise Failure(box(FIRST, f"sudo -n journalctl -u {unit}.service -o cat --no-pager -n 40", ok=None) + f"\nERROR: {unit}.service did not succeed")


@step("Change a setting of the server, which the server then applies by itself")
def host_apply():
    """Nobody runs a play here. The unit is started as its timer starts it every night."""
    op(f"sed -i 's/^        {ALIAS}:$/&\\n          host_apply_window_text: the window of the journey/' ansible/inventory.yml && grep host_apply_window_text ansible/inventory.yml")
    commit = push("Name the window in which the server applies its settings")
    live(commit)
    box(FIRST, "sudo -n systemctl start --no-block vps-host-apply.service")
    until("the end of the host apply", 60, lambda: re.search(r"^(inactive|failed)$", box(
        FIRST, "systemctl show vps-host-apply.service -p ActiveState --value", ok=None, quiet=True), re.M), 30)
    applied = box(FIRST, "sudo -n cat /var/lib/vps-site-applied-repo /etc/vps-scaffold/host-apply.env", quiet=True)
    if commit not in applied or "HOST_APPLY_WINDOW=the window of the journey\n" not in applied:
        raise Failure(box(FIRST, "sudo -n journalctl -u vps-host-apply.service -o cat --no-pager -n 40", ok=None)
                      + f"\nERROR: the server did not apply the setting of {commit[:7]} by itself")
    still_there()


@step("Make a group and suspend a person")
def people():
    browser(f"group theatre-staff {STAYS} {LEAVES}")
    browser(f"give notes user {STAYS}")
    browser(f"give notes user {LEAVES}")
    browser(f"suspend {AWAY}")


@step("Remove one person and suspend another after the last backup")
def removals():
    """Only the gateway's own record of removals, which leaves the server with the logs, can bring these back."""
    held = gateway_rows(FIRST)
    browser(f"take notes user {LEAVES}")
    browser(f"leave theatre-staff {LEAVES}")
    browser(f"suspend {GONE}")
    now = gateway_rows(FIRST)
    counts = [(t, len(held[t]), len(now[t])) for t in ("group_members", "role_assignments", "suspensions")]
    if [b - a for _, a, b in counts] != [-1, -1, 1]:
        raise Failure(f"ERROR: the gateway does not hold what the administrator did: {counts}")
    # The administrator's last actions are in no backup, so a rebuild cannot have them.
    now["admin_events"] = held["admin_events"]
    # restore.sh gives a drill no record of removals and says so, so a drill has what the backup held.
    with open(WORLD + "/gateway.json", "w", encoding="utf-8") as f:
        json.dump({"drill": held, "real": now}, f)
    start_unit("log-export")


@step("Keep what a rebuild needs")
def keep():
    still_there()
    want = dict(KNOWN)
    for app in APPS:
        bodies = [r[1] for r in want[app]]
        if wrong := [t for word in ("first", "second") for t in marked(word, app) if bodies.count(t) != 1]:
            raise Failure(f"ERROR: {app} does not have {len(wrong)} of the marked records exactly once (first {wrong[:1]})")
    check_all(FIRST, want)
    with open(WORLD + "/want.json", "w", encoding="utf-8") as f:
        json.dump(want, f)
    print({a: len(r) for a, r in want.items()})
    world("destroy", "first")
    # The tools are installed again on the next computer, as the guide says.
    sh(["bash", "-c", f"docker exec {OPERATOR} tar cf - -C /home/person --exclude=./.ssh/agent.sock --exclude=./.cache --exclude=./.local . >{WORLD}/home.tar"])
    world("stop")
    sh(["sudo", "tar", "czf", "/tmp/journey-kept.tar.gz", "-C", WORLD, "s3", "github", "tls/ca.pem", "tls/ca.key", "root-key", "root-key.pub",
        "settings.json", "records", "want.json", "gateway.json", "home.tar"])
    sh(["sudo", "chown", str(os.getuid()), "/tmp/journey-kept.tar.gz"])


# --- the rebuild ------------------------------------------------------------------------
@step("Bring back the outside world and the operator's computer")
def return_to_world():
    sh(["sudo", "tar", "xzpf", "/tmp/journey-kept.tar.gz", "-C", WORLD])
    sh(["sudo", "chown", "-R", str(os.getuid()), WORLD])
    with open(WORLD + "/settings.json", encoding="utf-8") as f:
        SETTINGS.update(json.load(f))
    machine_repository()
    world("up")
    start_operator()
    sh(["bash", "-c", f"docker exec -i {OPERATOR} tar xpf - -C /home/person <{WORLD}/home.tar"])


@step("Install the same tools on the operator's computer again")
def tools_again():
    install_tools()
    agent()
    person("ssh-add-signing", "ssh-add ~/.ssh/git-signing", ["passphrase=@signing-key"])
    person("ssh-add-admin", f"ssh-add ~/.ssh/{ALIAS}-admin", ["passphrase=@admin-key"])


@step("Rebuild the server with restore.sh")
def rebuild(mode):
    # docs/09: a fresh clone of the server's repository, with signing set up in it.
    op(f"gh repo clone {SLUG} rebuild -- --recurse-submodules", where=".")
    person("rebuild-signing", "bash scripts/setup.sh signing", ["passphrase=@signing-key"], where="rebuild")
    command, host_key, opened, done = f"scripts/restore.sh --{mode} --root-key ~/.ssh/provider-root {SECOND}", HostKey(SECOND, 4), Opened(), set()

    def watch(line):
        host_key(line)
        opened(line)
    for turn in range(1, 8):
        out = person(f"restore-{mode}-{turn}", command, ["passphrase for .*admin=@admin-key", "continue connecting=yes"], where="rebuild", on_line=watch, ok=None)
        commands = printed(out)
        if out.code == 0:
            break
        misplaced = re.search(r"vars\.env\.sops sets (\w+), which a drill must override\. Move it to ansible/inventory\.yml", out)
        if misplaced and mode == "drill" and misplaced[1] not in done:
            done.add(misplaced[1])
            to_inventory(misplaced[1])
            continue
        # The restore was refused before it began. A person can only run the command again, so
        # the journey does that once, goes on to look for more, and fails at its end.
        if "restoring all services from the latest snapshots..." in out and "could not confirm the data restore" in out \
                and "Restoring service:" not in out and "refused" not in done:
            done.add("refused")
            FAULTS.append("restore.sh stopped at the data restore before it began, and gave no reason, so the same command was run again")
            note(FAULTS[-1])
            continue
        # Each stop names what a person has to do. It is done once, as printed.
        todo = next((t for t, text in (("image", "The image has findings"), ("push", "push the signed re-key commit"),
                                       ("ledger", "record of removals.\n"), ("dns", "10/11 DNS cutover")) if text in out and t not in done), None)
        if out.code != (1 if todo == "image" else 2) or not todo:
            raise Failure(out)
        done.add(todo)
        if todo == "image":
            review_image("rebuild")
            command = command.replace(" --root-key", " --image-findings-reviewed --root-key")
        elif todo == "push":
            op(one(commands, "^git push origin HEAD:main"), where="rebuild")
        elif todo == "ledger":
            if "Install the package zstd first" in out:
                op("sudo apt-get install -y zstd", quiet=True)
            if "Install it first with: python3 -m pip install boto3" in out:
                raise Failure("ERROR: restore.sh asks for boto3 on a computer where setup-laptop installed it")
            reader(one(commands, "fetch-gateway-ledger"))
            command = one(commands, r"^scripts/restore\.sh .*--gateway-ledger")
        else:
            with open(WORLD + "/records", encoding="utf-8") as f:
                dns([ln.split()[1] for ln in f if ln.strip()], SECOND)
    else:
        raise Failure("ERROR: restore.sh stopped more often than docs/09 says")
    phase = box(SECOND, "sudo -n cat /var/lib/vps-deploy/restore-data-done", quiet=True).split()
    print("the server's record of the rebuild:", *phase)
    if phase[:1] != ["live" if mode == "real" else "restored"]:
        raise Failure(f"ERROR: the rebuild ended, and the server's record of it says {phase}")
    if mode == "real":
        opened.check()
    elif (command := one(commands, "^curl -sk --resolve")) not in BAD_COMMANDS:
        # A command that cannot be run fails in its own step, after the records have been compared.
        page = op(command, where="rebuild", quiet=True)
        # The first site can be the gateway, which answers with the way to its sign-in page.
        if "<html" not in page.lower() and '<a href="/login">' not in page:
            raise Failure("ERROR: the printed command shows no page of the drill server: " + page[:300])


def to_inventory(name):
    """Move a setting that is no secret from secrets/host to the inventory, as a drill asks."""
    note(f"The drill asked for {name} to be moved from secrets/host to the inventory first")
    op(f"""set -e
f=secrets/host/vars.env.sops
value=$(sops --decrypt --input-type dotenv --extract '["{name}"]' $f)
sed -i "s#^        {ALIAS}:\\$#&\\n          {name}: $value#" ansible/inventory.yml
grep -q '^          {name}: .' ansible/inventory.yml
sops unset --input-type dotenv --output-type dotenv $f '["{name}"]'
git commit -q -m 'Move {name} to the inventory' ansible/inventory.yml $f
git push -q origin HEAD:main""", where="rebuild")


class Opened:
    """The moment at which the sites open, which is before the long site play.
    A person signs in and reads the records then, while the rebuild goes on."""
    def __init__(self):
        self.thread, self.error, self.begun = None, None, time.time()

    def __call__(self, line):
        if "The sites are open: every hostname answers" in line and not self.thread:
            note(f"The sites were open {round((time.time() - self.begun) / 60)} minutes after restore.sh started")
            self.thread = threading.Thread(target=self.use)
            self.thread.start()

    def use(self):
        try:
            browser(f"signin {OWNER}")
            for app, want in wanted().items():
                check_page(app, want)
            print("a person signed in and read every record while the rebuild went on", flush=True)
        except Failure as e:
            self.error = e

    def check(self):
        if not self.thread:
            raise Failure("ERROR: restore.sh never said that the sites are open")
        self.thread.join()
        if self.error:
            raise Failure("ERROR: the sites were not usable when restore.sh said that they are open: " + first_error(self.error))


def wanted():
    with open(WORLD + "/want.json", encoding="utf-8") as f:
        return json.load(f)


def reader(command):
    """Fetch the ledger with credentials that can read the log bucket."""
    if command in BAD_COMMANDS:
        raise Failure(f"ERROR: this printed command cannot be run as it stands: {command}")
    op(f"export AWS_ACCESS_KEY_ID={SETTINGS['S3_KEY_ID']} AWS_SECRET_ACCESS_KEY={SETTINGS['S3_SECRET']} AWS_DEFAULT_REGION={REGION} "
       f"AWS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt; {command}", where="rebuild")


@step("Sign in again with the same authenticator")
def sign_in_again():
    browser(f"signin {OWNER}")


@step("Compare every record with the ones before the rebuild")
def compare_records(mode):
    # A drill's apps cannot send email, so nobody can sign in there, and the page is not read.
    check_all(SECOND, wanted(), page=mode == "real")
    check_gateway(SECOND, mode)


@step("Save a new record on the rebuilt server")
def save_after():
    for app in APPS:
        browser(f"save {url(app)} 'After the rebuild'")


def server(product):
    start_world(product)
    operator()
    repository_settings()
    boot("first", FIRST)
    op("mkdir -p ~/passwords && cat >~/passwords/mail-user", where=".", stdin=SETTINGS["MAIL_USER"])
    op("cat >~/passwords/mail-password", where=".", stdin=SETTINGS["MAIL_PASSWORD"])
    command = set_up_server()
    final_check()
    first_sign_in(command)
    new, old = gas_images()
    version("Gas", f"{old.split('sha-')[1][:40]}, then {new.split('sha-')[1][:40]}")
    install_apps(old)
    save_records("first")
    back_up()
    update(new)
    browser(f"signin {OWNER}")
    people()
    if os.environ.get("THEATRE_UPDATE"):
        newer_theatre(os.environ["THEATRE_UPDATE"])
    power_cut()
    browser(f"signin {OWNER}")
    host_apply()
    browser(f"signin {OWNER}")
    save_records("second")
    back_up()
    removals()
    printed_commands()
    keep()


@step("Start a blank server")
def boot(name, ip):
    new_server(name, ip)


def main():
    if sys.argv[1:2] in (["server"], ["rebuild"]):
        sh(["sudo", "install", "-d", "-m", "0755", "-o", str(os.getuid()), "-g", str(os.getgid()), WORLD, LOG])
    if sys.argv[1:] == ["server"]:
        server(os.environ["PRODUCT"])
    elif sys.argv[1:2] == ["rebuild"] and sys.argv[2:] in (["drill"], ["real"]):
        mode = sys.argv[2]
        return_to_world()
        tools_again()
        boot("second", SECOND)
        rebuild(mode)
        if mode == "real":
            sign_in_again()
        compare_records(mode)
        if mode == "real":
            save_after()
        diagnose()
        printed_commands()
        second_attempts()
    elif sys.argv[1:2] == ["leaks"] and len(sys.argv) == 3:
        leaks(sys.argv[2])
    elif sys.argv[1:] == ["summary"]:
        summary()
    else:
        sys.exit(__doc__)


def diagnose():
    """Keep the server's own account, when it still answers."""
    for ip in (FIRST, SECOND):
        out = box(ip, """sudo -n sh -c 'systemctl --failed --no-pager; docker ps -a; vps-deployd status --summary; free -m; df -h /;
                  for f in $(ls -t /var/lib/vps-host-apply/logs/* | head -n 2); do echo "== $f"; tail -n 150 "$f"; done;
                  echo "== journal"; journalctl --no-pager -o short-precise -n 6000'""",
                  ok=None, quiet=True)
        if len(out) > 500:
            with open(f"{LOG}/server-{ip}.log", "w", encoding="utf-8") as f:
                f.write(out)


def leaks(path):
    """Everybody can read an artifact of a public repository. PATH is an archive, or a folder of logs."""
    names = [k for k in os.environ if re.search(r"TOKEN|SECRET|PASSWORD|CREDENTIAL", k) and len(os.environ[k]) >= 16]
    values = {k: os.environ[k].encode() for k in names}
    shapes = {"a GitHub token": re.compile(rb"\b(ghs|ghp|ghu|ghr)_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}"),
              "a checkout credential": re.compile(rb"AUTHORIZATION: basic", re.I)}
    found = set()

    def public(data):
        """Whether this is, byte for byte, a file from Machine's own public history, such as a test with an invented token."""
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
        return subprocess.run(["git", "-C", HERE, "cat-file", "-e", blob], capture_output=True, check=False).returncode == 0

    def judge(name, data):
        found.update((k, name) for k, v in values.items() if v in data)
        # The tools' own files and tests hold examples of such tokens.
        if not re.search(r"\.(pack|idx|so|pyc)$|/(ansible|boto3|botocore|\.local)/", name):
            hits = [k for k, p in shapes.items() if p.search(data)]
            if hits and not public(data):
                found.update((k, name) for k in hits)

    def look(tar, where):
        for m in tar:
            if not m.isfile():
                continue
            data = tar.extractfile(m).read()
            if m.name.endswith("home.tar"):
                look(tarfile.open(fileobj=io.BytesIO(data)), m.name + ":")
            else:
                judge(where + m.name, data)
    if os.path.isdir(path):
        def refuse(e):
            raise e
        for folder, _, files in os.walk(path, onerror=refuse):
            for name in files:
                with open(os.path.join(folder, name), "rb") as f:
                    judge(os.path.join(folder, name), f.read())
    else:
        with tarfile.open(path) as t:
            look(t, "")
    print(f"looked for the values of {', '.join(names) or 'no variable'} and for the shapes of {', '.join(shapes)}")
    if found:
        sys.exit("ERROR: not published, because it holds " + "; ".join(f"{k} in {f}" for k, f in sorted(found)))


def unexpected():
    """Requests to an outside host that the journey does not know, from the logs of the stand-ins."""
    found = set()
    followed = WORLD + "/allowed-hosts"  # the list with its aliases, from world.sh
    with open(followed if os.path.exists(followed) else HERE + "/allowed-hosts.txt", encoding="utf-8") as f:
        allowed = [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
    known = allowed + [DOMAIN, "s3.amazonaws.com", f"s3.{REGION}.amazonaws.com", f"s3.dualstack.{REGION}.amazonaws.com",
                       "ntfy.sh", "hc-ping.com", "acme.journey.internal", MAIL_HOST, "arpa",
                       # Ubuntu's snap, Pro, firmware and time services ask for these by themselves, and get no answer here.
                       "api.snapcraft.io", "contracts.canonical.com", "cdn.fwupd.org", "ubuntu.pool.ntp.org"]

    def lines(name):
        try:
            with open(f"{LOG}/{name}", encoding="utf-8", errors="replace") as f:
                return f.read().splitlines()
        except OSError:
            return []
    for ln in lines("dns.log"):
        m = re.search(r"query\[(\w+)\] (\S+) from", ln)
        if m and "." in m[2] and not any(m[2].lower() == k or m[2].lower().endswith("." + k) for k in known):
            found.add(f"DNS asked for {m[2].lower()}, which is not on the list")
    for name in ("github-api.log", "github-git.log", "github-machine.log"):
        found |= {"GitHub was asked for something the journey does not know: " + ln.split("UNEXPECTED ", 1)[1] for ln in lines(name) if "UNEXPECTED " in ln}
    for ln in lines("front.json"):
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        host = r.get("request", {}).get("host", "")
        if r.get("status") == 404 and "amazonaws.com" not in host and host != "api.github.com":
            found.add(f"{r['request']['method']} https://{host}{r['request']['uri'].split('?')[0]} has no stand-in")
    for ln in lines("refused-connections.log"):
        m = re.search(r"SRC=(\S+) DST=(\S+).*PROTO=(\S+)(?:.*DPT=(\d+))?", ln)
        if m:
            found.add(f"{m[1]} tried to reach {m[2]} port {m[4] or '-'} ({m[3]}), which the router refused")
    return sorted(found)


def summary():
    out = []
    try:
        with open(WORLD + "/settings.json", encoding="utf-8") as f:
            SETTINGS.update(json.load(f))
        world("logs")
        sh(["bash", "-c", f"docker cp {OPERATOR}:/home/person/server/reports {LOG}/reports-server; docker cp {OPERATOR}:/home/person/rebuild/reports {LOG}/reports-rebuild; true"],
           quiet=True)
    except (OSError, Failure) as e:
        print("the logs of the stand-ins could not be kept:", first_error(e))
    try:
        with open(LOG + "/result.json", encoding="utf-8") as f:
            r = json.load(f)
    except OSError:
        r = {"steps": [], "notes": []}
        out.append("The journey did not start.")
    bad = next((s for s in r["steps"] if s["result"] != "passed"), None)
    if bad:
        out += [f"**Failed at:** {bad['name']}", "", "```text", bad["error"] or "the job ended during this step", "```", ""]
    out += [SETTINGS.get("TESTED", "")]
    out += ["| Step | Result | Minutes |", "| --- | --- | --- |"]
    out += [f"| {s['name']} | {s['result']} | {s['minutes'] if s['minutes'] is not None else ''} |" for s in r["steps"]]
    for title, rows_ in (("To read", r["notes"]), ("Requests to hosts that the journey does not know", unexpected())):
        if rows_:
            out += ["", f"**{title}**", ""] + [f"- `{x}`" for x in rows_[:40]]
    text = "\n".join(out) + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    if bad:
        print(f"::error title={bad['name']}::{bad['error'][:300]}")


if __name__ == "__main__":
    try:
        main()
    except Failure as e:
        if sys.argv[1] in ("server", "rebuild"):
            diagnose()
        sys.exit("\njourney.py: the journey failed: " + first_error(e))
