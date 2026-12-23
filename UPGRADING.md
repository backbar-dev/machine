# Upgrading an existing instance

Server repos pin this scaffold as a git submodule. Renovate bumps the pointer
and the automatic deploy ships the compose and Caddy parts of a change; the
host layer (roles, timers, scripts) changes only when an operator re-runs the
site play. The mechanics are always the same (docs/12); what varies is the
*operator actions* that accompany a given range of scaffold changes. The
upgrade notes in [`upgrading.d/`](upgrading.d/) record those actions, one
file per change.

## How to upgrade

1. Note your current pointer date: `git -C scaffold log -1 --format=%cs`
2. If `renovate.json5` extends both a server preset and the retired
   `renovate/image-waits.json5`, remove the latter first. The server preset
   already provides the wait. For local `staged-by-pr-age` rules, see
   [the shared preset](docs/12-applying-scaffold-updates.md#the-shared-renovate-preset).
   Bump the pointer, unless Renovate already has. By hand:
   `git -C scaffold fetch && git -C scaffold checkout <commit>`, then
   `bash scaffold/scripts/server/check-server-files.sh --fix`, which also
   renders each copy's files and the Caddy files. Review `git status`, and
   commit `scaffold`, `apps`, `scripts`, `.github`, `.gitignore`, `.generated` and
   any other file the check wrote (`git add -A`). CI fails on drift if the
   workflow callers or the rendered files do not match the new commit
   (docs/14 "Bumping the pointer"). An earlier note may ask you to run the
   renderers by hand after the update. From the release that contains the note
   of 23 December 2026, "A scaffold update renders the app copies and Caddy
   files", that step is already done.
3. **Read every note dated on or after your old pointer date** and collect
   the operator actions. The notes are named by date, and
   `python3 scaffold/scripts/upgrading-notes.py show --since <date> scaffold`
   prints them newest first.
4. Re-run the site play (`site-quick.yml`, or `site-first-run.yml` when a
   note says so), then the note-specific actions. On a restricted-mode
   server the inventory connects as `admin`; the deploy account cannot run a
   site play.
5. Re-baseline evidence: `ansible-playbook -i ansible/hosts
   scaffold/ansible/audit-all.yml`, and acknowledge the expected AIDE delta
   (`sudo aide-rebaseline` records the diff to the journal first).

Skipping several versions is fine: apply the union of the actions, once.

## The notes

Each note is a file of its own, `upgrading.d/<YYYY-MM-DD>-<slug>.md`, so
that pull requests adding notes never touch the same lines. A note opens with
its heading, `## <YYYY-MM-DD> — <title>`, and the date in the heading matches
the file name. The notes are read newest first, in reverse order of file
name. The heading identifies the note on servers, so a merged heading must
not change.

Every note carries one classification line under its heading.
`Auto-apply: yes` means a server may apply the note's host changes by itself.
`Auto-apply: no — <the operator action>` means a person must act first, and
the text after the dash names an action that a person alone can take. A server that applies its own host
layer (`vps-host-apply`, docs/12) reads these lines for every note newer than
the scaffold it last applied, and stops with one alert when any says `no`.
CI refuses a note without the line, a dated entry added to this file, and a
pull request that changes the host layer (`ansible/`) without adding a note.

Until December 2026 the notes were entries in this file. They moved into
`upgrading.d/` unchanged, with the same headings, and the notes from a day
with several entries carry a number (`2026-12-06-01-…`) that keeps their
order.
