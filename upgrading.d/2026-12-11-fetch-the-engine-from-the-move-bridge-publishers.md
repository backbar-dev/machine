## 2026-12-11 — Fetch the engine from the move bridge publishers

Auto-apply: no — review the engine download change, then run `sudo vps-host-apply --notes-done`.

The deploy engine's release sources are now the ordered two-element
`deploy_engine_release_urls` list: new Machine at `backbar-dev/machine`,
then old Machine at `uppertoe/vps-base-template` as a single fallback.
Each attempt uses the same committed `deployd/SHA256SUMS` value. The staged
hash and version checks still run before installation, and a matching
installed engine still needs no download. `deploy_engine_binary_src`
continues to select a controller-supplied binary instead.

The old scalar `deploy_engine_release_url` is no longer read; an inventory
that customized it must review its two source values before this play.
The old publisher is temporary and will be removed after every instance
has crossed. This change does not authorize a repository crossing or replace
the separately reviewed host handover.
