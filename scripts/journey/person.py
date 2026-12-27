#!/usr/bin/env python3
"""person.py -- run a command at a terminal and answer its questions.

  person.py LOG [REGEX=ANSWER]... -- COMMAND...

A rule answers a question that its REGEX matches. An answer that starts with
@ names a file in ~/passwords, which is made with a random value when it does
not exist, and its value is taken out of LOG. A question that no rule answers
ends the command after a quiet minute with status 97, so that nothing is
guessed. The status is the command's own otherwise.
"""
import os
import pty
import re
import secrets
import select
import signal
import sys
import time

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")
QUIET = 60
# A quiet line is a question when it ends like one: provision.sh also has
# quiet minutes, in which Ansible has ended its line.
QUESTION = re.compile(r"[?:>\])] ?$")


def main():
    at = sys.argv.index("--")
    log, rules = sys.argv[1], [r.split("=", 1) for r in sys.argv[2:at]]
    os.umask(0o077)
    hidden = []

    def value(answer):
        if not answer.startswith("@"):
            return answer
        path = os.path.expanduser("~/passwords/" + answer[1:])
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(secrets.token_urlsafe(24))
        with open(path, encoding="utf-8") as f:
            hidden.append(f.read().strip())
        return hidden[-1]

    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(sys.argv[at + 1], sys.argv[at + 1:])
    text, seen, last, status = "", 0, time.time(), None
    with open(log, "w", encoding="utf-8", errors="replace") as out:
        while True:
            if select.select([fd], [], [], 0.5)[0]:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                new = data.decode("utf-8", "replace")
                text, last = text + new, time.time()
                shown = ANSI.sub("", new)
                for h in hidden:
                    shown = shown.replace(h, "[hidden]")
                out.write(shown)
                out.flush()
                sys.stdout.write(shown)
                sys.stdout.flush()
                continue
            screen = ANSI.sub("", text)
            line = screen[seen:].rsplit("\n", 1)[-1]
            if not QUESTION.search(line) or time.time() - last < 0.8:
                continue
            answer = next((a for rule, a in rules if re.search(rule, screen[seen:])), None)
            if answer is not None:
                os.write(fd, value(answer).encode() + b"\n")
                seen, last = len(screen), time.time()
            elif time.time() - last > QUIET:
                print(f"\nperson.py: ERROR: no answer to this question: {line}", flush=True)
                os.killpg(pid, signal.SIGTERM)
                status = 97
                break
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    sys.exit(status or (code if code >= 0 else 128 - code))


if __name__ == "__main__":
    main()
