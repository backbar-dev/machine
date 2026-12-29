## 2026-12-30 — Monitor can explain every check, and shows containers and SSH

Auto-apply: no — read what the access rule no longer judges, described below, and run `sudo vps-host-apply --notes-done` once the new Machine version has deployed

- The weekly host audit (`notify_host_audit_enabled: true`) also checks every
  container on the server, as `audit-compose.yml` does, and runs ssh-audit against
  the server's own SSH port. It installs Ubuntu's `ssh-audit` package. The findings
  raise no alert. It takes the accepted exceptions from the server's own
  `ansible/audit-exceptions.yml`.
- The container check no longer calls a control passed when it could not look. It
  lists the control as not checked, for example for a stopped container.
- Each release now has the texts for the checks: what each one asks for, why, how
  to correct it, and how Machine meets it. The rules that Machine leaves out of the
  CIS scan are listed with the reason. A rule that Machine meets only with a
  setting says whether that setting is on for the server.
- An app in `monitor_collector_apps` can have a `purpose`, and say whether backups
  and the signed identity check apply to it (`backup`, `identity`).
- Monitor shows all of this only with `monitor_collector_publish_details: true`
  and monitor-collector 0.7.0 or later. This release installs 0.7.0.
- A container that names its user instead of giving a number is judged by the
  number that its process runs as. It no longer passes when that is root, or when
  nothing says which number the name stands for.
- User and group must be plain numbers or names, for example `10001:10001` or
  `node`. The server refuses a deploy with a sign, a leading zero or a space in
  `user:`, in warn mode as well.
- `access-widening.py` decides whether a Machine release adds access, so that a
  person has to start its host apply. It no longer judges the words in
  `cis-host.json` and `docker-host.json` in `ansible/cis/catalogue`, because these
  texts name commands such as `useradd` and nothing runs them. The exception holds
  only while each file is plain data. Every other file is judged as before.
- A server judges a release with the rule it already has, so this release waits for
  a person. Later changes to these two files do not.
- This release gives no account any new access.

**Operator actions.** Read the points about `access-widening.py`. Once the new
Machine version has deployed, run `sudo vps-host-apply --notes-done`. If another
note in the same release asks for that command too, running it once is enough.
