"""Fetch missing test images before starting containers."""

import re
import subprocess
import sys
import time


# Match a single Docker registry read failure. A pull error can include
# a signed download URL, so keep it out of the job log.
TRANSIENT = re.compile(
    r"(?:docker: )?(?:Error response from daemon: )?(?:unknown: )?"
    r"(?:failed to copy: httpReadSeeker: failed open: )?"
    r"unexpected status from (?:GET|HEAD) request to https?://\S+ "
    r"(502 Bad Gateway|503 Service Unavailable|504 Gateway Timeout)"
)
# Docker Hub's front can refuse a request with a web page, which passes. The
# registry itself refuses a wrong name or a private image in plain words.
WEB_PAGE = re.compile(r"[^\n<]*\bdenied:\s*<(?:!doctype html|html)\b.*", re.IGNORECASE | re.DOTALL)
TITLE = re.compile(r"<title>([^<]{1,80})", re.IGNORECASE)


def passing_failure(message):
    """(the failure in the registry's words, the seconds to wait), or None."""
    failure = TRANSIENT.fullmatch(message)
    if failure:
        return failure[1], (3, 6)
    if WEB_PAGE.fullmatch(message):
        title = TITLE.search(message)
        return "denied, and a web page" + (f" titled {title[1].strip()!r}" if title else ""), (30, 90)
    return None


def ensure_image(image):
    def docker(*args):
        return subprocess.run(["docker", *args, image], timeout=120,
                              capture_output=True, text=True, errors="replace")

    try:
        local = docker("image", "inspect", "--format", "{{.Id}}")
        if local.returncode == 0:
            return 0
        missing = f"No such image: {image}"
        if local.returncode != 1 or local.stderr.strip() not in (
            "Error: " + missing, "Error response from daemon: " + missing
        ):
            print(f"Cannot inspect the local image {image}.", file=sys.stderr)
            return 1
        for attempt in range(3):
            result = docker("pull", "--quiet")
            if result.returncode == 0:
                return 0
            failure = passing_failure(result.stderr.strip())
            if result.returncode != 1 or not failure:
                print(f"Cannot pull {image} (Docker exit {result.returncode}).", file=sys.stderr)
                return 1
            print(f"Registry read for {image} failed with {failure[0]}.", file=sys.stderr)
            if attempt == 2:
                return 1
            delay = failure[1][attempt]
            print(f"Retrying in {delay} seconds.", file=sys.stderr)
            time.sleep(delay)
    except subprocess.TimeoutExpired:
        print(f"Docker exceeded 120 seconds for {image}.", file=sys.stderr)
        return 124


if __name__ == "__main__":
    for ref in sys.argv[1:]:
        status = ensure_image(ref)
        if status:
            sys.exit(status)
