#!/usr/bin/env python3
"""Every command that a build or a rebuild prints for a person can be pasted.

Each statement that prints a command is taken from the source and run with
sample values, and the command in it is parsed by bash. A placeholder, a
remark inside the command or an option with nothing after it fails. The
gateway checkpoint runs with real inventories, because its values come from
there."""
import ast
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
SHELL = [SERVER / "restore.sh", SERVER / "provision.sh", *sorted((SERVER / "lib").glob("*.sh"))]
PROGRAMS = (r"(?:sudo|git|gh|ssh|sshd|ssh-add|ssh-keygen|curl|python3|bash|aws|rm|systemctl|ANSIBLE_CONFIG=\S+"
            r"|(?:scaffold/)?scripts/[\w.-]+)")
LINE = re.compile(r"^\s{4,}(" + PROGRAMS + r"(?: .*)?)$")  # a line of its own: info indents by two more
INLINE = re.compile(r"(?:\b[Rr]un|\bwith|\bOr|\bfirst|\bconsole|\bkey|\bonce): (" + PROGRAMS + r" .*)$")
BRACKETS = re.compile(r"\((" + PROGRAMS + r" [^()]*)\)")
PRINTS = re.compile(r"^\s*(?:.*(?:\|\||&&|then|\{|;)\s*)?((?:info|warn|die|gate_fail|_rekey_checkpoint|echo|printf|print_command) .*)$")
SAMPLE = """
NEW_IP=192.0.2.20 BOX_IP=192.0.2.20 DRILL_BRANCH=drill/2026-01-01 MARKER=.restore-decrypted HOST_ALIAS=web1
SSH_TARGET=admin@192.0.2.20 SSH_IDENTITY=/keys/id repo=owner/server title='web1 read-only' pub='ssh-ed25519 AAAA'
pubkey='ssh-ed25519 AAAA' key=/keys/id sha=0123abc url=https://github.com/owner/server/pull/1 name=ubuntu br=provision/rekey
target=main slug=owner/server play=scaffold/ansible/preflight-local.yml out=/keys/id scopes=gist site=www.example.org
ledger_file=ledger.tar.zst _C_YELLOW= _C_RESET= v=deploy_auth_guard sign=false fmt=openpgp
ORIG_ARGS=(--real 192.0.2.20) cmd=(python3 scaffold/scripts/server/fetch-gateway-ledger.py)
connect_user() { printf admin; }; _bootstrap_file() { printf .git/bootstrapped; }
warn() { info "$@"; }; die() { info "$@"; }; gate_fail() { info "$@"; }; _rekey_checkpoint() { info "$@"; }
"""


def problem(command):
    """Why a person could not paste this command, or None."""
    p = subprocess.run(["bash", "-n"], input=command, capture_output=True, text=True)
    if p.returncode:
        return p.stderr.strip()
    if re.search(r"<[A-Za-z][^<>]*>|\.\.\.|…|\bNAME\b|\bYOUR|\bOWNER\b|\bREPOSITORY\b|\{\{", command):
        return "a placeholder"
    if re.search(r"\S  +\S", command):
        return "an empty value, or a remark after the command"
    words = shlex.split(command)
    if "" in words:
        return "an empty value"
    for option in ("--host", "--s3-uri", "--out", "--repo", "--title", "--resolve", "--identity", "--unpack-on", "-i", "-l", "-f"):
        for n, word in enumerate(words):
            if word == option and (n + 1 == len(words) or words[n + 1].startswith("-")):
                return f"{option} has no value"
    return None


def commands(text):
    """The commands in what a statement printed."""
    out = []
    for line in text.splitlines():
        own = LINE.match(line)
        if own:
            out.append(own.group(1))
            continue
        line = line.strip()
        out += [m.group(1) for m in BRACKETS.finditer(line)]
        for at in (m.start() for m in re.finditer(r"\w+: ", line)):
            m = INLINE.search(line[at:]) if INLINE.match(line[at:]) else None
            if m:
                # The command ends with its sentence, a remark or the next step.
                out.append(re.split(r"\.(?:\s|$)|\s\(|, then |; (?=re-run)", m.group(1))[0].rstrip())
    return out


def library():
    text = (SERVER / "lib/orchestrate.sh").read_text()
    return "".join(re.search(rf"^{name}\(\) *\{{.*?^\}}$|^{name}\(\) *\{{[^\n]*\}}$", text, re.M | re.S).group(0) + "\n"
                   for name in ("info", "print_command", "inv_get", "inv_value"))


def printed(statement):
    p = subprocess.run(["bash", "-uc", library() + re.search(r'^FAIL2BAN_NOTE=.*$', (SERVER / "lib/orchestrate.sh").read_text(), re.M)[0]
                        + SAMPLE + "inv_value() { :; }\n" + statement], capture_output=True, text=True)
    return p.stdout, p.stderr


