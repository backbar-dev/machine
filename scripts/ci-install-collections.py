#!/usr/bin/env python3
"""Install the CI collections. Retry only a failed read from Galaxy."""
import os
import re
import subprocess
import sys
import time


# With --no-cache, ansible-core retries API timeouts and 429, 502 and 520
# itself. It can otherwise retry against an incomplete cache entry. Archive
# GETs report raw HTTP errors instead and do not get those API retries.
COMMAND = ["ansible-galaxy", "collection", "install", "--no-cache",
           "--clear-response-cache", "-r", "ansible/requirements.yml"]
ARCHIVE = "Failed to download collection tar from 'default'"
READ_ERROR = ARCHIVE + " due to the following unforeseen error: "
API = re.compile(
    r"Error when (?:finding available api versions|getting (?:available collection versions|"
    r"collection version metadata) for [\w.:-]+) from default \(https://galaxy\.ansible\.com(?:/api/)?\) "
    r"\(HTTP Code: (?:408, Message: Request Timeout|503, Message: Service Unavailable|"
    r"504, Message: Gateway Timeout)(?: Code: Unknown)?\)"
)
NETWORK = r"<urlopen error (?:\[Errno -3\] Temporary failure in name resolution|\[Errno 104\] Connection reset by peer)>"


def transient(stderr):
    """Only one recognised error may cause a retry. Fail on unknown output."""
    lines = stderr.splitlines()
    if not lines or not lines[-1].startswith("[ERROR]: "):
        return False
    message = lines.pop().removeprefix("[ERROR]: ")
    for line in lines:
        if re.fullmatch(r"\[WARNING\]: [\w.:-]+ does not have requires_ansible metadata\.", line):
            continue
        # On a lookup error the client can warn about skipping this
        # server, repeating the same diagnostic before the final error.
        if not re.fullmatch(
            r"\[WARNING\]: Skipping Galaxy server https://galaxy\.ansible\.com(?:/api/)?\. Got an "
            r"unexpected error when getting available versions of collection [\w.]+: " + re.escape(message), line
        ):
            return False
    if message.startswith(READ_ERROR):
        return message.removeprefix(READ_ERROR) in {
            "The read operation timed out", "timed out", "[Errno 104] Connection reset by peer",
        }
    if message.startswith(ARCHIVE + ": "):
        detail = message.removeprefix(ARCHIVE + ": ")
        return detail in {
            "HTTP Error 408: Request Timeout", "HTTP Error 429: Too Many Requests",
            "HTTP Error 502: Bad Gateway", "HTTP Error 503: Service Unavailable",
            "HTTP Error 504: Gateway Timeout", "<urlopen error timed out>",
            "<urlopen error The read operation timed out>",
        } or bool(re.fullmatch(NETWORK, detail))
    return bool(API.fullmatch(message) or re.fullmatch(
        r"Unknown error when attempting to call Galaxy at 'https://galaxy\.ansible\.com/[\w./?=&%-]*': "
        + NETWORK, message))


def main():
    for delay in (3, 6, None):
        try:
            result = subprocess.run(COMMAND, env={**os.environ, "ANSIBLE_NOCOLOR": "1"},
                                    stderr=subprocess.PIPE, text=True, timeout=300)
        except subprocess.TimeoutExpired as exc:
            if exc.stderr:
                sys.stderr.write(exc.stderr.decode("utf-8", errors="replace"))
            print("\nGalaxy installation exceeded 300 seconds.", file=sys.stderr)
            return 124
        sys.stderr.write(result.stderr)
        if result.returncode != 1 or delay is None or not transient(result.stderr):
            return result.returncode
        print(f"Galaxy read failed. Retrying in {delay} seconds.", file=sys.stderr)
        time.sleep(delay)


if __name__ == "__main__":
    sys.exit(main())
