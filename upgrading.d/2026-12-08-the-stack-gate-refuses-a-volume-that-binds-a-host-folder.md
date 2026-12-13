## 2026-12-08 — The stack gate refuses a named volume that binds a host folder

Auto-apply: yes

A named volume declared with the local driver and `driver_opts` of
`type: none`, `o: bind` and a `device:` path is a host bind mount in
disguise. The stack gate and the compose audit now refuse such a volume
unless its device lies inside the app's own `apps/<app>/` folder, as they
already do for an ordinary bind mount. Monitor's evidence exception does
not extend to it. An app that declares one must move the device inside its
folder or use an ordinary named volume.
