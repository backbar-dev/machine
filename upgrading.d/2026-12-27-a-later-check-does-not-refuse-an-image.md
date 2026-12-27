## 2026-12-27 — A later check does not refuse a published image

Auto-apply: yes

- The image provenance check in a server's CI judges an image by the workflow
  runs that the push of its commit to `main` started. Until now it refused the
  image if any check had failed on that commit at any time, so a weekly check
  or a run started by hand could stop the updates of every server with that
  image. Such a failure is now a warning that names the check.
- A later run that built the image, such as a weekly rebuild, must also have
  finished and passed.
- A job that publishes the image must have passed in the push to `main`. The
  check knows the job by its name, which must have the word `publish` or `push`,
  or be `image`. An image whose publishing job has another name is refused.
- A run of that push that has not finished is now a refusal, where it was
  ignored. Run the server's CI again when the run has finished.

**Operator actions.** None.
