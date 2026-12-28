## 2026-12-28 — The demonstration is reset every twelve hours

Auto-apply: yes

- A server that names a demonstration gateway (`provision_demo_gateway`) puts
  the fictional data back in every app behind it, and ends every session, at
  midnight and at midday, UTC. `deploy_demo_reset_times` sets other times, and
  `sudo vps-demo-reset` resets at once (docs/07, "The reset").
- When a scheduled reset does not succeed within about half an hour, the
  demonstration is closed until one does, and the server sends one alert.
  Neither a deploy nor a restart of the server opens it before that.
- After a deploy that changes the image of such an app, the new image writes
  the app's fictional data, and the reset replaces the container.
- The deploy engine (deployd 0.1.23) treats the services behind that gateway as
  having no data to protect, so neither their updates nor a closed
  demonstration keep a deploy or a rollback of the other apps waiting.
- The deploy refuses an app behind that gateway unless it has one service, one
  writable volume and the label `vps-scaffold.demo.prepare`, whose value is
  the argument that makes the app's image write its fictional data.
- The hourly backup leaves out the volumes of the demonstration, and the
  backup coverage check fails when a file in `backup/services/` names one.
- Nothing changes on a server without a demonstration gateway.

**Operator actions.** None, unless the server has a demonstration gateway.
There, each app behind it needs an image that can write its fictional data and
the label in its compose file, before the server moves to this release.
