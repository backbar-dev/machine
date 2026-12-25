## 2026-12-25 — A silent connection or a restart no longer stops automatic deploys

Auto-apply: yes

A fetch from the server repository had no time limit, so a connection that
went silent held `auto-deploy` and every later deploy, without an alert. Each
network step of git now has a hard limit and one retry. When a repository
still cannot be read, nothing changes, the journal says so, the next poll tries
again, and one alert goes out after about thirty minutes. `sudo vps-release
status` is new and shows when each repository last answered.

A restart during a deploy could mark a good commit as failed, and the alert
for it could get lost. A run that was ended by a signal, a restart or a power
cut now says nothing about the commit, and the next poll takes it again. After
three such runs the server holds the commit back, with an alert. A failure whose
alert did not go out is alerted by the next poll.

A restart of the server now waits up to 20 minutes for a running deploy
(`deploy_restart_delay_sec`). For this the play adds
`/etc/systemd/logind.conf.d/vps-deploy-restart-delay.conf`.

A server whose deploy hangs now does not end that run by itself. Stop the run
with `sudo systemctl stop auto-deploy.service`, then deploy with
`sudo vps-deploy`.

The change takes effect when the host layer is applied, not at the deploy that
brings the new scaffold.
