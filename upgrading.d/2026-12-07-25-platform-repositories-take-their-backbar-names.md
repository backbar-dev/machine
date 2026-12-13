## 2026-12-07 — Platform repositories take their Backbar names in backbar-dev

Auto-apply: yes

Each platform repository is renamed as it moves to `backbar-dev`. The
scaffold becomes `backbar-dev/machine`, the server template
`backbar-dev/theatre` and the sign-in gateway `backbar-dev/interlock`, whose
image is published as `ghcr.io/backbar-dev/interlock` beside
`ghcr.io/backbar-dev/interlock`. The template's own workflows now
recognise `backbar-dev/theatre`, and the image age check excludes
`ghcr.io/backbar-dev/interlock`.

This corrects the earlier note on workflow callers: after the scaffold has
moved, a server moves to it by changing the `url` in `.gitmodules` to
`https://github.com/backbar-dev/machine.git` and running
`bash scripts/check-server-files.sh --fix`, in one signed commit. A server
repo needs no change for this release.
