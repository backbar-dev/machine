## 2026-12-07 — Workflow callers name the scaffold repository in .gitmodules

Auto-apply: yes

The platform repositories are moving from `uppertoe` to the `backbar-dev`
organisation. GitHub Actions does not follow a moved repository's redirect
for a reusable workflow, so the three callers in a server repo
(`ci.yml`, `container-security.yml` and `secret-scan.yml`) must name the
scaffold's new owner once it has moved. `check-server-files.sh` now writes
the owner and name from the scaffold URL in the server's `.gitmodules`, in
the forms the release tree accepts. For every server today that URL names
`backbar-dev/machine`, so the rendered callers are unchanged.

The template's own workflows (CodeQL, Scorecard, digest freshness and
update-pipeline freshness) now recognise `server-instance-template` under
either owner, and the image age check excludes the gateway image under
either owner.

A server repo needs no change for this release. After the scaffold has
moved, a server moves to it by changing the `url` in `.gitmodules` to
`https://github.com/backbar-dev/vps-base-template.git` and running
`bash scripts/check-server-files.sh --fix`, in one signed commit. Until then,
the old URL keeps working through GitHub's redirect.
