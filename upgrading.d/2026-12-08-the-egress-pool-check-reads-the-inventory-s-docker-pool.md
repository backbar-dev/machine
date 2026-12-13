## 2026-12-08 — The egress pool check reads the inventory's Docker pool

Auto-apply: yes

The route renderer refuses an `egress_subnet_pool` that overlaps the pool
Docker numbers every other network from. It checked only the default,
`10.200.0.0/16`, so a server that set its own `docker_default_address_pools`
in `ansible/inventory.yml` could still pass the check with an egress pool
inside its own Docker pool, and the deploy would then fail to create the
egress network. The renderer now reads the pools the inventory sets and
checks against those; a server that sets none is checked against the default
as before. Nothing changes on a server whose egress pool is clear of its
Docker pool.
