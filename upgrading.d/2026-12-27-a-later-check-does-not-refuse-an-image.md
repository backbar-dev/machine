## 2026-12-27 — A later check does not refuse a published image

Auto-apply: yes

- **This loosens a gate.** The image provenance check in a server's CI refused
  an image if any check had ever failed on the commit it was built from. A
  failure in a run started by schedule or by hand is now only a warning that
  names the check, so the image can still be merged and deployed. Read these
  warnings: a weekly vulnerability check may be the one that failed.
- The warning applies only if the image names the run that built it, and that
  run passed. `docker/build-push-action` records the run by default. If the
  image names no run, a later run that failed or has not finished refuses it.
- Every run that the push to `main` started must have finished with success. A
  run that is skipped, still going or waiting for an approval refuses the
  image. When the run has finished, run the server's CI again.
- Runs of the event `pull_request` are ignored, unless the image names one.
- The check also refuses an image whose revision label is not a full commit
  SHA, an answer from GitHub that is not complete, and a source repository that
  has a tag called `main`.

**Operator actions.** None.
