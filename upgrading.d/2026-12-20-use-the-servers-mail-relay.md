## 2026-12-20 — Review the server's mail relay

Auto-apply: no — Check the server's mail relay and affected copies before deployment. After deployment, run `sudo vps-host-apply --notes-done`.

Check the server host in `ansible/inventory.yml`. If `mail_relay` is
absent, existing copies keep their settings. To use the server relay,
set the relay's DNS name and port, for example `smtp.example.org:587`.
Port 465 needs separate firewall approval.

Review the email grants in `backbar-decisions.yaml` and render the
affected copies and Caddy routes together. The relay supplies the host
and port to each granted app and its workers that use the same image.
It grants no app access on its own. Keep the account and `MAIL_FROM`
settings with each copy.
