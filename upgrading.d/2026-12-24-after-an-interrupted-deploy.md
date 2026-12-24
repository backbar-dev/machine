## 2026-12-24 — After an interrupted deploy, the next run starts the live release's containers

Auto-apply: yes

Only a server with `deploy_engine: deployd` is affected. If a deploy was
interrupted once it had begun to change the server, the next automatic run
starts the live release's containers again, also while a commit is held. The
alert "Deploy interrupted and reconciled" names the commit that automatic
deploys skip, and the live release if the next run starts its containers.
Nothing needs doing on the server.
