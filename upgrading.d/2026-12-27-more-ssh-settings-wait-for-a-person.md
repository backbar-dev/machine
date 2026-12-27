## 2026-12-27 — More SSH settings wait for a person

Auto-apply: no — read the list of SSH settings below, and run `sudo vps-host-apply --notes-done` once the new Machine version has deployed

- `access-widening.py` decides whether a Machine release adds access, so that a
  person has to start its host apply. It did not know several settings that the
  SSH hardening role reads. It now also knows:
  - how a person may sign in: `ssh_server_password_login`,
    `ssh_challengeresponseauthentication`, `ssh_pubkey_authentication`,
    `sshd_authenticationmethods`, `ssh_use_pam`, `ssh_gssapi_support` and
    `ssh_gssapi_delegation`;
  - the rules for one user, group, address or port: `ssh_server_match_user`,
    `ssh_server_match_group`, `ssh_server_match_address` and
    `ssh_server_match_local_port`;
  - where SSH listens and forwards: `ssh_listen_to`, `ssh_server_ports` and
    `ssh_gateway_ports`;
  - the remaining safeguards: `ssh_server_revoked_keys`,
    `ssh_server_permit_environment_vars`, `sshd_strict_modes`,
    `ssh_hardening_enabled`, `ssh_server_hardening`, `ssh_server_config_file`
    and `os_security_users_allow`.
- The rule now also reads the settings in a variables file in `group_vars/`,
  `host_vars/`, `defaults/` or `vars/` that has no extension or ends in `.json`,
  and those that a task sets in the short form `set_fact: name=value`.
- Machine sets none of these, so each keeps the hardening role's own value.
- A change to this rule always waits for a person, so this release does too.

**Operator actions.** Read the list. Once the new Machine version has deployed,
run `sudo vps-host-apply --notes-done`. Your server's SSH settings do not change.
