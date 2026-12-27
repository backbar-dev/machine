## 2026-12-27 — Unread settings and old comments go

Auto-apply: yes

- Three settings that nothing read are gone from `ansible/group_vars/all.yml`:
  `ssh_gss_api_authentication`, `ssh_kerberos_authentication` and
  `os_security_kernel_enable_module_loading`. The server's SSH configuration
  does not change: GSSAPI and Kerberos sign-in stay off, because the hardening
  role turns them off by its own settings.
- Comments in the installed programs and units no longer carry the dates and
  names of past reviews. The programs do the same as before.

**Operator actions.** None.
