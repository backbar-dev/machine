#!/usr/bin/env python3
"""heartbeat-setup.py: the dead-man heartbeat through CloudWatch and ntfy.sh.

    heartbeat-setup.py enable [--server NAME] [--region ap-southeast-2] [--profile P] [--no-commit]
    heartbeat-setup.py setup  [--server NAME] [--region ap-southeast-2] [--profile P] [--dry-run] [--json]
    heartbeat-setup.py status [--server NAME] [--region ap-southeast-2] [--profile P] [--json]
    heartbeat-setup.py qr

enable is the one command for a server that has no CloudWatch heartbeat yet
(provision.sh runs it for a new server during its AWS stage). It runs setup,
then sets notify_heartbeat_cloudwatch: true in ansible/inventory.yml (and in
ansible/hosts when that file exists), re-seals ansible/hosts into
secrets/recovery.sops when the recovery set already holds a copy, and makes
one commit of the files it changed. The server then applies the setting by
itself once the commit is pushed. A second run changes nothing and sends no
test alarm. --server defaults to the inventory's one host.

Run it from the server repository, on the computer that holds the owner's age
key, after `aws login`. It uses the AWS CLI v2 and Python's standard library.

setup does each of the following only when it is not done already, so a
second run changes nothing:

1. It reads HEARTBEAT_NTFY_URL from secrets/recovery.sops. When the setting
   is missing, it makes a new topic URL (https://ntfy.sh/ and 32 random
   URL-safe characters) and stores it there with set-app-secret.sh
   --recovery. The URL is the only key to the topic, so the script never
   prints it and passes it to AWS on stdin.
2. It deploys cloudformation/heartbeat.yaml as the stack
   backbar-heartbeat-<server>.
3. It makes an access key for the stack's IAM user when the user has none,
   and writes the key into secrets/host/vars.env.sops as
   notify_heartbeat_aws_access_key_id and
   notify_heartbeat_aws_secret_access_key, through set-app-secret.sh --host.
   The key is never shown. A user whose key this repository does not hold is
   reported and left alone, because nothing here deletes a key.
4. It reads SNS's confirmation token from the ntfy.sh topic and confirms the
   subscription with --authenticate-on-unsubscribe, so a reader of the topic
   cannot unsubscribe it.
5. It sets the alarm to ALARM with a test reason, waits for that message to
   arrive at the topic, and writes commissioning/evidence/heartbeat.json.
   The evidence holds no URL, topic, key or token.

status checks the same things without changing anything and prints the
step's state (done, todo or blocked-on-human). qr shows the topic as a QR
code for the ntfy app (with qrencode, when it is installed), and is the only
command that prints the URL.

Every AWS command first checks that the AWS CLI holds temporary credentials
(`aws configure export-credentials --format process`: an access key ID that
begins with ASIA, and an expiry). A long-lived access key is refused with
"sign in with aws login".

NTFY_BASE may name a loopback URL in place of https://ntfy.sh, for the tests.
"""

import argparse
import datetime
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SCAFFOLD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEMPLATE = os.path.join(SCAFFOLD, "cloudformation", "heartbeat.yaml")
SERVER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]{1,2}$")
PROFILE_RE = re.compile(r"^[A-Za-z0-9_.+@-]{1,64}$")
URL_RE = re.compile(r"^https://ntfy\.sh/([A-Za-z0-9_-]{24,64})$")
TOKEN_RE = re.compile(r"Token: ([A-Za-z0-9]{16,1024})")
KEY_ID_RE = re.compile(r"^[A-Z0-9]{16,128}$")
SECRET_KEY_RE = re.compile(r"^[A-Za-z0-9/+=]{16,128}$")
URL_KEY = "HEARTBEAT_NTFY_URL"
HOST_KEY_ID = "notify_heartbeat_aws_access_key_id"
HOST_SECRET = "notify_heartbeat_aws_secret_access_key"
TEST_REASON = "Backbar commissioning test"
POLL_SECS = float(os.environ.get("HEARTBEAT_POLL_SECS", "5"))
PROGRESS_SECS = float(os.environ.get("HEARTBEAT_PROGRESS_SECS", "30"))
# The exit status when AWS accepted every request, and the test alarm's message
# did not arrive. new-server stops with its own message for it.
EXIT_NOT_RECEIVED = 4

