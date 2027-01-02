#!/usr/bin/env python3
"""replace-recovery-key.py — give this server's repository a new recovery key.

setup.sh replace-recovery-key runs it from the root of the server repository
(docs/13-secrets.md, "Replacing the recovery key"):

  replace-recovery-key.py [--recovery-key-stored ENDING]

The first run makes the key in the repository's git folder and stops, so that
a person can save it. The person confirms that with the last eight characters
of its public key, at the terminal or as ENDING, so that no other key than the
saved one is ever used or deleted. Then the script puts the new public key in place of the old
one in .sops.yaml, re-encrypts every file that the old key could open, checks
the result, commits it and deletes the key file.

The new versions are made and checked in the git folder, and only a complete
set is moved into the checkout. A run that was interrupted is repeated with
the same command. No private key and no value is ever printed.

Exit status: 0 done, 3 the key waits to be saved, 1 refused.
"""
import fcntl
import hashlib
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

# The same expressions as in sops-server-key.py.
KEY = re.compile(r"age1pq1[02-9ac-hj-np-z]{1000,}|age1[02-9ac-hj-np-z]{58}(?![0-9a-z])")
RULE = re.compile(r"(?m)^\s*-\s+path_regex:")
RERUN = "bash scripts/setup.sh replace-recovery-key"
CONF = ".sops.yaml"
ARMOUR = "BEGIN AGE ENCRYPTED FILE"
PART = ".new-recovery-key"


def die(msg):
    sys.exit(f"replace-recovery-key: {msg}")


def say(msg):
    print(msg, flush=True)


# A person's own settings for colours, submodules and patterns in file names
# must not change what git prints or reads here.
GIT = ["git", "-c", "color.ui=false", "-c", "color.grep=false", "-c", "submodule.recurse=false"]


