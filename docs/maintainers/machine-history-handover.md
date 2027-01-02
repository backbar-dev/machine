# The temporary Machine history handover

**No server can use this proof.** The first commit of `backbar-dev/machine` was
published without `machine-handover.json`, and a commit cannot be changed
afterwards. A server judges the move with the code of the release it already
runs, so nothing in a newer release can supply the proof either. Each server
moves with one site play from the owner's computer (the upgrade note of
2 January 2027, "A refused host change names the step that works"). The code
below still refuses safely, and it can be removed once every server has moved.

Install and acknowledge the reviewed bridge from the old history first.
The applied scaffold provides the planner and proof code. The seed cannot
authorize itself by carrying a new planner. This mechanism does not
publish a seed, sign a server commit, or make a release migration-ready.

The new public history has one root commit containing a regular 100644
`machine-handover.json` blob:

```json
{
  "schema": 1,
  "from_repository": "uppertoe/vps-base-template",
  "from_commit": "<exact final reviewed old bridge commit, 40 lowercase hex characters>",
  "to_repository": "backbar-dev/machine"
}
```

The placeholder is replaced only when the final old bridge commit exists.
It is not a signing identity. This file is temporary migration metadata;
remove it with the bridge after all gateways and instances have crossed.
Changing it in a descendant cannot change what the root committed to.

Before considering a nonancestor host apply, the wrapper requires signature
verification enabled, native signature verification of the root-recorded
already-applied server commit and deployed release, a nonempty verified
manifest, and fresh selected-main fetch from the live server's fixed source.
`vps-release check-applied` checks only the already-applied stamp. It does
not relax `prepare` or `check-commit` anti-rewind checks and changes no trust
baseline. The planner then binds both signed server gitlinks and repository
URLs to the exact applied/deployed scaffold pair, requires server ancestry,
and requires the target on new Machine main and its root metadata to name
the applied predecessor.

“Same notes” means the existing planner's canonical data: each retained
path, heading, `auto_apply` value and action, exactly. Both the root and the
deployed descendant retain those values. Descriptive prose may be scrubbed
only through the separately reviewed seed diff; canonical fields are never
normalized. Extra classified notes retain their normal decisions. The
normal no-new-note and trust-file gates still apply, as do off/hold and
inventory checks. A failed history proof does not become an acknowledged
ordinary reason: it refuses even with `--notes-done`.

After all planning gates and the site lock, a private durable journal at
`/var/lib/vps-host-apply/machine-handover.json` reserves the exact pair.
Failures leave it pending, allowing that pair to retry only while the
applied stamps remain unchanged. The wrapper records completion only after
the real play returns success and both scaffold/server stamps match. The
stamps currently precede final post_tasks, so advanced or partial stamps
with a pending record mean an incomplete outcome requiring explicit
recovery; they neither consume the record nor authorize a blind retry.
Status and plan only read this state. Completion cannot be reused for
another handover. The existing release rollback remains
separate; this bridge grants no reverse host rewrite.

Seed rewriting must preserve temporary old-authority literals in
`vps-release` repository selection, `machine-handover.py`'s `OLD` constant,
the ordered engine publisher list, and this root metadata. Preserve their
offline fixture expectations too. Rewriting those literals would destroy
the migration proof or fallback, rather than scrub descriptive private
estate prose. The runner's old exact command is likewise removed only in
the separately reviewed bridge cleanup.

Offline validation uses disconnected Git objects, fixed data and temporary
state files. It does not run a host play, systemd, a signature policy change,
or a live handover. A full release still needs independent combined review
and the owner's normal publication and host-operation gates.