JSON_OUT = False
SCRUB = []  # values that must never reach the terminal


class Refusal(Exception):
    """A stop that needs a person; the message says what to do."""


class NotReceived(Exception):
    """The test alarm's message did not arrive in time."""


def scrub(text):
    for value in SCRUB:
        if value:
            text = text.replace(value, "<hidden>")
    return text


def say(msg):
    print(scrub(f"heartbeat-setup: {msg}"), file=sys.stderr if JSON_OUT else sys.stdout, flush=True)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- the server repository and its encrypted settings ----------------------

def server_root():
    root = os.environ.get("SERVER_ROOT") or os.getcwd()
    root = os.path.abspath(root)
    if not os.path.isfile(os.path.join(root, ".sops.yaml")):
        raise Refusal(f"there is no .sops.yaml in {root}; run this from a server repository that uses SOPS")
    return root


def sops_dotenv(root, rel):
    """The decrypted KEY=VALUE pairs of a SOPS dotenv file, or {} if absent."""
    path = os.path.join(root, rel)
    if not os.path.exists(path):
        return {}
    p = subprocess.run(["sops", "--decrypt", "--input-type", "dotenv", "--output-type", "dotenv", rel],
                       cwd=root, capture_output=True, text=True)
    if p.returncode != 0:
        raise Refusal(f"sops could not decrypt {rel}; check that this computer holds the owner's age key")
    values = {}
    for line in p.stdout.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            values[k.strip()] = v
    return values


def set_secret(root, flag, key, value):
    """Write one setting with set-app-secret.sh, the value on stdin only."""
    shim = os.path.join(root, "scripts", "set-app-secret.sh")
    script = shim if os.path.isfile(shim) else os.path.join(SCAFFOLD, "scripts", "server", "set-app-secret.sh")
    env = dict(os.environ, SERVER_ROOT=root)
    p = subprocess.run(["bash", script, flag, key], input=value, cwd=root, env=env,
                       capture_output=True, text=True)
    for stream in (p.stdout, p.stderr):
        for line in stream.splitlines():
            say("  " + line.replace(value, "<hidden>"))
    if p.returncode != 0:
        raise Refusal(f"set-app-secret.sh could not write {key}; nothing else was changed after that")


# --- the inventory ----------------------------------------------------------

INV_YML = os.path.join("ansible", "inventory.yml")
INV_INI = os.path.join("ansible", "hosts")
FLAG = "notify_heartbeat_cloudwatch"


def inventory_server(root):
    """The name the heartbeat stack is made with: notify_heartbeat_server, or
    the inventory's one host."""
    path = os.path.join(root, INV_YML)
    if not os.path.isfile(path):
        raise Refusal(f"there is no {INV_YML} in {root}, so pass --server with the inventory's host name")
    try:
        import yaml
        data = yaml.safe_load(open(path, encoding="utf-8"))
        hosts = data["all"]["children"]["servers"]["hosts"]
    except Exception:
        raise Refusal(f"could not read the host from {INV_YML}; pass --server with the inventory's host name")
    if len(hosts) != 1:
        raise Refusal(f"{INV_YML} must list exactly one host; pass --server to choose the name")
    (name, hv), = hosts.items()
    return str((hv or {}).get("notify_heartbeat_server") or name)


def ini_set(path, key, value):
    """Set key=value on the first host line of the INI inventory. True if changed."""
    lines = open(path, encoding="utf-8").read().split("\n")
    in_servers, done, changed = False, False, False
    for i, line in enumerate(lines):
        if line.startswith("[servers]"):
            in_servers = True
            continue
        if line.startswith("["):
            in_servers = False
            continue
        if in_servers and not done and not line.lstrip().startswith("#") and "ansible_host=" in line:
            toks = line.split()
            found = False
            for j, t in enumerate(toks):
                if t.startswith(key + "="):
                    found = True
                    if t != f"{key}={value}":
                        toks[j] = f"{key}={value}"
                        changed = True
            if not found:
                toks.append(f"{key}={value}")
                changed = True
            lines[i] = " ".join(toks)
            done = True
    if changed:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
    return changed


