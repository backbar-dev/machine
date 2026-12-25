## 2026-12-24 — The deploy checks accept only the Compose settings that they know

Auto-apply: yes

The deploy checks accept only the Compose settings that they know. If an app
uses another setting, the server refuses the deploy, the version that is
running stays, and the alert names the service and the setting. The server then
refuses every later deploy as well, until the app's `docker-compose.yml` is
corrected. A check that cannot run also stops the deploy.

This applies to a server whose stack gate only warns, too. Such a server now
also refuses each privilege that it used to warn about, such as the capability
`SYS_ADMIN` or `network_mode: host`. A service that runs as root is still a
warning there. A path in a Compose file must be written without a variable,
pass no symbolic link and stay in the app's own folder. The file holds no YAML
tag, and no container may write to a file that the deploy reads, such as
`docker-compose.yml` or `.env`. A folder that a container may write to must not
hold the source of another mount.

`docs/08-security-model.md` names the privileges that `deploy_stack_exceptions`
can excuse. Apply such an exception on the server with the host play before you
push the change that needs it.

To see before an update whether an app is affected, run `python3
scripts/server-push check` with this version of Machine. If a setting is
refused, remove it from the app's `docker-compose.yml` and push again. If the
app cannot run without the setting, open an issue in Machine's repository that
names the setting and the app. `docs/04-server-repo.md`, "The Compose settings
a deploy accepts", lists the settings and what to use instead of some others.
