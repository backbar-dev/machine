#!/usr/bin/env python3
"""Shape the rendered Caddy bundle into one stage of the waterfall.

The renderer (scaffold/docker/render-caddy-routes.sh) writes the bundle the
servers run, with its preamble in every site: compression, the JSON access
log with its token filter, the user attribution and the security and caching
headers. This script keeps the bundle's own text and removes preamble
directives, so that a stage adds one layer at a time and the stage that keeps
all of them is the production bundle byte for byte.

  shape.py BUNDLE [--http] [--encode] [--log] [--headers] [--no-sig-copy]

--http         serve the two sites on plain HTTP (stage 3)
--encode       keep "encode zstd gzip"
--log          keep the access log block and the user attribution
--headers      keep the security and caching headers
--nolog, --noencode are the same as leaving the flag out; the script keeps
nothing by default.
"""
import re
import sys


def main():
    path, args = sys.argv[1], set(sys.argv[2:])
    keep_encode, keep_log, keep_headers = "--encode" in args, "--log" in args, "--headers" in args
    lines = open(path).read().split("\n")
    out, i = [], 0
    in_site = False
    while i < len(lines):
        ln = lines[i]
        m = re.match(r"^(auth|starter)\.\{\$DOMAIN\} \{$", ln)
        if m:
            in_site = True
            out.append(("http://" if "--http" in args else "") + ln)
            i += 1
            continue
        if in_site and ln == "}":
            in_site = False
        if in_site and ln.startswith("    ") and not ln.startswith("     "):
            tok = ln.strip()
            # a four-space block: runs to the next line that is exactly four spaces and a brace
            def block_end(j):
                while not (lines[j].startswith("    }") and not lines[j].startswith("     ")):
                    j += 1
                return j
            if tok.startswith("encode "):
                if keep_encode:
                    out.append(ln)
                i += 1
                continue
            if tok == "log {":
                j = block_end(i)
                if keep_log:
                    out.extend(lines[i:j + 1])
                i = j + 1
                continue
            if tok.startswith("log_append "):
                if keep_log:
                    out.append(ln)
                i += 1
                continue
            if tok.startswith("@scaffold_static_versioned {"):
                j = block_end(i)
                if keep_headers:
                    out.extend(lines[i:j + 1])
                i = j + 1
                continue
            if tok.startswith("header ") and tok.endswith("{"):
                j = block_end(i)
                if keep_headers:
                    out.extend(lines[i:j + 1])
                i = j + 1
                continue
            if tok.startswith(("header ", "@scaffold_static_hashed ", "@scaffold_opener_default ")):
                if keep_headers:
                    out.append(ln)
                i += 1
                continue
        out.append(ln)
        i += 1
    sys.stdout.write("\n".join(out))


main()
