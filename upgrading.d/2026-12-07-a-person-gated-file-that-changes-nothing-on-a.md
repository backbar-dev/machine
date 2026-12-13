## 2026-12-07 — A person-gated file that changes nothing on a server no longer waits for a person

Auto-apply: yes

When the only reason `vps-host-apply` would ask for a person is a changed
file on `ansible/host-apply-needs-person.tsv`, it now runs the check run
verbosely and reads it with `scripts/host/gated-changes.py`. If no task in
the roles those files belong to would change on this server, and none was
skipped for a reason other than a false condition, the server applies the
change in its window without a person. Otherwise it sends one "Host play
needs you" alert naming the tasks, and remembers the decision for that
scaffold. An `Auto-apply: no` note, an inventory change and every other
reason still need a person as before. Until the site play's read-only probes
run in check mode, a check run can leave gated tasks unjudged, and those
changes still wait for a person.
