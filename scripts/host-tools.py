#!/usr/bin/env python3
"""host-tools.py -- the restic, SOPS and age releases that servers install.

pins/host-tools.yml names one release file for each tool and architecture.

  host-tools.py check [--pins FILE]
      Fail unless the pins file has exactly the expected shape, both
      architectures of a tool are at one version, and each checksum is one
      that the publisher signed. With --pins, judge FILE with this
      checkout's rules and keys, and refuse a version below this checkout's
      own pin: CI judges a pull request's pins from its base commit this way
      (scripts/check-host-tool-pins.sh).
        restic  SHA256SUMS, signed with the maintainer's OpenPGP key
                (pins/keys/restic.asc)
        SOPS    checksums.txt, signed by its release workflow through
                Sigstore; there is no key to pin, so the workflow's identity
                and the release tag are pinned instead
        age     a Sigsum proof for each file, signed with the project's
                keys (pins/keys/age.pub) and logged publicly. A proof covers
                the file's checksum and neither its name nor its version, so
                the version and architecture are read from the programs
      Needs gpg, docker (the cosign image that ci.yml names) and go.

  host-tools.py install [--previous] DEST TOOL...
      Download each TOOL for this computer's architecture, check it against
      its pin and only then unpack it into DEST. With --previous, install the
      version that was pinned before the current one, for the tests that go
      from the old version to the new one.

Only the standard library is used, so the pins file is read by pattern.
"""
import bz2
import hashlib
import io
import pathlib
import platform
import re
import subprocess
import sys
import tarfile
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
PINS = "pins/host-tools.yml"
SETUP_PINS = "pins/setup-tools.yml"
KEYS = ROOT / "pins/keys"
RESTIC_SIGNER = "CF8F18F2844575973F79D4E191A6868BD3F7A907"
SIGSUM_VERIFY = "sigsum.org/sigsum-go/cmd/sigsum-verify@v0.13.1"
ARCHES = ("amd64", "arm64")
REPOS = {"restic": "restic/restic", "sops": "getsops/sops", "age": "FiloSottile/age"}
FILES = {"restic": "restic_{v}_linux_{a}.bz2", "sops": "sops-v{v}.linux.{a}",
         "age": "age-v{v}-linux-{a}.tar.gz"}
LINE = re.compile(r"  (amd64|arm64): \{version: (v\d+\.\d+\.\d+), sha256: ([0-9a-f]{64})\}  # (\S+)")

# The release before the one pinned when this file began, used until the
# history of the pins file holds an earlier version.
FIRST_PREVIOUS = {
    "restic": {"amd64": ("v0.19.1", "f415415624dcc452f2a02b8c33641791a8c6d6d3b65bbb3543fcf9a25151585c"),
               "arm64": ("v0.19.1", "a5f64aaab53d51e311fa3829124c5b703f2d14cf187d8640b6be3b2b49376465")},
    "sops": {"amd64": ("v3.13.2", "154dfe4cd70554bdd82b98e4cd4acf191d43d01ead6f00a73477aa44c4ac42ef"),
             "arm64": ("v3.13.2", "78abf2e15c86250a1553ae6f53aba96be6b2a8126f160b1534959add3467ad76")},
    "age": {"amd64": ("v1.3.1", "bdc69c09cbdd6cf8b1f333d372a1f58247b3a33146406333e30c0f26e8f51377"),
            "arm64": ("v1.3.1", "c6878a324421b69e3e20b00ba17c04bc5c6dab0030cfe55bf8f68fa8d9e9093a")},
}


class Refused(Exception):
    pass