def enable_in_inventory(root, region):
    """Turn the heartbeat on in the tracked inventory and the local INI one,
    in the region that holds the alarm.
    Returns the paths (relative to root) that changed and are tracked."""
    changed = []
    yml = os.path.join(root, INV_YML)
    if os.path.isfile(yml):
        setter = os.path.join(SCAFFOLD, "scripts", "server", "inventory-set.py")
        p = subprocess.run([sys.executable, "-I", setter, yml, f"notify_heartbeat_region={region}", f"{FLAG}=true"], capture_output=True, text=True)
        if p.returncode != 0:
            raise Refusal(f"could not set {FLAG} in {INV_YML}: {p.stderr.strip() or p.stdout.strip()}")
        if "unchanged" not in p.stdout:
            changed.append(INV_YML)
    ini = os.path.join(root, INV_INI)
    if os.path.isfile(ini):
        ini_set(ini, "notify_heartbeat_region", region)
        ini_set(ini, FLAG, "true")
        recovery = sops_dotenv(root, "secrets/recovery.sops")
        if "ANSIBLE_HOSTS_B64" in recovery:
            import base64
            want = base64.b64encode(open(ini, "rb").read()).decode()
            if recovery["ANSIBLE_HOSTS_B64"] != want:
                set_secret(root, "--recovery", "ANSIBLE_HOSTS_B64", want)
                changed.append("secrets/recovery.sops")
    if not os.path.isfile(yml) and not os.path.isfile(ini):
        raise Refusal(f"there is no {INV_YML} or {INV_INI}; set {FLAG}: true on the host in the inventory yourself")
    return changed


def enable(args):
    root = server_root()
    args.proven_is_enough = True
    result = setup(args)
    if not isinstance(result, dict) or result.get("holds") is not True:
        raise NotReceived("the test alarm did not reach the ntfy.sh topic, so the heartbeat is not turned on; run "
                          "this again in a few minutes")
    changed = enable_in_inventory(root, args.region)
    paths = [p for p in (INV_YML, "secrets/host/vars.env.sops", "secrets/recovery.sops",
                         "commissioning/evidence/heartbeat.json") if os.path.exists(os.path.join(root, p))]
    for p in changed:
        if p not in paths:
            paths.append(p)
    if args.no_commit:
        say(f"the heartbeat is on in the inventory. Commit these files: {' '.join(paths)}")
        return {"step": "heartbeat", "enabled": True, "committed": False, "paths": paths}
    inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root, capture_output=True, text=True)
    if inside.returncode != 0:
        say(f"this is not a git repository. Commit these files yourself: {' '.join(paths)}")
        return {"step": "heartbeat", "enabled": True, "committed": False, "paths": paths}
    subprocess.run(["git", "add", "--"] + paths, cwd=root, check=False)
    staged = subprocess.run(["git", "diff", "--cached", "--quiet", "--"] + paths, cwd=root)
    if staged.returncode == 0:
        say("the heartbeat was on already and nothing needed committing.")
        return {"step": "heartbeat", "enabled": True, "committed": False, "paths": paths}
    c = subprocess.run(["git", "commit", "-q", "-m", f"heartbeat: CloudWatch dead-man for {args.server}", "--"] + paths,
                       cwd=root, capture_output=True, text=True)
    if c.returncode != 0:
        raise Refusal("git could not commit (is commit signing set up?); the files are staged: "
                      + " ".join(paths))
    say("committed the heartbeat. Push it to main (git push origin HEAD:main); the server applies the setting by itself.")
    return {"step": "heartbeat", "enabled": True, "committed": True, "paths": paths}


# --- AWS --------------------------------------------------------------------

class Aws:
    def __init__(self, region, profile):
        self.region, self.profile = region, profile

    def base(self):
        cmd = ["aws"]
        if self.profile:
            cmd += ["--profile", self.profile]
        return cmd

    def check_session(self):
        p = subprocess.run(self.base() + ["configure", "export-credentials", "--format", "process"],
                           capture_output=True, text=True)
        try:
            creds = json.loads(p.stdout) if p.returncode == 0 else {}
        except ValueError:
            creds = {}
        key_id = str(creds.get("AccessKeyId", ""))
        if not key_id.startswith("ASIA") or not creds.get("Expiration"):
            raise Refusal("sign in with aws login: the AWS CLI does not hold temporary credentials, and this "
                          "script refuses a long-lived access key")

    def run(self, *args, stdin=None, ok_missing=None):
        cmd = self.base() + ["--region", self.region, "--output", "json"] + list(args)
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True)
        if p.returncode != 0:
            err = p.stderr.strip()
            if ok_missing and ok_missing in err:
                return None
            raise Refusal(f"aws {' '.join(args[:2])} failed: {scrub(err)[-600:]}")
        out = p.stdout.strip()
        if not out:
            return {}
        try:
            return json.loads(out)
        except ValueError:
            return {"text": out}


