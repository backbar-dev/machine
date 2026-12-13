## 2026-12-07 — The dead-man heartbeat through CloudWatch

Auto-apply: yes

The recommended dead-man's switch is now a CloudWatch alarm in the
organisation's AWS account, which posts to an ntfy.sh topic through SNS
(docs/03, Step 10). Healthchecks.io is no longer recommended, because it
closes an account that nobody has signed in to for a year. A self-hosted
Gatus or Uptime Kuma still works through `notify_deadman_url`, as before.

`scripts/heartbeat-setup.py setup --server NAME` deploys
`cloudformation/heartbeat.yaml` (an IAM user that can put the heartbeat
metric and nothing else, an SNS topic that only CloudWatch in the account may
publish to, the ntfy.sh subscription and the alarm), writes the user's access
key into `secrets/host/vars.env.sops`, confirms the subscription with
`--authenticate-on-unsubscribe`, and proves the path with a test alarm whose
arrival it records in `commissioning/evidence/heartbeat.json`. The ntfy.sh
topic URL is kept only in `secrets/recovery.sops`, as `HEARTBEAT_NTFY_URL`.
`heartbeat-setup.py qr` shows the topic for the ntfy app.

On the server, the notify role installs `vps-heartbeat` with
`vps-heartbeat.timer` (every five minutes). The script signs one
`PutMetricData` call with the Python standard library, and it runs as a
dynamic user that receives the key through `LoadCredential=`, never as root.
The timer runs only when `notify_heartbeat_cloudwatch` is true, and never on
a drill box. With it on, `notify_deadman_url` may be empty: the role's
dead-man requirement, `check-inventory.sh`, `setup.sh` and `provision.sh`
all accept the heartbeat in its place. `restore.sh --drill` sets
`notify_heartbeat_cloudwatch=false` on the drill branch.

The ntfy.sh templates were tested on 7 December 2026 by posting a sample
CloudWatch alarm, a recovery and an SNS confirmation request straight to an
ntfy.sh topic with `Content-Type: text/plain; charset=UTF-8`, as SNS sends
them. Each came back with the expected title, message and priority. The
path through SNS itself has not yet been tested with a real AWS account.

**Operator actions.** None for a server that keeps its current monitor: the
heartbeat is off until `notify_heartbeat_cloudwatch` is set, and the scaffold
bump writes `scripts/heartbeat-setup.py` through
`check-server-files.sh --fix`. To move a server to the CloudWatch heartbeat,
run `heartbeat-setup.py setup` after `aws login`, set
`notify_heartbeat_cloudwatch: true` in the inventory, commit the secrets and
the evidence, and push. Keep the old monitor until the alarm's recovery
message has arrived, then remove `notify_deadman_url` and close the old
monitor's account.
