## 2026-12-21 — A dry run checks the engine it would install

Auto-apply: no — review the deploy engine check change, then run `sudo vps-host-apply --notes-done`.

A dry run of a play that installs a different deploy engine used to check
the engine already staged on the server. After an upgrade that file is the
newer engine, so a dry run of a rollback to the previous engine failed its
checksum even when the previous engine was correct. A dry run now checks
the engine a real run would install against the committed checksum: the
controller copy named by `deploy_engine_binary_src`, or the engine fetched
from the same two publishers into a scratch folder, which the dry run then
removes. A real run is unchanged. It still checks the staged engine's
checksum and runs its `version` before it replaces the live engine.

A dry run of a rollback to a release from before this change uses that
release's own play, which still checks the staged engine, so the dry run
can fail even when the previous engine is correct. A real rollback with a
verified previous engine still succeeds.
