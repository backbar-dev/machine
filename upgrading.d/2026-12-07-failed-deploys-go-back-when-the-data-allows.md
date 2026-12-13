## 2026-12-07 — A failed deploy goes back when its data allows, and is held when it does not

Auto-apply: yes

On the release tree, a deploy whose acceptance probes fail used to stay live
whenever it had changed an image, without being held. Now the server repo's
declaration on each service decides (`vps-scaffold.deploy.migration`,
docs/04 "Whether a failed deploy can go back"):

- When no app hook changed and every service whose image changed declares
  `none` or `compatible`, the deploy rolls back: the previous image, still
  on the host, serves again, the commit is held, and one alert says so.
- When a service declares `incompatible`, or declares nothing, or a hook
  changed, going back could damage data. The deploy stays live, the commit
  is held so that automatic deploys do not apply it again, and the alert
  names the service and the reason. For a missing declaration, the alert
  says how to declare one.

**Operator actions.** None. No server declares the label yet, so until
apps declare it, a failing image change stays live as before, and is now
also held. To let an app's failed deploys go back by themselves, declare
`compatible` when each release keeps its data readable by the release
before it, or `none` when the app keeps no data.
