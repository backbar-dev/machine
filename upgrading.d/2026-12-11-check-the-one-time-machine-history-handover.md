## 2026-12-11 — Check the one-time Machine history handover

Auto-apply: no — review and install the bridge on the old Machine history, then run `sudo vps-host-apply --notes-done`.

The already-applied planner can judge one move from
`uppertoe/vps-base-template` to `backbar-dev/machine` without Git ancestry
between those scaffold histories. The new history's unique root must name
the exact applied old bridge commit in `machine-handover.json`. Both server
commits must retain their signed provenance, gitlinks and repository
identities, and the new target must belong to freshly fetched new main.
Every old note path, heading, classification and action stays exactly the
same; descriptive prose is reviewed separately in the seed diff.

This proves only the history handover. Existing off/hold, inventory, trust
file, no-new-note, access guard and play checks keep their decisions. A
trust-file change still requires the normal `--notes-done` acknowledgment.
Neither that flag nor retry can override a failed handover proof. Release
rollback remains available, but reverse host rewriting is not authorized by
the one-time exception.

The root-private journal reserves the exact scaffold/server pair before
the play and records completion only after the real play returns success
and both applied stamps match. An interrupted attempt with unchanged
applied stamps can retry that pair; another pair cannot reuse it. Advanced
or partial stamps while still pending hold as an incomplete outcome for
explicit recovery, since stamps precede the play's final post_tasks.
Remove the temporary bridge, root metadata and old authority references in
a separately reviewed cleanup after every instance and gateway has crossed.