class ThePrintedCommands(unittest.TestCase):
    def test_the_checks_see_what_cannot_be_pasted(self):
        for bad in ("x --host  (or web1) --out f", "x --host  --out f", "x --host --out f", "git push origin HEAD:main        (or a pull request)",
                    "curl --resolve <site host>:443:192.0.2.1 https://x/", "x ''", "x --profile NAME", "x 'open"):
            self.assertIsNotNone(problem(bad), bad)
        for good in ("git switch main && git branch -D drill/x", "gh repo deploy-key add - --repo a/b --title 'x y' <<< 'ssh-ed25519 AAAA'"):
            self.assertIsNone(problem(good), good)

    def test_the_shell_scripts(self):
        seen = []
        for path in SHELL:
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if line.lstrip().startswith("#") or not re.search(PROGRAMS + r"[ '\"]", line):
                    continue
                statement = PRINTS.match(line)
                if not statement:
                    continue
                statement = re.sub(r"\"?; *(exit|return|fi|\}).*$", lambda m: '"' if m.group(0).startswith('"') else "", statement.group(1))
                statement = re.sub(r"\s*\\$", "", statement)
                out, err = printed(statement)
                found = commands(out)
                if not found and not re.search(r': (?:run: )?' + PROGRAMS + r' |"  ' + PROGRAMS + r' |print_command', statement):
                    continue
                with self.subTest(at=f"{path.name}:{number}"):
                    self.assertEqual(err, "", f"{statement}\nAdd a sample value for a variable that this line uses.")
                    self.assertTrue(found, f"no command recognised in: {out}")
                    for command in found:
                        self.assertIsNone(problem(command), command)
                        seen.append(command)
        joined = "\n".join(seen)
        # The search still reaches each kind of statement.
        for part in ("git push origin HEAD:main", "gh repo deploy-key add", "curl -sk --resolve", "fail2ban-client unban --all",
                     "git push origin --delete", "sshd -t", "ssh-keygen -p", "ansible-playbook -i", "aws login"):
            self.assertIn(part, joined)

    def test_new_server(self):
        tree = ast.parse((SERVER / "new-server").read_text())

        def value(node):
            if isinstance(node, ast.Constant):
                return str(node.value)
            if isinstance(node, ast.JoinedStr):
                return "".join(value(v) for v in node.values)
            if isinstance(node, ast.BinOp):
                return value(node.left) + value(node.right)
            if isinstance(node, ast.BoolOp):
                return value(node.values[-1])
            return "sample"
        found = [(k.value.lineno, value(k.value)) for n in ast.walk(tree) if isinstance(n, ast.Call) for k in n.keywords
                 if k.arg == "command" and not isinstance(k.value, ast.Name)]
        found += [(n.lineno, value(n.value)) for n in ast.walk(tree) if isinstance(n, ast.Assign)
                  and getattr(n.targets[0], "id", "") in ("SETUP_CODE_COMMAND", "HOMEBREW_INSTALL")]
        self.assertGreater(len(found), 5)
        for line, command in found:
            with self.subTest(line=line):
                if command.endswith(" --aws-profile NAME"):  # the text beside it says to replace NAME
                    command = command.replace("NAME", "sample")
                self.assertIsNone(problem(command), command)


