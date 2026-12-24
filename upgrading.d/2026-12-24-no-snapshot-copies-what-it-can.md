## 2026-12-24 — A deploy with --no-snapshot still copies what it can

Auto-apply: yes

Only a server with `deploy_engine: deployd` is affected. When a person deploys
an update with `sudo vps-deploy --no-snapshot=<commit>:<service>`, the engine
still copies each of the service's volumes that it can. If there is too little
space, it leaves out the largest volume first. The deploy's output and the
snapshot name what has no copy. Nothing needs doing on the server.