def parse(text):
    """{tool: {arch: (version, sha256)}}, or Refused when the file is anything else."""
    pins, tool = {}, None
    for n, line in enumerate(text.splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        if line.endswith(":") and line[:-1] in REPOS and line[:-1] not in pins:
            tool = line[:-1]
            pins[tool] = {}
            continue
        m = LINE.fullmatch(line)
        if not m or tool is None or m[1] in pins[tool] or m[4] != REPOS[tool]:
            raise Refused(f"{PINS} line {n} is not a release pin: {line!r}")
        pins[tool][m[1]] = (m[2], m[3])
    for name in REPOS:
        arches = pins.get(name, {})
        if set(arches) != set(ARCHES):
            raise Refused(f"{PINS} must pin {name} for {' and '.join(ARCHES)}")
        if len({version for version, _ in arches.values()}) != 1:
            raise Refused(f"{PINS} pins {name} at different versions for each architecture")
    return pins


def fetch(url):
    done = subprocess.run(
        ["curl", "-fsSL", "--retry", "3", "--retry-delay", "3", "--retry-connrefused",
         "--retry-max-time", "180", "--connect-timeout", "10", "--max-time", "120", url],
        capture_output=True)
    if done.returncode:
        raise Refused(f"could not download {url}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def release_url(tool, version, name):
    return f"https://github.com/{REPOS[tool]}/releases/download/{version}/{name}"


def verify(argv, what, **kwargs):
    done = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    if done.returncode:
        raise Refused(f"{what} does not verify: {(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout


def listed(sums, name):
    """The checksum a verified checksums file gives for one file."""
    found = [line.split()[0] for line in sums.decode().splitlines() if line.split()[1:] == [name]]
    if len(found) != 1:
        raise Refused(f"the publisher's checksums do not list {name} once")
    return found[0]


def judge_signature(status):
    """Refuse gpg's status output unless one good signature is the maintainer's.
    gpg also exits 0 for a signature by an expired or a revoked key."""
    lines = [line.split() for line in status.splitlines() if line.startswith("[GNUPG:] ")]
    said = [line[1] for line in lines]
    bad = sorted({"BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG", "KEYREVOKED"} & set(said))
    if bad or said.count("GOODSIG") != 1:
        raise Refused(f"the signature on restic's SHA256SUMS is not a good one: gpg says {bad or said}")
    # The last field of VALIDSIG is the primary key's fingerprint.
    signers = [line[-1] for line in lines if line[1] == "VALIDSIG"]
    if signers != [RESTIC_SIGNER]:
        raise Refused(f"restic's SHA256SUMS is signed by {signers}, not {RESTIC_SIGNER}")


def signed_restic(version, get, work):
    sums = get(release_url("restic", version, "SHA256SUMS"))
    (work / "SHA256SUMS").write_bytes(sums)
    (work / "SHA256SUMS.asc").write_bytes(get(release_url("restic", version, "SHA256SUMS.asc")))
    home = work / "gnupg"
    home.mkdir(mode=0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--quiet", "--no-autostart"]
    verify([*gpg, "--import", str(KEYS / "restic.asc")], "the restic key")
    status = verify([*gpg, "--status-fd", "1", "--verify", str(work / "SHA256SUMS.asc"),
                     str(work / "SHA256SUMS")], "the signature on restic's SHA256SUMS")
    judge_signature(status)
    return sums


def cosign_image():
    """The pinned image that checks SOPS, from the workflow, where Renovate keeps it current."""
    found = re.findall(r"^ +COSIGN_IMAGE: (\S+@sha256:[0-9a-f]{64})$",
                       (ROOT / ".github/workflows/ci.yml").read_text(), re.M)
    if len(found) != 1:
        raise Refused(".github/workflows/ci.yml does not name one pinned COSIGN_IMAGE")
    return found[0]


def signed_sops(version, get, work):
    base = f"sops-{version}.checksums"
    sums = get(release_url("sops", version, base + ".txt"))
    (work / "sums").write_bytes(sums)
    (work / "bundle").write_bytes(get(release_url("sops", version, base + ".sigstore.json")))
    work.chmod(0o755)
    verify(["docker", "run", "--rm", "-v", f"{work}:/work:ro", cosign_image(), "verify-blob", "/work/sums",
            "--bundle", "/work/bundle",
            "--certificate-identity",
            f"https://github.com/getsops/sops/.github/workflows/release.yml@refs/tags/{version}",
            "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com"],
           "the signature on SOPS's checksums")
    return sums


def check_age_build(data, name, version, arch, work):
    """Refuse an age archive whose programs were not built as VERSION for ARCH."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for program in ("age", "age-keygen"):
            path = work / f"{arch}-{program}"
            path.write_bytes(tar.extractfile(f"age/{program}").read())
            info = [line.split() for line in verify(["go", "version", "-m", str(path)],
                                                    f"the build information in {name}").splitlines()]
            built = {"version": [f[2] for f in info if f[:2] == ["mod", "filippo.io/age"] and len(f) > 2],
                     "program": [f[1] for f in info if f[:1] == ["path"] and len(f) > 1],
                     "system": [f[1] for f in info if f[:1] == ["build"] and f[1].startswith(("GOOS=", "GOARCH="))]}
            want = {"version": [version], "program": [f"filippo.io/age/cmd/{program}"],
                    "system": [f"GOARCH={arch}", "GOOS=linux"]}
            if built != want:
                raise Refused(f"{name} holds a program built as {built}, not {want}")


def check_tool(tool, pins, get=fetch):
    """Refuse the tool's pins unless its publisher signed each checksum."""
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp)
        version = pins["amd64"][0]
        if tool != "age":
            sums = {"restic": signed_restic, "sops": signed_sops}[tool](version, get, work)
        for arch, (_, sha) in pins.items():
            name = FILES[tool].format(v=version[1:], a=arch)
            if tool == "age":
                # The proof signs the file's checksum, so the pin is checked directly.
                proof = work / f"{arch}.proof"
                proof.write_bytes(get(release_url(tool, version, name + ".proof")))
                verify(["go", "run", SIGSUM_VERIFY, "--raw-hash", "-k", str(KEYS / "age.pub"),
                        "-P", "sigsum-generic-2025-1", str(proof)],
                       f"age's proof for {name} and the pinned checksum", input=sha)
                check_age_build(download(tool, version, name, sha, get), name, version, arch, work)
            elif listed(sums, name) != sha:
                raise Refused(f"{PINS} gives {name} the checksum {sha}, and its publisher signed {listed(sums, name)}")


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True).stdout


def previous(tool):
    """The tool's pins before the current version, from the pins file's history."""
    current = parse((ROOT / PINS).read_text())[tool]["amd64"][0]
    if git("rev-parse", "--is-shallow-repository").strip() == "true":
        raise Refused("the previous pin is read from history, so the checkout needs fetch-depth: 0")
    for commit in git("log", "--first-parent", "--format=%H", "--", PINS).split():
        try:
            pins = parse(git("show", f"{commit}:{PINS}"))[tool]
        except (Refused, subprocess.CalledProcessError):
            continue
        if pins["amd64"][0] != current:
            return pins
    return FIRST_PREVIOUS[tool]


def download(tool, version, name, sha, get):
    """The release file, once its checksum is the pinned one."""
    data = get(release_url(tool, version, name))
    got = hashlib.sha256(data).hexdigest()
    if got != sha:
        raise Refused(f"{name} has the checksum {got}, not the pinned {sha}")
    return data


def refuse_older(pins, base):
    """Refuse a version below the one pinned before the change."""
    for tool in REPOS:
        new, old = (tuple(int(n) for n in p[tool]["amd64"][0][1:].split(".")) for p in (pins, base))
        if new < old:
            raise Refused(f"{tool} would go back from {base[tool]['amd64'][0]} to {pins[tool]['amd64'][0]}")


def architecture():
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if not arch:
        raise Refused(f"there is no pinned release for the architecture {machine}")
    return arch


def install_compose(dest, get=fetch):
    """The Compose program of pins/setup-tools.yml, for the computer that sets up
    a server. A server takes Compose from Docker's own packages."""
    arch = architecture()
    pins = {m[1]: (m[2], m[3]) for m in map(LINE.fullmatch, (ROOT / SETUP_PINS).read_text().splitlines())
            if m and m[4] == "docker/compose"}
    if set(pins) != set(ARCHES):
        raise Refused(f"{SETUP_PINS} must pin docker/compose for {' and '.join(ARCHES)}")
    version, sha = pins[arch]
    name = {"amd64": "docker-compose-linux-x86_64", "arm64": "docker-compose-linux-aarch64"}[arch]
    data = get(f"https://github.com/docker/compose/releases/download/{version}/{name}")
    got = hashlib.sha256(data).hexdigest()
    if got != sha:
        raise Refused(f"{name} has the checksum {got}, not the pinned {sha}")
    dest = pathlib.Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    new = dest / ".docker-compose.new"
    new.write_bytes(data)
    new.chmod(0o755)
    new.replace(dest / "docker-compose")


def install(tool, pins, dest, get=fetch):
    arch = architecture()
    version, sha = pins[arch]
    name = FILES[tool].format(v=version[1:], a=arch)
    data = download(tool, version, name, sha, get)
    if tool == "restic":
        files = {"restic": bz2.decompress(data)}
    elif tool == "sops":
        files = {"sops": data}
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            files = {n: tar.extractfile(f"age/{n}").read() for n in ("age", "age-keygen")}
    dest.mkdir(parents=True, exist_ok=True)
    for n, content in files.items():
        (dest / n).write_bytes(content)
        (dest / n).chmod(0o755)
    print(f"installed {tool} {version} in {dest}")


def main(argv):
    if argv == ["check"] or (argv[:2] == ["check", "--pins"] and len(argv) == 3):
        pins = parse((ROOT / PINS).read_text())
        if len(argv) == 3:
            base, pins = pins, parse(pathlib.Path(argv[2]).read_text())
            refuse_older(pins, base)
        for tool in REPOS:
            check_tool(tool, pins[tool])
            print(f"{tool} {pins[tool]['amd64'][0]}: the publisher signed both checksums")
        return 0
    if argv[:1] == ["install"]:
        old = argv[1:2] == ["--previous"]
        dest, *tools = argv[2 if old else 1:] or [""]
        if dest and tools and set(tools) <= set(REPOS):
            for tool in tools:
                pins = previous(tool) if old else parse((ROOT / PINS).read_text())[tool]
                install(tool, pins, pathlib.Path(dest))
            return 0
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Refused as why:
        print(f"host-tools: {why}", file=sys.stderr)
        sys.exit(1)