# --- ntfy.sh ----------------------------------------------------------------

def ntfy_base():
    base = os.environ.get("NTFY_BASE", "")
    if not base:
        return "https://ntfy.sh"
    parts = urllib.parse.urlsplit(base)
    host = parts.hostname or ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if parts.scheme not in ("http", "https") or not loopback:
        raise Refusal("NTFY_BASE may only name a loopback address, for the tests")
    return base.rstrip("/")


def ntfy_messages(topic, since):
    url = f"{ntfy_base()}/{topic}/json?poll=1&since={urllib.parse.quote(str(since))}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=30) as resp:
            text = resp.read(4 * 1024 * 1024).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        raise Refusal(f"could not read the ntfy topic ({exc.__class__.__name__})")
    out = []
    for line in text.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("event") == "message":
            out.append(m)
    return out


def wait_for(topic, since, match, wait):
    deadline = time.monotonic() + wait
    told = time.monotonic()
    while True:
        for m in reversed(ntfy_messages(topic, since)):
            got = match(m)
            if got:
                return m, got
        if time.monotonic() >= deadline:
            return None, None
        if time.monotonic() - told >= PROGRESS_SECS:
            told = time.monotonic()
            say(f"still waiting for the message on the ntfy.sh topic, for up to {max(1, round(deadline - told))} "
                "more seconds.")
        time.sleep(POLL_SECS)


# --- the step ---------------------------------------------------------------

def stack_name(server):
    return f"backbar-heartbeat-{server}"


def read_url(root):
    url = sops_dotenv(root, "secrets/recovery.sops").get(URL_KEY, "")
    if url and not URL_RE.match(url):
        raise Refusal(f"{URL_KEY} in secrets/recovery.sops is not an https://ntfy.sh/ topic URL with at least "
                      "24 random characters; a person corrects it with set-app-secret.sh --recovery")
    if url:
        SCRUB.append(url)
        SCRUB.append(URL_RE.match(url).group(1))
    return url


def describe_stack(aws, server):
    got = aws.run("cloudformation", "describe-stacks", "--stack-name", stack_name(server),
                  ok_missing="does not exist")
    if not got:
        return None
    stack = got["Stacks"][0]
    stack["OutputMap"] = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    return stack


def subscription(aws, topic_arn):
    subs = aws.run("sns", "list-subscriptions-by-topic", "--topic-arn", topic_arn).get("Subscriptions", [])
    https = [s for s in subs if s.get("Protocol") == "https"]
    if len(https) > 1:
        raise Refusal("the heartbeat topic has more than one HTTPS subscription; a person removes the extra one "
                      "in the SNS console")
    return https[0] if https else None


def key_state(aws, root, user):
    """('none'|'held'|'foreign', ids)

    'held' needs both halves in secrets/host/vars.env.sops: the key id that
    IAM lists, and a well-formed secret. A key whose secret never reached the
    repo cannot be recovered (IAM shows a secret once), so it counts as
    foreign, and a person deletes it so that a new one is made."""
    keys = aws.run("iam", "list-access-keys", "--user-name", user).get("AccessKeyMetadata", [])
    ids = [k["AccessKeyId"] for k in keys]
    if not ids:
        return "none", ids
    host = sops_dotenv(root, "secrets/host/vars.env.sops")
    held = host.get(HOST_KEY_ID, "") in ids and bool(SECRET_KEY_RE.match(host.get(HOST_SECRET, "")))
    return ("held" if held else "foreign"), ids