class TheGatewayCheckpoint(unittest.TestCase):
    def run_check(self, variables="log_export_s3_uri=s3://logs/web1\n", where="start", settings="", answer=0, tools="zstd boto3"):
        """Run one of the three checks: at the start, once the server can be
        asked (resumed), or before the data restore."""
        source = (SERVER / "restore.sh").read_text()
        start = source[source.index("gateway_record_missing() {"):source.index("# --- 3/11 bootstrap")]
        resumed = source[source.index("  if ((STOP_BEFORE_DEPLOY == 0)) && [[ \"$data\" == pending"):]
        resumed = resumed[:resumed.index("\nfi\n")]
        last = source[source.index("elif gateway_record_missing; then"):source.index('elif [[ "$DRY_RUN" == "1" ]]; then\n  if [[ -n "$GATEWAY_LEDGER" ]]')]
        with tempfile.TemporaryDirectory() as box:
            hosts, marker = Path(box, "hosts"), Path(box, "marker")
            hosts.write_text("[servers]\nWeb1 ansible_host=192.0.2.20\n\n[servers:vars]\n" + variables)
            if where != "start":
                marker.write_text("mode=real\nbootstrapped=192.0.2.20\n")
            script = library() + """
                die() { echo "$*" >&2; exit 1; }
                python3() { [[ " $TOOLS " == *" boto3 "* ]]; }
                command() { [[ "$2" != zstd || " $TOOLS " == *" zstd "* ]]; }
                remote_test() { return "$ANSWER"; }
                data=pending FORCE_DATA=0 STOP_BEFORE_DEPLOY=0 MODE=real GATEWAY_GUARDED=1 GATEWAY_LEDGER="" NO_GATEWAY_LEDGER=0 DRY_RUN=0
                _C_YELLOW="" _C_RESET="" HOST_ALIAS=Web1 SSH_TARGET=admin@192.0.2.20 NEW_IP=192.0.2.20 SSH_IDENTITY="/keys/my key"
                INVENTORY_FILE=$1 MARKER=$2 ANSWER=$3 TOOLS=$4 GUARD_VOLS=(deploy_auth_guard)
                ORIG_ARGS=(--real --root-key "/keys/root key" 192.0.2.20)
            """ + settings + "\n" + start + {"start": "", "resumed": resumed, "last": "if false; then :\n" + last + "fi"}[where] + "\necho WENT ON\n"
            p = subprocess.run(["bash", "-euc", script, "x", str(hosts), str(marker), str(answer), tools], capture_output=True, text=True)
        self.assertEqual(p.stderr, "")
        self.assertEqual(p.returncode, 0 if "WENT ON" in p.stdout else 2)
        found = commands(p.stdout)
        for command in found:
            self.assertIsNone(problem(command), command)
        return p.stdout, [shlex.split(c) for c in found]

    AGAIN = ["scripts/restore.sh", "--real", "--root-key", "/keys/root key", "192.0.2.20"]
    FETCH = ["python3", "scaffold/scripts/server/fetch-gateway-ledger.py", "--s3-uri", "s3://logs/web1", "--host", "web1",
             "--volume", "deploy_auth_guard"]
    ON_SERVER = ["--unpack-on", "admin@192.0.2.20", "--identity", "/keys/my key"]
    ENDS = [[*AGAIN, "--gateway-ledger", "ledger.tar"], [*AGAIN, "--no-gateway-ledger"]]

    def test_the_start_asks_before_the_server_is_bootstrapped(self):
        source = (SERVER / "restore.sh").read_text()
        self.assertLess(source.index("  ask_for_gateway_record\nfi"), source.index('stage "3/11'))
        self.assertLess(source.index("then ask_for_gateway_record server; else"), source.index('stage "6/11'))
        out, found = self.run_check()
        self.assertEqual(found, [[*self.FETCH, "--out", "ledger.tar"], *self.ENDS])
        self.assertNotIn("needs the", out)

    def test_the_start_names_what_is_missing_here(self):
        out, _ = self.run_check(tools="")
        self.assertIn("Install the package zstd first", out)
        self.assertIn("python3 -m pip install boto3", out)

    def test_it_asks_only_when_the_record_is_needed(self):
        for settings in ("GATEWAY_LEDGER=ledger.tar", "NO_GATEWAY_LEDGER=1", "GATEWAY_GUARDED=0", "MODE=drill", "DRY_RUN=1", "STOP_BEFORE_DEPLOY=1"):
            for where in ("start", "resumed"):
                self.assertEqual(self.run_check(where=where, settings=settings)[0], "WENT ON\n", settings)
        for phase in ("loaded", "restored", "live"):
            self.assertEqual(self.run_check(where="resumed", settings=f"data={phase}")[0], "WENT ON\n", phase)
        self.assertNotIn("WENT ON", self.run_check(where="resumed", settings="data=restored FORCE_DATA=1")[0])

    def test_a_resumed_run_has_the_server_unpack_when_it_can(self):
        _, found = self.run_check(where="resumed", tools="boto3")
        self.assertEqual(found[0], [*self.FETCH, *self.ON_SERVER, "--out", "ledger.tar"])
        out, found = self.run_check(where="resumed", answer=1, tools="boto3")
        self.assertEqual(found[0], [*self.FETCH, "--out", "ledger.tar"])
        self.assertIn("Install the package zstd first", out)

    def test_the_check_before_the_data_restore_stays(self):
        _, found = self.run_check(where="last", tools="boto3")
        self.assertEqual(found, [[*self.FETCH, *self.ON_SERVER, "--out", "ledger.tar"], *self.ENDS])

    def test_vps_hostname_and_every_guard(self):
        _, found = self.run_check('log_export_s3_uri="s3://logs/x"\nvps_hostname=Prod-A\n', "last",
                                  'GUARD_VOLS=(deploy_auth_guard deploy_auth_two_guard) SSH_IDENTITY=""')
        fetch = found[0]
        self.assertEqual(fetch[fetch.index("--host") + 1], "prod-a")
        self.assertEqual([fetch[n + 1] for n, w in enumerate(fetch) if w == "--volume"], ["deploy_auth_guard", "deploy_auth_two_guard"])
        self.assertNotIn("--identity", fetch)

    def test_no_log_bucket(self):
        for variables in ("", "log_export_s3_uri=\n"):
            out, found = self.run_check(variables)
            self.assertIn("names no log bucket", out)
            self.assertEqual(found, self.ENDS[1:])


if __name__ == "__main__":
    unittest.main()
