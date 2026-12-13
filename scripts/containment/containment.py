#!/usr/bin/env python3
"""The containment suite's local steps (scripts/containment/README.md).

  containment.py image-tar BINARY OUT.tar
      Write the probe image's root file system as a tar for `docker import`:
      the probe, a setuid-root copy of it (which must not give root), an
      empty /data owned by the app's uid (a new volume copies it), /tmp and
      /etc. Built here rather than with a Dockerfile, so the setuid bit and
      the owners are exact and no build tool or base image is needed.

  containment.py report --expected TSV --out DIR --target-class TEXT
                        [--commit SHA] [--facts JSON] RESULT.json...
      Compare every result with expected.tsv and write, in DIR:
        results.json         every probe's result, evidence and controls
        containment-run.json the run in Monitor's backbar.monitor.run/1 form
                             (suite "containment"), without the evidence
        summary.txt          one line per probe
      Each RESULT.json is either the probe's own report (with "results") or
      one result object written by run.sh. Exit status 0 when every probe is
      denied as expected, 1 when any is allowed, inconclusive, missing or
      unlisted.
"""
import argparse
import datetime
import hashlib
import io
import json
import os
import sys
import tarfile

APP_UID = 65532
SCHEMA = "backbar.monitor.run/1"
KIND = "live assurance run"
SUITE = "containment"


def image_tar(binary, out):
    data = open(binary, "rb").read()

    def entry(name, mode, uid=0, kind=tarfile.REGTYPE, payload=None):
        ti = tarfile.TarInfo(name)
        ti.type = kind
        ti.mode = mode
        ti.uid = ti.gid = uid
        ti.uname = ti.gname = ""
        ti.mtime = 0
        if payload is not None:
            ti.size = len(payload)
            return ti, io.BytesIO(payload)
        return ti, None

    with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as t:
        for ti, f in (
            entry("etc", 0o755, kind=tarfile.DIRTYPE),
            entry("tmp", 0o1777, kind=tarfile.DIRTYPE),
            entry("data", 0o700, uid=APP_UID, kind=tarfile.DIRTYPE),
            entry("probe", 0o755, payload=data),
            entry("probe-suid", 0o4755, payload=data),
        ):
            t.addfile(ti, f)


def read_expected(path):
    rows, header = [], None
    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if not line or line.startswith("#"):
            continue
        cols = line.split("\t")
        if header is None:
            header = cols
            continue
        if len(cols) != len(header):
            raise SystemExit(f"{path}: a row has {len(cols)} columns, not {len(header)}: {line}")
        rows.append(dict(zip(header, cols)))
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise SystemExit(f"{path}: a probe is listed twice")
    for r in rows:
        if r["expect"] != "denied":
            raise SystemExit(f"{path}: {r['id']} expects {r['expect']}; every probe must expect denied")
    return rows


def read_results(paths):
    got = {}
    for p in paths:
        doc = json.load(open(p, encoding="utf-8"))
        for r in doc.get("results", [doc]) if isinstance(doc, dict) else doc:
            if r["id"] in got:
                raise SystemExit(f"{p}: {r['id']} is reported twice")
            if r.get("result") not in ("denied", "allowed", "error"):
                raise SystemExit(f"{p}: {r['id']} has the result {r.get('result')!r}")
            got[r["id"]] = r
    return got


def category(expect, result):
    """Monitor's result category for one probe."""
    if result is None:
        return "not_checked"
    if result == "error":
        return "error"
    return "pass" if result == expect else "fail"


def report(args):
    expected = read_expected(args.expected)
    got = read_results(args.results)
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    facts = json.load(open(args.facts)) if args.facts else {}
    rows = []
    counts = {k: 0 for k in ("pass", "fail", "error", "not_checked", "not_applicable", "accepted_exception")}
    for e in expected:
        r = got.pop(e["id"], None)
        cat = category(e["expect"], r and r["result"])
        counts[cat] += 1
        rows.append({
            "id": e["id"], "area": e["area"], "title": e["title"], "expect": e["expect"],
            "result": r["result"] if r else "missing", "category": cat,
            "controls": {"cis_docker_v1.6.0": e["cis_docker"].split() if e["cis_docker"] != "-" else [],
                         "nist_800_190": e["nist_800_190"].split() if e["nist_800_190"] != "-" else []},
            "finding": None if e["finding"] == "-" else e["finding"],
            "evidence": r.get("evidence", []) if r else ["the probe did not report this result"],
        })
    for extra in sorted(got):
        counts["error"] += 1
        rows.append({"id": extra, "area": extra.split(".")[0], "title": "A probe that expected.tsv does not list",
                     "expect": None, "result": got[extra]["result"], "category": "error",
                     "controls": {}, "finding": None, "evidence": got[extra].get("evidence", [])})
    os.makedirs(args.out, exist_ok=True)
    detail = {"schema": "backbar.containment.results/1", "completed": stamp, "target_class": args.target_class,
              "scaffold_commit": args.commit, "box": facts, "counts": counts, "results": rows}
    detail_bytes = json.dumps(detail, indent=1, sort_keys=False).encode()
    with open(os.path.join(args.out, "results.json"), "wb") as f:
        f.write(detail_bytes)
    digest = hashlib.sha256(detail_bytes).hexdigest()
    run = {
        "schema": SCHEMA,
        "kind": KIND,
        "run_id": f"{SUITE}-{now.strftime('%Y-%m-%dT%H-%M-%SZ')}-{digest[:6]}",
        "suite": SUITE,
        "tool": {"name": "containment", "version": None},
        "benchmark": None,
        "target_class": args.target_class,
        "component": {"name": "machine", "commit": args.commit, "image_digest": None},
        "config_revision": None,
        "started": None,
        "completed": stamp,
        "collected": stamp,
        "outcome": "completed",
        "counts": counts,
        "score": None,
        "results": [{"id": r["id"], "title": r["title"], "result": r["category"], "exception": None,
                     "controls": r["controls"]} for r in rows],
        "deployed_match": None,
        "source_sha256": digest,
        "withheld": "Each probe's evidence names addresses and paths on the test box, so it stays in results.json for operators.",
    }
    with open(os.path.join(args.out, "containment-run.json"), "w", encoding="utf-8") as f:
        json.dump(run, f, indent=1)
        f.write("\n")
    lines = []
    for r in rows:
        mark = {"pass": "PASS", "fail": "FAIL", "error": "ERROR", "not_checked": "MISSING"}[r["category"]]
        note = f" (finding {r['finding']})" if r["finding"] and r["category"] == "fail" else ""
        lines.append(f"{mark:7} {r['id']}: {r['result']}{note}")
    lines.append(f"{counts['pass']} denied as expected, {counts['fail']} allowed, "
                 f"{counts['error']} inconclusive, {counts['not_checked']} missing")
    text = "\n".join(lines) + "\n"
    with open(os.path.join(args.out, "summary.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    sys.stdout.write(text)
    return 0 if counts["pass"] == len(rows) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    it = sub.add_parser("image-tar")
    it.add_argument("binary")
    it.add_argument("out")
    rp = sub.add_parser("report")
    rp.add_argument("--expected", required=True)
    rp.add_argument("--out", required=True)
    rp.add_argument("--target-class", required=True)
    rp.add_argument("--commit")
    rp.add_argument("--facts")
    rp.add_argument("results", nargs="+")
    args = ap.parse_args(argv)
    if args.cmd == "image-tar":
        image_tar(args.binary, args.out)
        return 0
    return report(args)


if __name__ == "__main__":
    sys.exit(main())
