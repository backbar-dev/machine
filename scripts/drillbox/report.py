#!/usr/bin/env python3
"""report.py: write a drill-rebuild run's report.json and report.md.

    report.py OUT_DIR STARTED FINISHED COMMIT RESULT RUN

OUT_DIR holds stages.tsv (step, stage, result, seconds, reason), the build's
own build/stages.tsv (stage, result, seconds) and build/box-facts.txt, the
box's box.json, and the containment suite's containment-run.json when it ran.
"""
import json
import os
import sys


def read(out, path):
    try:
        with open(os.path.join(out, path)) as f:
            return f.read()
    except OSError:
        return ""


def main():
    out, started, finished, commit, result, run = sys.argv[1:7]
    stages = []
    for line in read(out, "stages.tsv").splitlines():
        f = line.split("\t")
        if len(f) >= 5:
            stages.append({"step": int(f[0] or 0), "stage": f[1], "result": f[2],
                           "seconds": int(f[3]), "reason": f[4]})
    build = []
    for line in read(out, "build/stages.tsv").splitlines():
        f = line.split("\t")
        if len(f) >= 3:
            build.append({"stage": f[0], "result": f[1], "seconds": int(f[2])})
    facts = read(out, "build/box-facts.txt").splitlines()
    box = {}
    for name in ("box.json",):
        try:
            box = json.loads(read(out, name) or "{}")
        except ValueError:
            box = {}
    cont = None
    try:
        cont = json.loads(read(out, "containment/containment-run.json"))
    except ValueError:
        cont = None
    rep = {
        "schema": "backbar.drill-rebuild/1",
        "run": run, "result": result, "started": started, "finished": finished,
        "scaffold_commit": commit,
        "box": {"provider": box.get("provider", ""), "type": box.get("type", ""),
                "location": box.get("location", ""), "image": "ubuntu-24.04",
                "kernel": facts[0] if facts else "", "arch": facts[1] if len(facts) > 1 else "",
                "os": facts[2] if len(facts) > 2 else ""},
        "stages": stages,
        "build": build,
        "containment": cont,
        "data": "synthetic fixtures only; every credential was made for the run and thrown away",
    }
    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(rep, f, indent=2)
        f.write("\n")

    counts = {k: sum(1 for s in stages if s["result"] == k) for k in ("pass", "fail", "skip")}
    opening = {
        "pass": "No stage failed.",
        "fail": "At least one stage failed.",
        "error": "The run stopped before the end.",
    }.get(result, result)
    md = [f"# Drill {run}", "",
          f"{opening} {counts['pass']} stages passed, {counts['fail']} failed and {counts['skip']} were skipped. "
          f"The run went from {started} to {finished}, with the scaffold at `{commit}`.", ""]
    b = rep["box"]
    if b["type"]:
        where = f" in {b['location']}" if b["location"] else ""
        md += [f"The box was a {b['type']}{where}" + (f", running {b['os']} on kernel {b['kernel']} ({b['arch']})." if b["os"] else "."), ""]
    md += ["| Step | Stage | Result | Seconds | Reason |", "| ---: | --- | --- | ---: | --- |"]
    for s in stages:
        reason = s["reason"].replace("|", "/")
        md.append(f"| {s['step'] or ''} | {s['stage']} | {s['result']} | {s['seconds']} | {reason} |")
    if build:
        md += ["", "The provision stage's own steps:", "", "| Build step | Result | Seconds |", "| --- | --- | ---: |"]
        md += [f"| {s['stage']} | {s['result']} | {s['seconds']} |" for s in build]
    md += ["", "Each stage's log is beside this report. The data was synthetic, and every credential was made for the run and thrown away."]
    with open(os.path.join(out, "report.md"), "w") as f:
        f.write("\n".join(md) + "\n")


if __name__ == "__main__":
    main()
