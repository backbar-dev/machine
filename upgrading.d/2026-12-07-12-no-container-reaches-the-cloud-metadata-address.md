## 2026-12-07 — No container reaches the cloud metadata address

Auto-apply: no — the access guard does not see the Docker chains, so a broken rule there would not trigger a revert. Apply it from a laptop with a second SSH session open

The Docker-aware firewall chain (`VPS-SCAFFOLD-DOCKER-USER`) now drops
traffic from every container bridge to `169.254.0.0/16`, and over IPv6 to
`fe80::/10` and `fd00:ec2::254`, ahead of the outbound port allowlist. Before
this, any container could reach a cloud metadata service on port 80. One budget provider
serves none, so nothing changes for a running app there; on a cloud host, an
app that read the metadata service would stop working, and none of the
scaffold's apps does. The guard does not see the Docker chains, so apply it from a laptop with a
second SSH session open. Afterwards `sudo iptables -S VPS-SCAFFOLD-DOCKER-USER` lists the new DROP
lines before the port rules, and the live-state checks pass (docs/08, "Host
firewall").

**Update, 2026-12-08.** This stays with a person until the guard can see the Docker chains (docs/12 lists what the guard does not see).
