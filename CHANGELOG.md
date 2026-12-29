# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]
### Fixed
- The local certificate is valid for six days instead of 12 hours. After a renewal, a browser could show a date error for a moment. Only `deploy/Caddyfile` changes: `git pull`, then `docker compose up -d --force-recreate caddy`. The root certificate on your devices stays the same.

## [2.1.3] - 2026-12-27
### Changed
- Updated dependencies: FastAPI 0.168.4, webauthn 3.1.0 (stricter checks when a passkey is added) and qrcode 8.3.1. No change in how Labsight works.

## [2.1.2] - 2026-12-24
### Security
- The website check states its minimum of TLS 1.2 itself instead of relying on Python's default.
- The machine API answers with fixed error texts when Proxmox or UniFi fails, and passkey sign-in no longer passes on an internal message. The detail is in Labsight's log. The old texts were short and held no secrets; this closes four CodeQL alerts.

## [2.1.1] - 2026-12-24
### Fixed
- **Shared storage shows its whole past.** Every Proxmox node keeps its own record of a shared storage, and Labsight read only the first node's, so the chart could start months late. It now asks every node that is up, uses the longest record and fills gaps (a node that was rebooting) from the others. One node that doesn't answer no longer empties the chart.

## [2.1.0] - 2026-12-22
### Added
- **Any UPS that NUT can read** (Network UPS Tools), next to the UniFi ones: card, Overview tile, search, charts, Power layer and machine API. Set up with a small `nut:` block in `config.yaml`. Read-only: Labsight only asks for the values, needs no login and can't switch anything off.
- **Alerts for NUT units**: on battery (critical at 15 minutes or 25 % left, or when the UPS itself says low), battery needs replacing, overloaded, in bypass, output switched off. A UPS that can't be read is a warning.
- Values a UPS doesn't report are shown as "not reported", not as zero.

### Changed
- With more than one UPS, the Overview tiles show their names.

## [2.0.2] - 2026-12-22
### Added
- **Storage history from before Labsight.** Storage charts now start with what Proxmox remembers (up to a year) and continue with Labsight's own samples. The same read-only token is enough. Also in the machine API, so labsight-mcp gets it without an update.
- A chart button on the storage cards of the Proxmox page.

### Fixed
- A Proxmox console window that lost its connection no longer raises a "task failed" alert. Failed backups, migrations and every other task still do.

## [2.0.1] - 2026-12-22
### Fixed
- **Topology follows the theme.** The page stayed dark in light mode; it now has a light version, and switching the theme redraws the map at once. The hardware drawings look the same in both.
- History charts redraw in the right colours when you switch theme, instead of at the next refresh.

### Changed
- Releases build the image once. Creating a release on GitHub made both a tag and a "release published" event, and each started a build of the same commit; only the tag starts one now.
- CI no longer runs again on version tags: the commit was already tested on its branch and on `main`.

