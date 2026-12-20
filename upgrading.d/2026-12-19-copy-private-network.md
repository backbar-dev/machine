## 2026-12-19 — Keep each copy's private network on its own internal bridge

Auto-apply: no — Review the stack gate change. After deployment, run `sudo vps-host-apply --notes-done`.

The release audit checks the private network that Machine renders for a
copy and its services. Remove any custom driver, driver options, address
pool or network name from that network and render the copy again. Copies
using Machine's generated network need no change.
