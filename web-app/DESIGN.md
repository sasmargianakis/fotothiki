# Private web app

The owner browser authenticates with the private app. Only the server opens storage.
Use the same Python catalogue, ViewerReader, ViewerCache and mobile editor/tag code as
Android. Each request resolves paths from the catalogue. Browser input never becomes a
local path or a raw storage command. Keep one serial writer. No desktop sync planner.
Writes are limited to settings, immutable derivatives and a dedicated change log.
Desktop can request a share with a separate scoped credential. It cannot browse or edit.
Only the private server sends rendered JPEGs to the public gallery API. Public guests
never receive storage keys or private URLs. Preserve gallery-server/API.md.

The hosting panel in use accepts image, relative data mounts and environment settings. Its ComposeFile
allowlist excludes build, privileged mode and host networking. Build elsewhere.
A lab run cannot prove production readiness. Before live use record completed initial
sync, stable everyday desktop sync, recovery after interruption and a restore drill.

## Interface map

- Login uses a centred narrow form, password and optional authenticator code.
- Desktop and iPad have a persistent left rail (Folders, People, Tags, Shared, Account),
  a breadcrumb header, filename filter, sort and a responsive thumbnail grid.
- Phone collapses the rail into a horizontally scrolling tab bar. Single photo opens
  against charcoal, with navigation arrows and swipe. Keep actions reachable by touch.
- Editor uses a preview canvas and labelled controls beside it or below on narrow screens.
  Preserve unsaved adjustments until save or explicit cancellation.
- Shared lists title, expiry and counters with copy, renew and revoke actions.
- Desktop Share keeps the local route as default. Offer Web server for configured hosts.