## [2.0.0] - 2026-12-21
### Added
- **History and charts.** A new History page and a chart button on node cards, the VMs table, the UPS card and the Disks table. Ranges from 1 hour to 2 years; up to 12 series on one page, one chart per unit.
  - Node and guest CPU, memory, load, network and disk I/O come from Proxmox's own RRD, so they go back further than Labsight.
  - Everything else is recorded every minute into `history.db` in `dash_data`: storage, datastore and NAS pool use, disk temperatures and wear, UPS battery, runtime, load and input voltage, service and website response times, UniFi clients, running containers and guests, and alert counts.
  - Retention: every sample for 7 days, 5-minute averages (min/max) for 90 days, hourly for 2 years, capped at 500 MB. Nightly consistent copy to `history-backup.db` and VACUUM. A damaged file is moved aside.
  - An events timeline on the page and as markers on every chart: alerts, backups, migrations, power, updates and UniFi network events (drops, restarts, upgrades). Protect alerts are a separate "security" kind.
  - Machine API: `GET /api/v1/history/metrics`, `/api/v1/history` and `/api/v1/events`, names only. Security events need `api.include_security`, network events `api.network_events`.
  - Demo mode seeds 30 days of history.
  - Charts use [uPlot](https://github.com/leeoniya/uPlot) 1.6.32 (MIT), vendored, so the CSP stays the same.
- `portainer[].expected_hidden`: containers the Portainer user isn't meant to see no longer get a note on the Topology page.

### Changed
- Releases: pushing a version tag (`v1.2.3`) builds the image and then creates the GitHub release from that version's CHANGELOG section. A tag with a hyphen (`v1.2.3-rc1`) is a prerelease and doesn't move `latest`. Publishing a release by hand still works.
- CI runs on every branch push, so changes are tested before they are merged; merged branches are deleted automatically.

## [1.24.0] - 2026-12-21
### Added
- **Topology says what it can't see.** Compute notes when Portainer counts more containers than its user has access to (the machine API gets a `hidden` count per Docker host). Network notes running guests that UniFi doesn't list as clients, which explains a node with fewer clients than guests.
- Storage layer: the NAS shows its SSD cache drives.

### Changed
- A guest without a backup in PBS now says "not in PBS" instead of "none found": it may well be backed up by another job.

### Fixed
- `GET /api/v1/topology`: storage pools with the same name on every node now carry the node's name ("tank (node1)"), so replication links and guest disks can be told apart.
- A storage could show two different percentages, because one was rounded twice.

## [1.23.0] - 2026-12-21
### Added
- `GET /api/v1/topology?layer=network|compute|storage|power` on the read-only machine API, for labsight-mcp 0.7.0's `topology` tool: names, links, ports, speeds and states. No addresses; phones, cameras and other clients are only a count per switch or access point. Same token, allowlist and Caddy block as the other `/api/v1` endpoints.

### Changed
- Power layer: the badge next to Mains now says "Not on a UPS" when `topology.power` is set. It lists devices that aren't on any UPS you named.

## [1.22.0] - 2026-12-21
### Added
- **Topology: Power layer.** Mains → UPS → what is plugged into it → what that feeds over PoE, with battery, runtime, load and watts. UniFi outlets named like a device are matched by themselves; `topology.power` in `config.yaml` covers the rest, including a UPS Labsight can't read.
- **Hide a link warning** on the Network layer: click the link → "Hide this warning". The link turns grey, and the warning comes back by itself when the link's speed or state changes.
- **Reminders**: `reminders:` in `config.yaml` lists dates to remember (tokens, keys, licences). They show on the Alerts page and raise a warning, with a phone message, 30 days before.
- **Alert for guests that have never been backed up** to PBS. The backup server itself is recognised and left out; `pbs.skip_guests` leaves out others.

## [1.21.1] - 2026-12-21
### Added
- `pbs.quota_gb` (optional): the quota of the NAS share a datastore lives on. PBS only sees the whole pool there, so Labsight now compares the size of the backups, as measured by the last garbage collection, with your quota. This applies to the Backups and UniFi Drive pages, Topology, the 85% alert and the API.
### Changed
- **Topology**: the memory meter of VMs has one calm colour. Proxmox counts a VM's file cache as used memory, so amber and red were false alarms.

## [1.21.0] - 2026-12-21
### Added
- **Topology has three layers**, with tabs in the window's title bar: Network, Compute and Storage. Your choice is remembered.
- **Compute**: cluster → Proxmox nodes → VMs and containers (CT), with live CPU and memory meters, and Docker containers grouped per compose stack. Guest details show HA state, replication targets and the last backup. A stack with stopped containers is marked.
- **Storage**: NAS → Proxmox storage, backup server and guests that mount shares; Proxmox nodes → local storage → guest disks. Replication is drawn between the nodes, with the oldest sync, and turns red when a job fails.
- `topology.nas_mounts` (optional): which guest mounts which NAS shares. No API knows this.
- `guest:` on a Portainer entry (optional): only needed when Labsight can't tell which guest it runs on.

### Notes
- No new credentials. Two more read-only Proxmox calls, at most every 5 minutes: each guest's config and the storage list. The configs are reduced on the server to MAC addresses and disks; nothing else from them is kept.

## [1.20.0] - 2026-12-21
### Changed
- **Topology has a modern-retro look**: a terminal window with rack hardware in it, dark in both themes. Switches and gateways are drawn as faceplates with their real ports, lit green when up and red when blocked by spanning tree. Servers, access points, the NAS, the UPS and PCs have their own drawings.
- Cables are terminal green; networks and device types keep their own colours in a retro palette. Problems are listed as `[WARN]` and `[FAIL]` lines.
- JetBrains Mono (SIL Open Font License) is included and served by Labsight for this page.

## [1.19.1] - 2026-12-21
### Fixed
- **Topology**: a NAS or PC whose two links have slightly different names in UniFi (spaces in one, dashes in the other) is now one machine with two cables instead of two machines.
- **Topology**: long device names no longer run into the client badges below them, and the model is left out when the name already contains it.

## [1.19.0] - 2026-12-21
### Added
- **Topology page** (Infrastructure → Topology): the network as a tree with the gateway on top. Every link shows the port numbers at both ends, its speed and PoE draw. Links blocked by spanning tree are red and dashed, links slower than both ports can do are amber, and both are listed above the map.
- Each device type has its own shape and colour, with a ring for its health. Clients are collapsed into one badge per access point and Wi-Fi network, or per switch port; click one to open the list. Proxmox nodes, the NAS, the backup server and PCs are found among the wired clients and drawn as machines.
- Click a network to fade everything else, search for a device or client, and click anything for its details and port table (a bottom sheet on phones). The map refreshes in place and keeps your zoom and position.
- `unifi.topology.endpoints` (optional): draw more wired clients as machines, by name or IP.
- `GET /api/topology`: read-only, signed-in sessions only. It isn't part of the token API (`/api/v1`).

### Notes
- No new credentials. The page needs one more UniFi call (`stat/sta`) with the same API key; the raw answer is reduced to a few fields on the server.
- Cytoscape.js 3.35.1 and dagre 3.1.5 (both MIT) are included in the image and served by Labsight. The Content-Security-Policy is unchanged.

## [1.18.0] - 2026-12-20
### Added
- **Diagnostic detail in the machine API** (for labsight-mcp 0.6.0): the summary now carries the Proxmox HA manager (quorum, master, fencing, each node's LRM, every resource and the HA rules), every replication job (minutes since the last sync, duration, next run, schedule, rate, fail count, last error) and the tasks of the last 24 hours with their UPID.
- `GET /api/v1/task-log`: the status and last lines of one Proxmox task by UPID (validated; the node must be one Labsight knows). Same token, IP allowlist and Caddy block as the summary.
- `GET /api/v1/network-events`: the UniFi Network system log (client connects, drops and roams with SSID, access point and signal; wired port changes; admin access), rendered from names only. **Off unless `api.network_events: true`**, because Wi-Fi drops include cameras and doorbells.

### Security
- Free text from other systems (task logs, events, replication errors, task status) has IP addresses, MAC addresses and URLs replaced before it leaves the API (`app/redact.py`).

## [1.17.5] - 2026-12-19
### Fixed
- **MCP page layout**: the tiles and the chart row no longer touch, and **Calls per day** always shows all 14 days (days without calls as flat stubs). labsight-mcp only reports days that had calls, so a fresh server showed a single bar squeezed into the left of the chart.

## [1.17.4] - 2026-12-19
### Changed
- **Dependencies updated** (Dependabot #15): FastAPI 0.168.1, uvicorn 0.58.0, pyotp 2.12.5, markdown-it-py 4.4.0, PyYAML 6.0.5, qrcode 8.3; ruff 0.17.7 (dev only). No feature changes and no new settings.

## [1.17.3] - 2026-12-18
### Fixed
- **Phone menu bar**: Alerts, Disks and Updates now look like the other icons on small screens. They show their colour and a small count badge in the corner instead of a tall outlined box, and only the page you're on gets highlighted. The menu bar also keeps one fixed height, so it no longer stretches in the installed iPhone app. On desktop nothing changes.

## [1.17.2] - 2026-12-17
### Changed
- **The home-screen app icon matches the look**: Auto gives the light (Aurora) icon in the light theme and the dark (Midnight) icon in the dark theme, and every logo colour in the profile has its own icon. The page points the phone at the matching icon, so adding Labsight to the home screen saves that one. Phones keep the icon they were added with: to change it, remove the icon and add it again (Profile shows the hint).
- The browser bar colour follows Labsight's own theme switch instead of the system setting.
- Icons are pre-rendered by `tools/make_icons.py` (32 PNGs); the manifest is generated per icon and theme.

## [1.17.1] - 2026-12-17
### Added
- **Separate idle limit for the installed app:** `DASH_APP_IDLE_MINUTES` (default 15) applies when you sign in from the home-screen app, with a password or a passkey; browsers keep `DASH_IDLE_MINUTES`. It can only shorten the limit, so claiming to be the app never keeps a session alive longer.

## [1.17.0] - 2026-12-17
### Added
- **Passkey sign-in** (Face ID, Touch ID, Windows Hello, 1Password, security keys). Add, list and remove passkeys in **Profile → Manage**; the login page gets **Sign in with a passkey**. User verification is required, challenges work once, and only public keys are stored (`/data/passkeys.json`). Adding needs the password plus a 2FA code when 2FA is on; removing needs the password. Both send a security notification. Password, 2FA and recovery codes stay as the fallback.
- **Local name `DASH_NAME`** (e.g. `labsight.home.arpa`): Caddy serves it next to the IP with a certificate from the same local CA. Passkeys need it, because they can't be tied to an IP address. On the IP, the login page links to the name.
- **Install as an app:** web app manifest, home-screen icons (including a maskable one for Android) and Apple meta tags, so Labsight opens full screen from the home screen on iPhone, Android and desktop. Safe-area padding for the iPhone notch and home bar. No service worker and no offline cache.
- **Update notifications** (`notify.updates: true`): one batched ntfy message when new updates appear on the Updates page. Seeded silently on first run and remembered across restarts (`updates-seen.json`).

### Changed
- A wrong password in the security window no longer signs you out of the page.

## [1.16.1] - 2026-12-15
### Added
- **Sign out** button at the bottom of the profile panel (until now only the small icon next to the avatar signed you out).

## [1.16.0] - 2026-12-15
### Added
- **Two-factor sign-in from the profile panel** (Profile → Manage): scan a QR code with any authenticator app, confirm one code, done. No command line or `.env` editing.
- **10 one-time recovery codes** (`XXXX-XXXX-XXXX`), shown once with Copy and Download. Stored only as argon2 hashes. The login page has "Use a recovery code instead"; using one is logged and sent as a notification with how many are left. Make new codes any time.
- Changing or turning off 2FA needs the password plus a current code or a recovery code; wrong attempts count towards the login lock-out. Security events (2FA on/off, new codes, recovery code used) are always sent to the notification channel.

### Changed
- Authenticator codes can't be reused (replay protection), and a wrong password no longer gets as far as checking the code, so it can't burn a recovery code.
- `DASH_TOTP_SECRET` still works and takes precedence; the profile then shows it as set in `.env`.

## [1.15.0] - 2026-12-15
### Added
- **Display size** in the profile panel: Comfortable (100%), **Compact (90%, new default)** and Dense (80%). Saved per device in the browser (a phone and a 4K screen want different things), applied before the first paint, previewed live and undone if you close the panel without saving. Phones (under 720px) always use 100%.

### Changed
- **Full width on any screen:** the content area no longer stops at 1560px, so cards, tiles and service rows fill wide and ultrawide monitors (e.g. all 11 Overview tiles in one row at 2560px).
- Full-height layouts (sidebar, page, notes editor, login) are corrected for the display size, so there is no empty band at the bottom.

## [1.14.2] - 2026-12-14
### Fixed
- UniFi: 1.14.1 used the device *list* record as a stand-in for the missing details, but there `interfaces` is a list of names (`["ports", "radios"]`), not objects, which raised `AttributeError`. Ports/radios are now read only from real detail/statistics records, and non-dict `interfaces` are ignored everywhere. Devices without an id show name, IP, state and firmware.

## [1.14.1] - 2026-12-14
### Fixed
- UniFi: one device record without an `id` no longer takes down the whole UniFi source (`unexpected KeyError`). Seen after changing devices' IP/DNS settings: UniFi Network listed 4 of 8 devices without an id. Those devices are now shown from the list data (name, IP, state, firmware); only their live statistics are missing until UniFi returns the id again. A warning names the affected devices in the log.

## [1.14.0] - 2026-12-14

### Added
- **UPS card** for UniFi UPS units (e.g. UPS 2U) on the UniFi Network page (new **Power** section) and a UPS tile on the Overview: battery %, runtime at the current load, load against the power budget, input/output voltage, power factor, charging, last battery self-test, the safe-shutdown point, "power back on" (outlet cycling when mains returns) and every outlet, battery-backed or surge-only, on or off. No new credentials: it uses the same UniFi API key, reading the classic `stat/device` call.
- **UPS alerts**: on battery (warning; critical when the runtime nears the shutdown point + 5 min, or the battery is at 25% or less), battery fault, battery pack not ready, load at 80% or more, battery self-test overdue (info).
- UPS units and their outlets in search, and a `power` block in `/api/v1/summary`.

### Changed
- Search ranks whole-word and word-start matches first ("ups" finds the UPS before "Backups" or "Upstairs").

## [1.13.0] - 2026-12-14

### Added
- **Search** in the top bar (press `/` or Ctrl/⌘+K): finds nodes, VMs and containers, UniFi devices, clients and networks, Protect devices, UNAS drives and pools, Proxmox disks, backups and snapshots, pending updates, Home Assistant entities, repos, sites, services, alerts and pages, plus the text of your notes. Arrow keys and Enter pick a result; Labsight opens the page, filters it where it has a filter box, and highlights the match. Runs in the browser on already-loaded data; notes use the existing `/api/notes?q=`.

### Changed
- **UniFi Drive page** now shows the UNAS pool (RAID, SSD cache, scrub) and every drive bay and cache slot, the same as the Disks page, above the share and datastore usage.

## [1.12.1] - 2026-12-13

### Changed
- Dependencies: FastAPI 0.166.0, uvicorn 0.56.0.
- Release workflow: docker/setup-qemu-action v4, docker/login-action v4, docker/metadata-action v6, actions/attest-build-provenance v4 (Node 24 runtime; no change to the image or its tags).

## [1.12.0] - 2026-12-12

### Added
- **Configurable alert limits that must last** (`thresholds:` in `config.yaml`): CPU and memory alerts for nodes, VMs and containers fire only after the limit has been exceeded for `for_minutes` (defaults: nodes 90% / 10 min, VMs CPU 95% / 15 min, containers 95% / 15 min, storage 85%), with overrides per node name, guest name or VMID. VM memory is off by default because VMs count page cache as used. The limits in force are shown under the Nodes and Guests tables. New: VM/container CPU alerts and container memory alerts.
- **Per-guest disk and network rates** on the VMs page (read/write and in/out per second, from Proxmox's counters; the first value appears after one refresh), plus CPU, memory and rates per guest in `/api/v1/summary`.
- **Snapshots** section on the Backups page: every Proxmox snapshot with age, RAM state and description; a warning when one is older than `proxmox.snapshot_max_age_days` (default 14; `0` lists only, `false` turns it off). `snapshots` in `/api/v1/summary`.
- **Failure causes**: for failed backup and shutdown tasks Labsight reads the Proxmox task log and names the cause ("stale NFS file handle on the backup storage", "backup storage is full", "backup server not reachable", ...). Overdue-backup alerts repeat it ("last backup job failed: ...").

### Changed
- Node memory alerts now wait for the limit to last (10 min by default) instead of firing on the first sample; storage alerts use `thresholds.storage`. The Backups page uses `pbs.max_backup_age_hours` for "overdue" instead of a fixed 26 h.

## [1.11.1] - 2026-12-11

### Changed
- Disks page: power-on time reads at a glance: hours and days under a year ("4,557 h · 189 d"), years and days after ("1.2 y · 438 d"); hover for exact hours. Newer disks no longer show "0.0 y".

## [1.11.0] - 2026-12-11

### Added
- **UniFi Drive (UNAS) disk health** on the Disks page: pool status, RAID level and how many drive failures it survives, SSD cache, last data scrub, capacity, and every drive bay and cache slot (health, life used for SSDs, temperature, power-on time, bad sectors, UniFi's own risk reasons). Uses an API key created on the UNAS console (`unas:` in `config.yaml`, key as `UNAS_API_KEY` in `.env`). UniFi Drive has no official API yet, so this reads the endpoint its own web UI uses, read-only; if an update changes it, the page says "can't read UniFi Drive" instead of showing wrong data. Serial numbers and internal IDs are dropped in the connector.
- UNAS alerts: pool not fully operational, RAID redundancy at zero, a drive not optimal or at risk, uncorrectable sectors (critical); redundancy below expected (rebuilding), bad sectors, SSD cache problem, failed scrub, SSD life at 30% or less, hot drives (HDD 50 °C / SSD 70 °C, configurable) (warning). They colour the Disks entry like the Proxmox disk alerts.
- `unas` in `/api/v1/summary`.

## [1.10.0] - 2026-12-11

### Added
- **Disks** page with its own entry at the bottom of the sidebar, next to Alerts and Updates. The entry turns amber or red when a disk has a warning or critical alert, with the number of problems, and shows a green "OK" otherwise (unsafe-shutdown info alerts don't colour it). The page has tiles for problems, hottest disk, most worn disk and total unsafe shutdowns, the open disk alerts, and the per-disk table. Disk alerts link here and no longer count on the Proxmox entry.

### Changed
- The disk table moved from the Proxmox page to the Disks page; the Proxmox page links to it.

## [1.9.0] - 2026-12-11

### Added
- **Disk health (S.M.A.R.T.)** for every node's physical disks, read through the existing read-only Proxmox token (no agent, no root): a **Disks** table on the Proxmox page with health, life used, temperature, power-on time, unsafe shutdowns and errors. Checked every 30 minutes (`proxmox.smart` in `config.yaml`; `false` turns it off).
- Disk alerts: S.M.A.R.T. health not passed, NVMe critical warning, media/data-integrity errors, spare blocks at or below the threshold (critical); reallocated, pending or uncorrectable sectors, life used at 80%+ and temperature at 70 °C+ (warning, configurable); a rising unsafe-shutdown count (info). Disks are named by model and role (e.g. "ZFS"), because NVMe device names can swap between reboots.
- `disks` in the read-only API summary (`/api/v1/summary`), without serial numbers or device paths.

### Changed
- Sidebar: **UniFi Network**, **UniFi Protect** and **UniFi Drive** are now ordinary pages in Infrastructure. The "UniFi" parent, which only opened and closed the three, is gone. Saved sidebars are migrated in place: the three pages take the parent's spot and order, and a hidden or turned-off parent hides or turns off all three.

## [1.8.0] - 2026-12-10

### Added
- **MCP page** for [labsight-mcp](https://github.com/ojplayerone/labsight-mcp) 0.2.0+: server version and uptime, tool calls per day and per tool, the last calls with result and duration, and failed token attempts. Overview tile "AI assistant".
- Alerts: labsight-mcp unreachable (warning) and repeated failed tokens (`mcp.auth_alert`, default 5 per hour).
- Setup guide on the MCP page when it isn't connected.

### Security
- Labsight reads labsight-mcp's `GET /stats` with a separate token that opens the counts only. labsight-mcp never records tool arguments or results.

## [1.7.1] - 2026-12-10

### Fixed
- After a restart, "waiting for the first push from Home Assistant" is an info alert (no notification) for `stale_after` (default 3 min). If no push arrives by then it becomes critical: "no push from Home Assistant since Labsight started".

## [1.7.0] - 2026-12-10

### Added
- **Notifications via ntfy** (`notify:` in `config.yaml`, token in `.env`): a message when an alert has lasted `delay_seconds` (default 2 min), again only if it gets worse, and a "resolved" message when it clears. More than 5 at once are sent as one summary. **Send test** button on the Alerts page.
- **Acknowledge** an alert (hidden until it changes or clears) or **silence** it for 1 hour to 1 week. Neither notifies. Shown in a separate "Acknowledged and silenced" list; kept in `alerts.json` in the data volume.
- Background checking while notifications are on, so alerts are noticed when no browser has Labsight open.

### Changed
- Every alert has a stable id, so an alert whose text changes (backup age, battery %, days left) stays the same alert.
- The read-only API marks acknowledged and silenced alerts (`silenced: acknowledged | muted`).

### Security
- Protect alerts are not sent unless `notify.include_security: true`. Messages contain alert text only; the ntfy token is never shown in the UI.

## [1.6.0] - 2026-12-09

### Added
- **Read-only machine API** `GET /api/v1/summary` for [labsight-mcp](https://github.com/ojplayerone/labsight-mcp) and other scripts: a curated summary of compute, backups, containers, network, Home Assistant health, services, GitHub, websites, alerts and updates.
  - Off unless `DASH_API_TOKEN` is set (32+ characters). Bearer token, constant-time compare, optional source-IP allowlist (`api.from`).
  - No IP or MAC addresses, client lists, internal URLs, notes or camera snapshots.
  - Physical-security data (UniFi Protect alarm, sirens, sensors, cameras) is left out unless `api.include_security: true`.
  - Caddy answers 404 for `/api/v1/*`, so the API is reachable only from the Docker network, never from the LAN.
- `python -m app.cli api-token` generates the token.

## [1.5.0] - 2026-12-07

### Added
- **Websites** page for the public sites you run: up/down and response time checked from the Labsight host, TLS certificate days left, security headers, `www`→root redirect, CI from the site's GitHub repo, and (optional, read-only Cloudflare token) the latest Worker deployment, domain expiry / auto-renew / lock from Cloudflare Registrar and 24 h requests, visitors and threats.
- Overview tile and alerts for sites that are down, expiring certificates or domains, missing redirects, failing CI and missing security headers.
- Setup guide on the Websites page when it isn't configured yet.

## [1.4.0] - 2026-12-07

### Added
- **Customize sidebar**: drag pages within and between groups, drag whole groups, reorder UniFi's sub-pages, rename/add/delete groups. Stored on the server (`sidebar.json` in the `dash_data` volume), so every device shows the same.
- **Remove a section** two ways: *Hide from the menu* (alerts, updates and Overview tiles keep working) or *Turn off* (Labsight stops polling it: no data, alerts or updates).
- **Add a section** back, including ones that aren't connected yet: their page shows a **setup guide** with the read-only credential to create and copy-ready `config.yaml` / `.env` lines.
- New installs only show sections that are set up in `config.yaml`; the rest are one click away under *Add a section*.

## [1.3.1] - 2026-12-07

### Fixed
- Home Assistant "Unavailable" only counts entities that are really `unavailable`. Entities with no data yet (`unknown`) and stateless ones (buttons, notify, TTS/STT, AI tasks, scenes, events) are no longer listed; on a real install that was 200+ false entries. Update `packages/labsight.yaml` in Home Assistant to the new version to get the accurate count (Labsight also filters stateless entities itself).

## [1.3.0] - 2026-12-07

### Added
- **Home Assistant push mode** (recommended): Home Assistant sends a read-only status summary to Labsight every minute (`deploy/homeassistant/labsight.yaml`: a `rest_command` plus an automation), signed with a shared secret. Labsight holds **no Home Assistant credential**; a leaked secret can only send fake status, not control anything. Optional source-IP check (`push_from`), size limit, and an error/alert when pushes stop (`stale_after`).
- `python -m app.cli push-secret` creates the shared secret and prints the lines for `.env` and Home Assistant's `secrets.yaml`.
- CI renders the Home Assistant template to catch mistakes before they reach anyone's Home Assistant.

### Changed
- Pull mode (non-admin long-lived token) still works when `push_token` is not set.

## [1.2.2] - 2026-12-07

### Fixed
- A source that answers with a redirect (for example a renamed GitHub repository) now shows an error telling you to update `config.yaml`, instead of an empty card. Redirects are still never followed, so tokens are only sent to the configured address.

## [1.2.1] - 2026-12-07

### Changed
- New default logo style **Auto**: Aurora in the light theme, Midnight in the dark theme. It follows the theme switch. All other styles can still be picked in the Profile.

## [1.2.0] - 2026-12-07

### Changed
- **Renamed to Labsight.** Repository `ojplayerone/labsight`, image `ghcr.io/ojplayerone/labsight`, Compose project `labsight`. GitHub redirects the old URLs. Existing installs: add `COMPOSE_PROJECT_NAME=homelab-dashboard` to `.env` before updating to keep your volumes (see README › Upgrading).
- The Overview greets you with **Welcome back, <name>**.
- New logo: two-tone layers mark, default colours UniFi blue with a Proxmox-orange top layer.

### Added
- **Profile** (click the avatar, top right): your display name for the greeting and avatar, and the logo colours (UniFi × Proxmox, Classic, Emerald, Aurora, Sunset, Berry, Midnight) with a live preview. Saved on the server in the `dash_data` volume, so every device shows the same. `DASH_DISPLAY_NAME` is still used until you set a name.

## [1.1.1] - 2026-12-07

### Added
- **Ready-made image** on GitHub Container Registry: `ghcr.io/ojplayerone/homelab-dashboard` (amd64 + arm64), published with build provenance on every release. `docker compose pull` replaces the local build; `docker compose up -d --build` still works.
- **Install with Portainer**: `compose.portainer.yml` and a README section (Stacks → Add stack → Repository).
- `DASH_VERSION` in `.env` pins the image to a release.
- `hash-password` also prints the hash in the form Portainer needs (`$` doubled).

### Changed
- README install steps use the real repository URL and the published image.

## [1.1.0] - 2026-12-07

Tested on a real lab: 3-node Proxmox VE cluster, PBS, two Portainer CE instances, UniFi Network + Protect and GitHub.

### Removed
- **Pulse** connector, config section and alert source. Proxmox data comes straight from the Proxmox API, so Pulse added nothing the dashboard needs.

### Added
- **Idle sign-out** (`DASH_IDLE_MINUTES`, default 15, `0` = off). Only real input (mouse, keyboard, touch, scroll) counts as activity; background refreshes don't. A warning with **Stay signed in** appears a minute before, the server enforces the limit even if the tab is asleep, and the login page says why you were signed out. Activity in any open tab keeps the session alive.
- **UniFi → Network** details: per-device CPU, RAM, uptime, firmware (with update flag), uplink and traffic; switch port map with speed and PoE; AP radios with channel, width and retry rate; networks (VLANs), Wi-Fi networks and a searchable client list.
- **UniFi → Protect** details: camera snapshots (proxied through the dashboard and cached, only for known camera IDs), smart and audio detection, climate readings, signal strength, lights, chimes and sirens; alerts for sounding sirens, leaks, tampering and alarm breaches.
- **Notes** can be created, edited and deleted in the dashboard (**+ New note**, Edit, Delete with confirmation) with a Markdown preview and Ctrl+S to save. Names and folders are validated and notes are limited to 1 MB. The notes folder must be writable by the app (see README).
- **Updates** page and menu item (blue counter) listing Proxmox node packages, PBS packages, UniFi firmware, Portainer and container image updates, Home Assistant updates and Dependabot pull requests, each with how to update. Read-only: nothing is installed from the dashboard.
- **Edit layout**: drag cards within their section (mouse or touch); the order is saved on the server (`dash_data` volume) so it is the same on every device. "Reset this page" restores the default.
- **Near-live camera view**: click a snapshot for a large view that refreshes about every 2 s.
- Lights, sirens and chimes share one section on the Protect page.
- `python -m app.cli inspect unifi|protect` shows which fields your API returns, with private values masked.
- **UniFi → Protect** page: cameras, sensors, lights and chimes with state, recording mode, contact and battery (UniFi Protect Integration API, same API key as Network).
- **UniFi → Drive** page: NAS status plus NFS/SMB share and PBS datastore usage (UniFi Drive has no public API yet).
- **VMs** page: all VMs and LXC containers with a VM/LXC filter, resources assigned and the age of each guest's last PBS backup.
- **GitHub** page: CI status, latest release, open pull requests and Dependabot alerts per repository (read-only fine-grained token, refreshed every 5 minutes).
- `DASH_DISPLAY_NAME` for the greeting and avatar, so the login name is never shown.
- **Alerts** page and its own menu item under Notes: red when something is critical, yellow for warnings, with a live count. Each alert links to its page.
- Overview tiles for cameras and GitHub CI; new alerts for offline Protect devices, low batteries, failing CI and open Dependabot alerts.

### Changed
- Sidebar reorganised into Dashboard, Infrastructure (UniFi with Network / Protect / Drive, Proxmox, VMs, Containers, Backups), Repo, Automation and Shortcuts. The UniFi section folds open and closed and remembers its state.
- The alert panel moved off the Overview; the health badge there now opens the Alerts page. Services use the full width.
- The menu fits shorter screens and scrolls if needed.
- "Home" renamed to "Home Assistant". The guest table moved from the Proxmox page to the new VMs page.
- Tile rows are balanced (e.g. 4 + 4 instead of 7 + 1) and adapt to the window width.
- Correct singular/plural wording in tile footers.
- Public IPs are hidden until clicked. UniFi and Protect refresh every 60 s with limited parallel requests, to stay under their rate limits.
- Short tile rows no longer stretch across the whole page (at least 4 columns when they fit).
- `proxmox.hide_storage` option to leave unused storages (e.g. `local`, `local-lvm`) out of the Proxmox page, Drive page and alerts.
- Python dependencies and GitHub Actions updated (Dependabot).

### Fixed
- Repositories without any GitHub Actions runs no longer show an error.
- PoE indicator only on powered ports; readable Protect detection labels; Wi-Fi networks show the real network name.
- Pages render correctly under the strict Content Security Policy (no inline styles).

### Security
- Idle sign-out (see Added). PBS needs only `DatastoreAudit` on `/datastore` plus `Audit` on `/` (no propagation) to list package updates; Portainer CE uses a standard user whose stacks are shared with it.

## [1.0.0] - 2026-12-05

### Added
- Dashboard pages: Overview, Proxmox, Backups, Containers, Network, Home, Services, Notes.
- Read-only connectors for Proxmox VE, Proxmox Backup Server, Portainer CE (multiple instances), UniFi Network Integration API, Home Assistant and Pulse.
- Service up/down checks with response times.
- Alert list built from all sources (quorum, HA state, replication, failed tasks, storage usage, backup age, containers, UniFi devices, services, Pulse).
- Markdown notes with full-text search and links between notes (raw HTML disabled).
- Login with argon2 password hash, optional TOTP 2FA, server-side sessions and per-IP lockout.
- HTTPS-only deployment with Caddy (`tls internal`), network allow-list and HSTS.
- Strict Content-Security-Policy, no external assets, hardened containers (read-only, non-root app, dropped capabilities).
- Light and dark theme.
- Demo mode with generic sample data.
- Dependabot for pip, Docker and GitHub Actions; CI with lint, tests and Docker build.

[Unreleased]: https://github.com/ojplayerone/labsight/compare/v1.18.0...HEAD
[1.18.0]: https://github.com/ojplayerone/labsight/compare/v1.17.5...v1.18.0
[1.17.5]: https://github.com/ojplayerone/labsight/compare/v1.17.4...v1.17.5
[1.17.4]: https://github.com/ojplayerone/labsight/compare/v1.17.3...v1.17.4
[1.17.3]: https://github.com/ojplayerone/labsight/compare/v1.17.2...v1.17.3
[1.17.2]: https://github.com/ojplayerone/labsight/compare/v1.17.1...v1.17.2
[1.17.1]: https://github.com/ojplayerone/labsight/compare/v1.17.0...v1.17.1
[1.17.0]: https://github.com/ojplayerone/labsight/compare/v1.16.1...v1.17.0
[1.16.1]: https://github.com/ojplayerone/labsight/compare/v1.16.0...v1.16.1
[1.16.0]: https://github.com/ojplayerone/labsight/compare/v1.15.0...v1.16.0
[1.15.0]: https://github.com/ojplayerone/labsight/compare/v1.14.2...v1.15.0
[1.14.2]: https://github.com/ojplayerone/labsight/compare/v1.14.1...v1.14.2
[1.14.1]: https://github.com/ojplayerone/labsight/compare/v1.14.0...v1.14.1
[1.12.0]: https://github.com/ojplayerone/labsight/compare/v1.11.1...v1.12.0
[1.11.1]: https://github.com/ojplayerone/labsight/compare/v1.11.0...v1.11.1
[1.11.0]: https://github.com/ojplayerone/labsight/compare/v1.10.0...v1.11.0
[1.10.0]: https://github.com/ojplayerone/labsight/compare/v1.9.0...v1.10.0
[1.9.0]: https://github.com/ojplayerone/labsight/compare/v1.8.0...v1.9.0
[1.8.0]: https://github.com/ojplayerone/labsight/compare/v1.7.1...v1.8.0
[1.7.1]: https://github.com/ojplayerone/labsight/compare/v1.7.0...v1.7.1
[1.7.0]: https://github.com/ojplayerone/labsight/compare/v1.6.0...v1.7.0
[1.6.0]: https://github.com/ojplayerone/labsight/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/ojplayerone/labsight/compare/v1.4.0...v1.5.0
[1.14.0]: https://github.com/ojplayerone/labsight/compare/v1.13.0...v1.14.0
[1.13.0]: https://github.com/ojplayerone/labsight/compare/v1.12.1...v1.13.0
[1.12.1]: https://github.com/ojplayerone/labsight/compare/v1.12.0...v1.12.1
[1.4.0]: https://github.com/ojplayerone/labsight/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/ojplayerone/labsight/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/ojplayerone/labsight/compare/v1.2.2...v1.3.0
[1.2.2]: https://github.com/ojplayerone/labsight/compare/v1.2.1...v1.2.2
[1.2.1]: https://github.com/ojplayerone/labsight/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/ojplayerone/labsight/compare/v1.1.1...v1.2.0
[1.1.1]: https://github.com/ojplayerone/labsight/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/ojplayerone/labsight/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/ojplayerone/labsight/releases/tag/v1.0.0
