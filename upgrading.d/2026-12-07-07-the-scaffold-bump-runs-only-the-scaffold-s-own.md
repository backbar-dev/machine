## 2026-12-07 — The scaffold bump runs only the scaffold's own code

Auto-apply: no — add the verified command to the Renovate runner's allow-list, then set it as the scaffold rule's post-upgrade command in each server's renovate.json5 (docs/12, "What the scaffold bump runs")

The Renovate scaffold bump ran `bash scripts/check-server-files.sh --fix` in
the fleet's Renovate runner. That runs the server repository's own copy of
the shim, with a token that also reaches the owner's other server
repositories. A person who could change one server's `main`, or point its
`.gitmodules` elsewhere, could therefore have run code with that token.
docs/12 now gives a verified command, which runs
`scaffold/scripts/server/check-server-files.sh --fix` only when `scaffold`
is a clean checkout of a commit on the scaffold's `main`, fetched from its
fixed address. The server's shim is never run.

`check-server-files.sh` now runs its Python with `-I`, so a module file such
as `re.py` at the server's root is no longer imported in place of the
standard one. That applied to CI and to operators' runs too. `--fix` refuses
to write through a symbolic link, and the check warns while a server's
Renovate config names the old command. docs/12 also records what each of
Renovate's credentials reaches, and the narrowest scopes proposed for them.

**Operator actions.** In order:

1. In `uppertoe/renovate-runner`'s `config.js`, add the verified command to
   `allowedCommands` beside the old pattern (docs/12 shows the line).
2. In each server's `renovate.json5`, set the scaffold rule's
   `postUpgradeTasks.commands` to the verified command. Once
   `check-server-files.sh` no longer prints the warning, the change is
   complete.
3. Once every server has moved over, remove the old pattern from the
   allow-list.
