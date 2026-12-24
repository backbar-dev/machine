## 2026-12-24 — A new server deploys with the deploy engine

Auto-apply: yes

The example inventory now sets `deploy_engine: deployd`, so a server made from it
deploys with `vps-deployd` ([docs/deploy-engine.md](docs/deploy-engine.md)). A
server that exists keeps the engine its inventory names, or the shell
wrapper when it names none. Nothing needs doing on the server.

On a new server that still waits for its DNS records or its first certificates,
the engine leaves the public check out, and `vps-dns-arrival` reports when the
sites can be reached.

Each Machine release is now made after its engine is published, so a server
can always download the engine that the release names.

The site play downloads the engine from Machine's own releases, tries again when
the connection fails, and names the version, the address and the reason if it
cannot download the engine. An inventory that sets `deploy_engine_release_urls`
needs one address there; the play uses the first.