def sent_notifications(aws, alarm, topic_arn):
    """The times at which SNS took a message from the alarm, or None when its history cannot be read."""
    try:
        items = aws.run("cloudwatch", "describe-alarm-history", "--alarm-name", alarm,
                        "--history-item-type", "Action", "--max-items", "50").get("AlarmHistoryItems", [])
    except Refusal:
        return None
    return {i.get("Timestamp") for i in items
            if i.get("HistorySummary", "") == f"Successfully executed action {topic_arn}"}


def status(args):
    root = server_root()
    aws = Aws(args.region, args.profile)
    missing, blocked = [], []
    try:
        aws.check_session()
    except Refusal:
        return {"step": "heartbeat", "state": "blocked-on-human", "missing": ["an aws login session"],
                "command": "aws login"}
    if not read_url(root):
        missing.append(f"{URL_KEY} in secrets/recovery.sops")
    stack = describe_stack(aws, args.server)
    if not stack or not stack["StackStatus"].endswith("_COMPLETE") or "ROLLBACK" in stack["StackStatus"]:
        missing.append(f"the stack {stack_name(args.server)}")
    else:
        if "HeartbeatUserName" not in stack["OutputMap"] or "TopicArn" not in stack["OutputMap"]:
            return {"step": "heartbeat", "state": "blocked-on-human",
                    "missing": [f"the stack {stack_name(args.server)} lacks the template's outputs"],
                    "command": None}
        state, _ = key_state(aws, root, stack["OutputMap"]["HeartbeatUserName"])
        if state == "none":
            missing.append("the heartbeat's access key")
        elif state == "foreign":
            blocked.append("the heartbeat user has an access key that secrets/host/vars.env.sops does not hold")
        sub = subscription(aws, stack["OutputMap"]["TopicArn"])
        if not sub or not sub.get("SubscriptionArn", "").startswith("arn:"):
            missing.append("a confirmed ntfy.sh subscription")
    evidence = os.path.join(root, "commissioning", "evidence", "heartbeat.json")
    try:
        with open(evidence, encoding="utf-8") as fh:
            if not json.load(fh).get("holds"):
                missing.append("a test alarm that reached the topic")
    except (OSError, ValueError):
        missing.append("a test alarm that reached the topic")
    state = "blocked-on-human" if blocked else ("todo" if missing else "done")
    return {"step": "heartbeat", "state": state, "missing": blocked + missing,
            "command": f"scripts/heartbeat-setup.py setup --server {args.server}"}


