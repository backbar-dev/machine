## 2026-12-24 — ntfy can update without a person

Auto-apply: yes

This applies only to a server with `deploy_engine: deployd`. The engine now also
tries the update of an app that Caddy has no route to, if the app's image has a
health check or its Compose file sets one. Until now such an update waited for a
person.

Theatre's ntfy waited for two more reasons: its `apps/ntfy/deploy.sh`, and an
init that used ntfy's own image. To let ntfy update by itself, first check that
`NTFY_AUTH_USERS` and `NTFY_AUTH_TOKENS` are both set in
`secrets/apps/ntfy/.env.sops`. If one of them is not set, run
`bash scripts/setup.sh ntfy-password`, because nothing else makes ntfy's admin
user once `apps/ntfy/deploy.sh` is gone. Then take these files from Theatre in
one commit, and run `sudo vps-deploy` once:

- `apps/ntfy/docker-compose.yml`, whose init is now `ntfy--init` with an image of
  its own. Keep your own changes to the `ntfy` service.
- `apps/ntfy/test-update.sh`, `apps/ntfy/README.md` and `apps/ntfy/.env.example`.
- Remove `apps/ntfy/deploy.sh`.

That one deploy waits for a person, because the init is a new service on data
that exists. The engine takes a snapshot of ntfy's volumes first. If the deploy
fails, it does not go back by itself.

ntfy keeps its accounts and tokens, including a `deploy-trigger` account that
`deploy.sh` made. If ntfy's volumes are ever lost and not restored, that account
is made again only if ntfy's settings declare it. `bash scripts/setup.sh
deploy-trigger` does that, and keeps the topic and token that
`secrets/host/vars.env.sops` holds. Follow the three steps that the command
prints.

A token that `deploy.sh` made with `ntfy token add` works until someone removes
it, also after the account is declared. Once GitHub and the server both use the
declared token, list the account's tokens on the server. ntfy marks a declared token with
"(server config)". Remove each of the others:

```bash
sudo docker exec deploy-ntfy-1 ntfy token list deploy-trigger
sudo docker exec deploy-ntfy-1 ntfy token remove deploy-trigger <token>
```

The function that sends SES bounces and complaints to ntfy now fails when ntfy
does not accept an alert, so that AWS runs it again. Run
`python3 scripts/aws-ses-setup.py` again with the same arguments to install it.
