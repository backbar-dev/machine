## 2026-12-11 — Prepare Machine and Interlock repository crossings

Auto-apply: no — review the repository bridge, then run `sudo vps-host-apply --notes-done` before changing the scaffold source.

The release wrapper accepts only old Machine at `uppertoe/vps-base-template`
and new Machine at `backbar-dev/machine` during the move. The verified server
commit's `.gitmodules` selects the source; each repository has its own
freshly fetched authority refs. Root's release configuration cannot add a
third scaffold source. Existing server commit signature checks still apply.

Server CI accepts an optional `gateway_repo` naming old Interlock at
`uppertoe/vps-scaffold-auth` or new Interlock at `backbar-dev/interlock`, with
an exact `gateway_ref` from that repository. Omitting the repository keeps
the old source. Both gateway image names stay held for reviewed manual pins.

This prepares release and CI selection only. It does not implement or waive
the host layer's nonancestor handover checks. Keep instance crossings held
until the separately reviewed handover and rehearsal are complete. The dual
addresses are temporary and will be removed after every instance and gateway
has crossed.