def setup(args):
    root = server_root()
    if not os.path.isfile(TEMPLATE):
        raise Refusal(f"the stack template {TEMPLATE} is missing")
    aws = Aws(args.region, args.profile)
    aws.check_session()
    dry = args.dry_run
    name = stack_name(args.server)
    observations = []

    # 1. The topic URL.
    url = read_url(root)
    if url:
        say(f"{URL_KEY} is in secrets/recovery.sops already.")
    elif dry:
        say(f"would make a new ntfy.sh topic URL and store it as {URL_KEY} in secrets/recovery.sops")
    else:
        url = "https://ntfy.sh/" + secrets.token_urlsafe(24)
        SCRUB.extend([url, url.rsplit("/", 1)[1]])
        set_secret(root, "--recovery", URL_KEY, url)
        if read_url(root) != url:
            raise Refusal(f"{URL_KEY} did not read back from secrets/recovery.sops after it was written")
        say(f"made a new ntfy.sh topic and stored its URL as {URL_KEY} in secrets/recovery.sops.")
    topic = URL_RE.match(url).group(1) if url else ""

    # 2. The stack.
    stack = describe_stack(aws, args.server)
    if dry:
        say(f"would deploy {name} ({stack['StackStatus'] if stack else 'not yet made'})")
        if not stack:
            return {"step": "heartbeat", "dry_run": True}
    else:
        params = json.dumps([{"ParameterKey": "ServerName", "ParameterValue": args.server},
                             {"ParameterKey": "NtfyTopicUrl", "ParameterValue": url},
                             {"ParameterKey": "MissedPeriods", "ParameterValue": str(args.missed_periods)}])
        say(f"deploying the stack {name}; CloudFormation can take a few minutes.")
        aws.run("cloudformation", "deploy", "--template-file", TEMPLATE, "--stack-name", name,
                "--parameter-overrides", "file:///dev/stdin", "--capabilities", "CAPABILITY_NAMED_IAM",
                "--no-fail-on-empty-changeset", stdin=params)
        stack = describe_stack(aws, args.server)
        if not stack:
            raise Refusal(f"the stack {name} was not found after the deploy")
    outputs = stack["OutputMap"]
    for key in ("TopicArn", "AlarmName", "HeartbeatUserName"):
        if key not in outputs:
            raise Refusal(f"the stack {name} has no {key} output; was it made from cloudformation/heartbeat.yaml?")
    observations.append({"check": "stack", "stack": name, "status": stack["StackStatus"]})

    # 3. The access key.
    user = outputs["HeartbeatUserName"]
    state, _ = key_state(aws, root, user)
    if state == "foreign":
        raise Refusal(f"the IAM user {user} has an access key that secrets/host/vars.env.sops does not hold "
                      "in full (its id and secret). "
                      "A person deletes that key in the IAM console, then runs this again, and a new key is made.")
    if state == "held":
        say(f"the IAM user {user} has the key that secrets/host/vars.env.sops holds.")
    elif dry:
        say(f"would make an access key for {user} and write it into secrets/host/vars.env.sops")
    else:
        # The AWS CLI's command history, when it is on, would keep the new
        # secret in a file under ~/.aws, so the key is made only with it off.
        hist = subprocess.run(aws.base() + ["configure", "get", "cli_history"], capture_output=True, text=True)
        if hist.stdout.strip().lower() == "enabled":
            raise Refusal("the AWS CLI's command history (cli_history) is on, and it would keep the new secret "
                          "in a file under ~/.aws. Turn it off with aws configure set cli_history disabled, then "
                          "run this again.")
        made = aws.run("iam", "create-access-key", "--user-name", user).get("AccessKey", {})
        key_id, secret = made.get("AccessKeyId", ""), made.get("SecretAccessKey", "")
        if not KEY_ID_RE.match(key_id) or not SECRET_KEY_RE.match(secret):
            raise Refusal("IAM did not return an access key in the expected form")
        SCRUB.extend([secret, key_id])
        # The secret first and the key id last: the key id is what marks the
        # key as held, so it is written only once the secret is safely stored.
        set_secret(root, "--host", HOST_SECRET, secret)
        set_secret(root, "--host", HOST_KEY_ID, key_id)
        say(f"made an access key for {user} and wrote it into secrets/host/vars.env.sops.")
    observations.append({"check": "access-key", "user": user, "held_in_repo": state == "held" or not dry})

    # 4. The subscription.
    topic_arn = outputs["TopicArn"]
    sub = subscription(aws, topic_arn)
    if not sub:
        raise Refusal("the heartbeat topic has no HTTPS subscription; check the stack in the CloudFormation console")
    sub_arn = sub.get("SubscriptionArn", "")
    if sub_arn.startswith("arn:"):
        say("the ntfy.sh subscription is confirmed already.")
    elif dry:
        say("would read the confirmation token from the ntfy.sh topic and confirm the subscription")
    else:
        say("waiting for SNS's confirmation request on the ntfy.sh topic.")

        def token_of(m):
            text = m.get("message", "")
            t = TOKEN_RE.search(text)
            return t.group(1) if t and ("TopicArn=" + topic_arn) in urllib.parse.unquote(text) else None
        _, token = wait_for(topic, "1h", token_of, args.wait)
        if not token:
            raise Refusal("no confirmation request from SNS reached the ntfy.sh topic in the last hour. SNS "
                          "sends it once, when the subscription is made. A person selects the pending "
                          "subscription in the SNS console and chooses Request confirmation, then runs this "
                          "again within the hour.")
        got = aws.run("sns", "confirm-subscription", "--topic-arn", topic_arn, "--token", token,
                      "--authenticate-on-unsubscribe", "true")
        sub_arn = got.get("SubscriptionArn", "")
        if not sub_arn.startswith("arn:"):
            raise Refusal("SNS did not confirm the subscription")
        say("confirmed the ntfy.sh subscription.")
    if dry:
        return {"step": "heartbeat", "dry_run": True}
    attrs = aws.run("sns", "get-subscription-attributes", "--subscription-arn", sub_arn).get("Attributes", {})
    authenticated = attrs.get("ConfirmationWasAuthenticated") == "true"
    raw = attrs.get("RawMessageDelivery") == "true"
    if not authenticated:
        say("warning: the subscription was confirmed without authentication (its link was opened), so a "
            "reader of the topic could unsubscribe it.")
    observations.append({"check": "subscription", "confirmed": True, "authenticated": authenticated,
                         "raw_message_delivery": raw})

    # 5. The proof: a message of this alarm that reaches the topic. The messages
    # that are there already are left out by their IDs, whatever this computer's
    # clock says.
    alarm = outputs["AlarmName"]
    earlier_sent = sent_notifications(aws, alarm, topic_arn)
    earlier_ids = {m.get("id") for m in ntfy_messages(topic, "1h")}
    current = aws.run("cloudwatch", "describe-alarms", "--alarm-names", alarm).get("MetricAlarms", [])
    if not current:
        raise Refusal(f"the alarm {alarm} was not found")
    # A run after the path is proven and the server is sending (the alarm is
    # OK) does not page the volunteer again, unless --retest asks for it.
    previous = os.path.join(root, "commissioning", "evidence", "heartbeat.json")
    try:
        with open(previous, encoding="utf-8") as fh:
            earlier = json.load(fh)
    except (OSError, ValueError):
        earlier = {}
    # enable also stops here while the alarm still waits for the first heartbeat,
    # so running it twice before the push does not page anyone twice.
    waiting = getattr(args, "proven_is_enough", False) and current[0].get("StateValue") in ("OK", "ALARM")
    # The proof is of one alarm: a server with another alias has another.
    proven = earlier.get("holds") is True and any(
        o.get("check") == "test-alarm" and o.get("alarm") == alarm for o in earlier.get("observations") or [])
    if proven and (current[0].get("StateValue") == "OK" or waiting) and not args.retest:
        say("the heartbeat path was proven before and the alarm is OK, so no test alarm was sent "
            "(use --retest to send one).")
        return earlier
    run_id = secrets.token_hex(4)
    reason = f"{TEST_REASON} {run_id}"
    if current[0].get("StateValue") == "ALARM":
        # An alarm already in ALARM sends nothing when set to ALARM again, and
        # INSUFFICIENT_DATA has no action, so the reset is silent.
        aws.run("cloudwatch", "set-alarm-state", "--alarm-name", alarm, "--state-value", "INSUFFICIENT_DATA",
                "--state-reason", f"{TEST_REASON} {run_id}: reset before the test")
    sent_at = now_iso()
    aws.run("cloudwatch", "set-alarm-state", "--alarm-name", alarm, "--state-value", "ALARM",
            "--state-reason", reason)
    say("set the alarm to ALARM as a test; waiting for its message on the ntfy.sh topic.")

    # CloudWatch also evaluates the new alarm by itself. When it raises the alarm
    # just before the test does, the state does not change again, and only
    # CloudWatch's own message is sent. It takes the same way to the topic. Anyone
    # who knows the topic can write there, so a message without this run's code
    # counts only when the alarm's history has a notification from after the
    # start. That entry shows that SNS took the message, not that it reached the
    # ntfy.sh topic, so a message forged in the same minutes could still pass.
    # Where the history cannot be read, only the code counts.
    def from_alarm(m):
        if m.get("id") in earlier_ids:
            return False
        if reason in m.get("message", ""):
            return True
        return (earlier_sent is not None and m.get("title") == f"{args.server} has stopped sending its heartbeat"
                and bool((sent_notifications(aws, alarm, topic_arn) or set()) - earlier_sent))
    msg, _ = wait_for(topic, "1h", from_alarm, args.wait)
    holds = bool(msg)
    observations.append({"check": "test-alarm", "alarm": alarm, "sent_at": sent_at,
                         "received_at": (datetime.datetime.fromtimestamp(msg["time"], datetime.timezone.utc)
                                         .strftime("%Y-%m-%dT%H:%M:%SZ") if msg and msg.get("time") else None),
                         "arrived": holds, "raised_by_test": bool(msg) and reason in msg.get("message", ""),
                         "title_names_server": bool(msg) and args.server in msg.get("title", "")})
    evidence = {"schema": 1, "step": "heartbeat", "checked_at": now_iso(), "holds": holds,
                "method": "deployed the heartbeat stack, confirmed the ntfy.sh subscription with "
                          "--authenticate-on-unsubscribe, set the alarm to ALARM and read the alarm's message "
                          "back from the topic",
                "observations": observations}
    out_dir = os.path.join(root, "commissioning", "evidence")
    os.makedirs(out_dir, exist_ok=True)
    text = json.dumps(evidence, indent=2) + "\n"
    for value in SCRUB:
        if value and value in text:
            raise Refusal("the evidence would have held a secret; nothing was written")
    with open(os.path.join(out_dir, "heartbeat.json"), "w", encoding="utf-8") as fh:
        fh.write(text)
    if holds:
        say("the test alarm reached the ntfy.sh topic. The evidence is in commissioning/evidence/heartbeat.json.")
        say("The alarm stays in ALARM until the server sends heartbeats: set notify_heartbeat_cloudwatch: true "
            "in the inventory, commit the secrets and push.")
    else:
        say("the test alarm did not reach the ntfy.sh topic in time. The evidence records that the path does "
            "not hold yet; run this again in a few minutes.")
    return evidence