def git(*args, ok=False):
    r = subprocess.run([*GIT, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode and not ok:
        die(f"git {args[0]} failed: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout if r.returncode == 0 else None


def public_keys(path):
    r = subprocess.run(["age-keygen", "-y", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return KEY.findall(r.stdout) if r.returncode == 0 else []


def rules(text):
    """[(path expression, [keys])] in the order of .sops.yaml."""
    starts = [m.start() for m in RULE.finditer(text)] + [len(text)]
    out = []
    for a, b in zip(starts, starts[1:]):
        lines = [l for l in text[a:b].splitlines() if not l.lstrip().startswith("#")]
        expr = lines[0].split("path_regex:", 1)[1].strip()
        if expr[:1] in "\"'":
            quote, expr = expr[0], expr[1:expr.index(expr[0], 1)]
            if quote == '"':
                expr = expr.replace("\\\\", "\\")
        else:
            expr = expr.split(" #", 1)[0].strip()
        out.append((expr, KEY.findall("\n".join(lines))))
    return out


def rule_keys(text, path):
    for expr, keys in rules(text):
        if re.search(expr, path):
            return keys
    return []


# The one form of .sops.yaml that rules() reads completely: path_regex first,
# then the keys, and no expression that Go and Python read differently.
FORM = re.compile(r"\s*(---|creation_rules:|- path_regex: *\S.*|(age: *)?([>|]-?)?[\s,\"']*)")
OTHER_REGEX = re.compile(r"\\[^\WdwsbDWSB]|\[\[:|\(\?")


def comparable(text, path):
    """Whether the rule for this file can be read here."""
    lines = [re.sub(r"(^|\s)#.*", "", line) for line in text.splitlines()]
    if not all(FORM.fullmatch(KEY.sub("", line)) for line in lines):
        return False
    try:
        return not any(OTHER_REGEX.search(expr) for expr, _ in rules(text)) and bool(rule_keys(text, path))
    except (ValueError, re.error):
        return False


def recipients(data):
    return sorted(KEY.findall(data.decode(errors="replace")))


def wrong_recipients(conf, files):
    """The files that are not encrypted to exactly the keys of their rule.
    docker/check-secrets-encrypted.sh uses this as well."""
    return [path for path, data in files if recipients(data) != sorted(set(rule_keys(conf, path)))]


def update_command(path):
    return shlex.join(["sops", "updatekeys", *file_type(path), path])


def refuse_wrong_recipients(conf):
    wrong = wrong_recipients(conf, encrypted())
    if wrong:
        die(f"these files of the last commit are not encrypted to exactly the keys of their rule in {CONF}: " + ", ".join(wrong)
            + ". If part of an unfinished run was committed, undo that commit with git revert. Otherwise correct the rule, or run this, and commit: " + "; ".join(map(update_command, wrong)) + ". Then push, and run the command again.")


def file_type(path):
    """As sops_file_type in lib/orchestrate.sh for a .sops file. sops knows
    the type of any other file from its name."""
    if not path.endswith(".sops"):
        return []
    return ["--input-type", "dotenv" if path.endswith((".env.sops", "recovery.sops")) else "binary"]


def sops_env(key_file, home=None):
    """sops reads only key_file. sops also looks for keys in the home folder
    and in other variables, so the check of the new key hides those."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("SOPS_")}
    env["SOPS_AGE_KEY_FILE"] = os.path.abspath(key_file)
    if home:
        env["HOME"] = home
        env.pop("XDG_CONFIG_HOME", None)
    return env


def opened(path, folder, env):
    """A digest of the decrypted file, or None when it does not open."""
    kind = file_type(path)
    out = ["--output-type", kind[1]] if kind else []
    r = subprocess.run(["sops", "--decrypt", *kind, *out, path], cwd=folder, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return hashlib.sha256(r.stdout).hexdigest() if r.returncode == 0 else None


def write(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    tmp = path + PART
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def naming(text, *where):
    """The files that hold the text."""
    r = subprocess.run([*GIT, "grep", "--no-recurse-submodules", "-l", "-z", "-F", "-e", text, *where], stdout=subprocess.PIPE)
    if r.returncode > 1:
        die("git grep could not search the repository.")
    return sorted(os.fsdecode(n) for n in r.stdout.split(b"\0") if n)


def encrypted():
    """(path, content) of every encrypted file of the last commit."""
    for name in naming(ARMOUR, "HEAD"):
        data = git("cat-file", "blob", name)
        if b"sops" in data:
            yield name.split(":", 1)[1], data


def refuse_changes(*paths):
    found = git("status", "--porcelain", "--untracked-files=all", "--", *paths).decode().rstrip()
    if found:
        die(f"these files have changes that are not committed. Commit them or undo them, and then run the command again. No file has been changed.\n{found}")


def undo_unfinished(ready):
    """Put back each file that an earlier run changed before it was stopped."""
    for path in files_in(ready):
        if os.path.exists(path + PART):
            os.remove(path + PART)
        if os.path.isfile(path) and read(path) == read(os.path.join(ready, path)):
            git("restore", "--staged", "--worktree", "--", path)
    shutil.rmtree(ready, ignore_errors=True)


def files_in(folder):
    return sorted(os.path.relpath(os.path.join(d, f), folder) for d, _, fs in os.walk(folder) for f in fs)


def old_recovery_key(text, owner):
    """The recovery rule names the owner's key and the recovery key only."""
    if "public key>" in text:
        die(f"{CONF} still has a placeholder, so this server's keys are not set up yet. Finish the setup first (scaffold/docs/13-secrets.md, \"A new server\").")
    found = [keys for expr, keys in rules(text) if "recovery" in expr]
    if len(found) != 1:
        die(f"{CONF} needs exactly one rule for secrets/recovery.sops, which names the owner's key and the recovery key, and it has {len(found)}. Nothing has been changed.")
    if not set(found[0]) & set(owner):
        die("the rule for secrets/recovery.sops does not name the owner's key on this computer. Set SOPS_AGE_KEY_FILE to the owner's key file. Nothing has been changed.")
    old = set(found[0]) - set(owner)
    if len(old) != 1:
        die(f"the rule for secrets/recovery.sops names {len(old)} keys besides the owner's, so the old recovery key cannot be told apart. Nothing has been changed.")
    return old.pop()


def expected_config(text, old, new):
    # The comment at the top may name a key by its first ten characters.
    return text.replace(old, new).replace(old[:10] + "…", new[:10] + "…")


def prepare(work, text, old, new, owner_file, new_file):
    """The new version of every file, in work/ready, checked."""
    make = os.path.join(work, "making")
    shutil.rmtree(make, ignore_errors=True)
    os.makedirs(make, 0o700)
    conf = expected_config(text, old, new)
    write(os.path.join(make, CONF), conf.encode())
    owner_env, count = sops_env(owner_file), 0
    with tempfile.TemporaryDirectory() as empty:
        new_env = sops_env(new_file, home=empty)
        for path, data in encrypted():
            if old not in recipients(data):
                continue
            target = os.path.join(make, path)
            write(target, data)
            before = opened(path, make, owner_env)
            if before is None:
                die(f"the owner's key cannot open {path}, so nothing has been changed.")
            # updatekeys changes who can open the file. rotate gives the file
            # a new data key, which nobody can take from an earlier version.
            for step in (["updatekeys", "-y", *file_type(path)],
                         ["rotate", "-i", *file_type(path), *(["--output-type", file_type(path)[1]] if file_type(path) else [])]):
                r = subprocess.run(["sops", "--config", CONF, *step, path], cwd=make, env=owner_env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                if r.returncode:
                    die(f"sops {step[0]} failed for {path}, so nothing has been changed: {r.stderr.strip()[-300:]}")
            if recipients(read(target)) != sorted(set(rule_keys(conf, path))):
                die(f"{path} is not encrypted to exactly the keys of its rule in {CONF}, so nothing has been changed.")
            if opened(path, make, owner_env) != before:
                die(f"the owner's key does not open {path} with the same content, so nothing has been changed.")
            if opened(path, make, new_env) != before:
                die(f"the new recovery key does not open {path} with the same content, so nothing has been changed.")
            count += 1
    ready = os.path.join(work, "ready")
    shutil.rmtree(ready, ignore_errors=True)
    os.rename(make, ready)
    return count


def make_key(key_file):
    """Only a whole key gets the final name, and never in place of another."""
    part = key_file + ".part"
    if os.path.exists(part):
        os.remove(part)
    r = subprocess.run(["age-keygen", "-pq", "-o", part], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       preexec_fn=lambda: os.umask(0o077))
    if r.returncode or len(public_keys(part)) != 1:
        die("age-keygen could not write the new recovery key.")
    os.link(part, key_file)
    os.remove(part)


def confirmed(key_file, new, ending, made_now):
    """Whether a person has saved this very key."""
    if ending is None:
        show = f"pbcopy < {shlex.quote(key_file)}" if platform.system() == "Darwin" else f"cat {shlex.quote(key_file)}"
        say(f"The new recovery key is in {key_file}.")
        say(f"Copy the key with this command, and save the whole of it as a secure note in your password manager straight away: {show}")
        if made_now:
            say(f"The note must hold the private key, and this public key: {new}")
        if sys.stdin.isatty() and sys.stdout.isatty():
            try:
                ending = input("Once the note is saved, type the last 8 characters of the public key in the note, or press Enter to stop here: ").strip()
            except EOFError:
                pass
        if not ending:
            say(f"No file of the repository has changed. Once the note is saved, run this command, which finishes the replacement and deletes the key file: {RERUN} --recovery-key-stored '<the last 8 characters of the public key in the note>'")
            return False
    if ending != new[-8:]:
        die(f"the public key of the key that waits in {key_file} does not end in {ending}, so nothing has been changed. If the note holds another key, save the waiting one. To see it, run: {RERUN}")
    return True


def at_newest_main():
    if not git("remote", "get-url", "origin", ok=True):
        return
    if git("fetch", "-q", "--no-recurse-submodules", "origin", "main", ok=True) is None:
        die("GitHub could not be asked for the newest commit. Check the connection and run the command again. Nothing has been changed.")
    if git("rev-parse", "FETCH_HEAD") != git("rev-parse", "HEAD"):
        die("this checkout is not at the newest commit of main. Push your own commits or leave them on their branch, run git switch main and git pull, and then run the command again. Nothing has been changed.")


def replace(work, text, new, owner, owner_file, key_file):
    old, ready = old_recovery_key(text, owner), os.path.join(work, "ready")
    count = prepare(work, text, old, new, owner_file, key_file)
    say(f"The owner's key and the new recovery key open every one of the {count} encrypted files that the old key could open.")
    paths = files_in(ready)
    refuse_changes(*paths)
    for path in paths:
        write(path, read(os.path.join(ready, path)))
    if subprocess.run([*GIT, "commit", "-q", "-m", "secrets: replace the recovery key", "--", *paths]).returncode:
        die(f"git commit failed, so the new recovery key is kept in {key_file}. Correct the cause that git shows above, and then run the command again.")
    left = naming(old, "--untracked", "--no-exclude-standard")
    if left:
        say("The command changes only .sops.yaml and the encrypted files of the last commit. These files still name the old recovery key, so correct or delete each of them: " + ", ".join(left))


def main(argv):
    os.environ["GIT_LITERAL_PATHSPECS"] = "1"  # not at import: new-server loads this file
    if argv and (len(argv) != 2 or argv[0] != "--recovery-key-stored"):
        die("usage: bash scripts/setup.sh replace-recovery-key [--recovery-key-stored <last 8 characters of the new public key>]")
    ending = argv[1] if argv else None
    owner_file = os.environ.get("SOPS_AGE_KEY_FILE") or os.path.expanduser("~/.config/sops/age/keys.txt")
    owner = public_keys(owner_file) if os.path.isfile(owner_file) else []
    if not owner:
        die("the owner's key was not found. Only that key can open the secrets once the recovery key is lost. Set SOPS_AGE_KEY_FILE to the owner's key file.")
    if git("rev-parse", "--show-prefix", ok=True) != b"\n" or not os.path.isfile(CONF):
        die(f"run this command in the server's repository, which has {CONF} at its root.")
    if (git("config", "--type=bool", "commit.gpgsign", ok=True) or b"").strip() != b"true":
        die("commits in this repository are not signed yet. Run bash scripts/setup.sh signing first.")
    work = os.path.join(os.fsdecode(git("rev-parse", "--absolute-git-dir")).strip(), "replace-recovery-key")
    lock = open(work + ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        die("another run of this command is still going in this repository. Finish or stop that one first.")

    key_file = os.path.join(work, "recovery-key.txt")
    text = git("cat-file", "blob", f"HEAD:{CONF}").decode()
    if os.path.lexists(key_file):
        found = public_keys(key_file)
        if len(found) != 1:
            die(f"the waiting key file {key_file} cannot be read or is damaged, so nothing has been changed. If the whole key is in your password manager, put it back into the file. Otherwise delete the file, and run: {RERUN}")
        new = found[0]
    elif ending is not None:
        die(f"no new recovery key is waiting in this repository, so nothing has been changed. To make one, run: {RERUN}")
    else:
        new = None
    done = bool(new) and any(new in keys for _, keys in rules(text))
    if not done:
        undo_unfinished(os.path.join(work, "ready"))
        old_recovery_key(text, owner)
        # updatekeys would otherwise give a key access that it lacks now.
        refuse_wrong_recipients(text)
        at_newest_main()
        refuse_changes(CONF, "secrets")
    made_now = not new
    if made_now:
        os.makedirs(work, 0o700, exist_ok=True)
        make_key(key_file)
        new = public_keys(key_file)[0]
    if not confirmed(key_file, new, ending, made_now):
        return 3
    if not done:
        replace(work, text, new, owner, owner_file, key_file)
    refuse_wrong_recipients(git("cat-file", "blob", f"HEAD:{CONF}").decode())
    # The commit names the new key, and a person has saved it.
    shutil.rmtree(work)
    say("The new recovery key is in place and committed, and the key file has been deleted from this computer.")
    say("Push the commit: git push origin HEAD:main")
    say("If the push is refused, or if another person may have seen the old key, read \"Replacing the recovery key\" in scaffold/docs/13-secrets.md. Delete the note with the old recovery key, if there is one.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        die("stopped. To go on, run the same command again.")
