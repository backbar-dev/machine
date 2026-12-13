#!/usr/bin/env bash
# lib.sh: the server-repo assembly that the containment suite (run.sh) and
# the security lab (scripts/security-lab/lab.sh) share. Source it; each
# function prints its reason on stderr and returns non-zero on failure.

# copy_scaffold REPO DEST copies this scaffold into DEST/scaffold, as git
# sees the working tree (uncommitted changes included, ignored files left
# out), exactly as cis-scan.sh copies it.
copy_scaffold() {
  local repo=$1 dest=$2
  mkdir -p "$dest/scaffold" || return 1
  git -C "$repo" ls-files -z --cached --others --exclude-standard \
    | (cd "$repo" && COPYFILE_DISABLE=1 tar --null -T - -cf -) | tar -xf - -C "$dest/scaffold" \
    || { echo "could not copy the scaffold into $dest" >&2; return 1; }
}

# fetch_pinned SOURCES DEST [PREFIX] fetches each file listed in SOURCES (a
# sources.tsv: destination, URL and SHA-256, tab-separated) into DEST, and
# refuses any file whose SHA-256 differs from its pin. With PREFIX, only the
# destinations that start with it are fetched.
fetch_pinned() {
  local sources=$1 dest=$2 prefix=${3:-} name got
  name=$(basename "$sources")
  while IFS=$'\t' read -r file url sum; do
    [[ -z $file || $file == \#* ]] && continue
    [[ -n $prefix && $file != "$prefix"* ]] && continue
    mkdir -p "$dest/$(dirname "$file")" || return 1
    curl -fsSL --proto '=https' --retry 3 -o "$dest/$file" "$url" \
      || { echo "could not fetch $url" >&2; return 1; }
    got=$(python3 -I -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$dest/$file")
    [[ $got == "$sum" ]] || { echo "$file does not match its pinned SHA-256 in $name" >&2; return 1; }
  done <"$sources"
}

# mark_signin_public FILE marks the sign-in site in the gateway's catalogue
# public for the renderer. The catalogue is written for any Caddyfile, and a
# server repo marks its sign-in site public, as this does.
mark_signin_public() {
  python3 -I - "$1" <<'PY'
import re, sys
p = sys.argv[1]
s = open(p).read()
s, n = re.subn(r"(?m)^(auth\.\{\$DOMAIN\} \{)$", "# scaffold-lint: public -- the sign-in service itself\n\\1", s, count=1)
if n != 1:
    sys.exit("auth.caddy: the sign-in site was not found")
open(p, "w").write(s)
PY
}