def show_qr(args):
    root = server_root()
    url = read_url(root)
    if not url:
        raise Refusal(f"there is no {URL_KEY} in secrets/recovery.sops yet; run setup first")
    code = shutil.which("qrencode")
    if not args.address_only:  # new-server has said it in its own words
        print("In the ntfy app, choose the plus sign and " + ("scan the QR code below, or type the topic URL under the code."
                                                              if code else "type this topic URL:"))
    if code:
        subprocess.run(["qrencode", "-t", "ansiutf8"], input=url, text=True, check=False)
    print(url)
    print("Anyone with this URL can read the topic, so keep it private.")
    return None


def main(argv=None):
    global JSON_OUT
    ap = argparse.ArgumentParser(description="The dead-man heartbeat through CloudWatch and ntfy.sh.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("enable", "setup", "status"):
        p = sub.add_parser(name)
        p.add_argument("--server", default="", help="the inventory's host name; default: read from the inventory")
        p.add_argument("--region", default="ap-southeast-2")
        p.add_argument("--profile", default="")
        p.add_argument("--json", action="store_true")
        if name == "enable":
            p.add_argument("--no-commit", action="store_true", help="leave the changed files uncommitted")
        if name in ("enable", "setup"):
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--missed-periods", type=int, default=3)
            p.add_argument("--retest", action="store_true",
                           help="send a test alarm even though the path was proven before and the alarm is OK")
            p.add_argument("--wait", type=float, default=float(os.environ.get("HEARTBEAT_WAIT_SECS", "300")))
    sub.add_parser("qr").add_argument("--address-only", action="store_true", help="the QR code and the URL, without the instruction")
    args = ap.parse_args(argv)
    JSON_OUT = bool(getattr(args, "json", False))
    try:
        if args.cmd in ("enable", "setup", "status"):
            if not args.server:
                args.server = inventory_server(server_root())
            if args.cmd == "enable" and args.dry_run:
                args.cmd = "setup"
            if not SERVER_RE.match(args.server):
                raise Refusal("--server must be lower case letters, digits and hyphens, as the inventory names the host")
            if not REGION_RE.match(args.region):
                raise Refusal("--region must be an AWS region name, such as ap-southeast-2")
            if args.profile and not PROFILE_RE.match(args.profile):
                raise Refusal("--profile is not a profile name")
            if args.cmd in ("enable", "setup") and not 2 <= args.missed_periods <= 12:
                raise Refusal("--missed-periods must be between 2 and 12")
        result = {"enable": enable, "setup": setup, "status": status, "qr": show_qr}[args.cmd](args)
    except (Refusal, NotReceived) as exc:
        if JSON_OUT:
            print(json.dumps({"step": "heartbeat", "error": scrub(str(exc))}))
        print(scrub(f"heartbeat-setup: {exc}"), file=sys.stderr)
        return EXIT_NOT_RECEIVED if isinstance(exc, NotReceived) else 1
    if args.cmd == "status" and not JSON_OUT:
        say(f"the heartbeat step is {result['state']}.")
        for m in result["missing"]:
            say(f"  missing: {m}")
    elif JSON_OUT and result is not None:
        print(json.dumps(result, indent=2))
    if args.cmd in ("enable", "setup") and isinstance(result, dict) and result.get("holds") is False:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
