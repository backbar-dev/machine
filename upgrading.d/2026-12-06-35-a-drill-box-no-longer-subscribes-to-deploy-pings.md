## 2026-12-06 — A drill box no longer subscribes to deploy pings, exports logs or pings the dead-man monitor

Auto-apply: yes

During rebuild drill 2 the drill box subscribed to production's deploy topic,
because bootstrap started the deploy-trigger subscriber before any setting
could stop it, and its log export pointed at production's Object-Locked
bucket. `restore.sh --drill` now also sets `deploy_push_trigger: false`, an
empty `log_export_s3_uri` and `log_export_accept_none: true`. The
deploy-trigger, log-export and dead-man units now carry
`ConditionPathExists=!/etc/vps-scaffold/drill-box`, their scripts stop when
the marker is present, and their roles keep them off on a drill box whatever
the inventory says. `vps-conformance` and the smoke test treat all three as
off on purpose on a drill box.

**Operator actions.** None. A production server has no drill-box marker, so
the site play changes nothing there but the unit files.
