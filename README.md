# Labsight

**Sight of your whole homelab on one secure page.**

[![CI](https://github.com/ojplayerone/labsight/actions/workflows/ci.yml/badge.svg)](https://github.com/ojplayerone/labsight/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/docker-compose-2496ED?logo=docker&logoColor=white)

One self-hosted page for the whole lab: **Proxmox VE, Proxmox Backup Server, Portainer, UniFi Network & Protect, Home Assistant and GitHub**, plus service up/down checks and your own Markdown notes. Light and dark theme, three display sizes that fill any screen, sign-in with a passkey or a password plus optional 2FA, installable as an app on your phone, HTTPS only.

![Topology: the network layer, with a blocked and a slow link](docs/screenshots/topology-network.png)

![History: UPS load, CPU, datastore use and alert counts over 24 hours, with events marked](docs/screenshots/history-dark.png)

| | |
|---|---|
| ![Topology: storage and replication](docs/screenshots/topology-storage.png) | ![VMs](docs/screenshots/vms-light.png) |
| ![Protect](docs/screenshots/protect-dark.png) | ![Containers](docs/screenshots/containers-dark.png) |

_Screenshots use the built-in demo data (`DASH_DEMO=true`)._

## How it keeps secrets out of git

| What | Where it lives | In git? |
|---|---|---|
| App code, Dockerfile, compose, Caddyfile, examples | this repo | ✅ |
| Login hash, TOTP secret, all API tokens | `.env` on the server (`chmod 600`) | ❌ git-ignored |
| Your IPs, URLs, entity names | `config/config.yaml` on the server | ❌ git-ignored |
| Your inventory, runbooks, findings | `notes/*.md` on the server | ❌ git-ignored |
| HTTPS certificates and local CA | Docker volume `caddy_data` | ❌ |

`config.yaml` refers to secrets as `${NAME}`; the values are read from `.env` when the app starts. The repo contains nothing about any real network.

## Security model

- **HTTPS only.** Caddy terminates TLS with its own local CA (`tls internal`) on port **8443**. There is no plain-HTTP port. HSTS is on.
- **App not exposed.** The app container has no published port; only Caddy reaches it on a private Docker network.
- **Network allow-list.** Caddy answers only `DASH_ALLOWED_NETS` (default: private ranges, so LAN + VPN). Don't port-forward or tunnel it.
- **Login.**
  - One owner account. The password is stored only as an **argon2** hash.
  - **Two-factor sign-in (optional):** turn it on in **Profile → Manage**: scan the QR code with an authenticator app, confirm one code, and save the **10 one-time recovery codes** it shows. The secret and the recovery-code hashes live in `/data/auth.json` (mode 600); codes can't be replayed. Using a recovery code is logged and sent as a notification. Changing or turning off 2FA needs the password and a current code (or a recovery code). `DASH_TOTP_SECRET` in `.env` still works and then takes precedence.
  - **Passkeys (optional):** sign in with Face ID, Touch ID, Windows Hello, 1Password or a security key (see [Passkeys](#passkeys)). User verification is required, so a passkey counts as both factors and can't be phished. Adding one needs the password (and a code when 2FA is on). Only public keys are stored, in `/data/passkeys.json`.
  - Sessions are server-side, in **HttpOnly + Secure + SameSite=Strict** cookies, and expire after 12 h (`DASH_SESSION_HOURS`). A restart logs everyone out.
  - **Idle sign-out:** after `DASH_IDLE_MINUTES` (default 15) without mouse, keyboard, touch or scroll input the session ends on the server, and the page warns you a minute before. The page's auto-refresh does not count as activity, so a dashboard left open on a screen signs itself out. Set it to `0` to turn this off (for example for a wall display). Labsight installed as an app (home screen) has its own limit, `DASH_APP_IDLE_MINUTES` (default 15), so a phone can sign out sooner than a desktop browser; it can only be shorter, never longer, than `DASH_IDLE_MINUTES`. A closed app sends no activity, so it is signed out once that time has passed.
  - **5 failed logins** from one IP lock that IP out for 15 minutes.
- **Hardened page.**
  - Strict **Content-Security-Policy**: no inline scripts, no CDNs, no external fonts.
  - Every POST needs a custom header, which blocks cross-site requests.
  - Page and API responses are marked `no-store`.
- **Least privilege.**
  - Read-only API tokens everywhere (see below). The dashboard never changes anything.
  - Containers run read-only, drop all capabilities except the one Caddy's binary needs, use `no-new-privileges`, and the app runs as a non-root user.
- **Machine API is opt-in and narrow.** `/api/v1/summary` is off unless you set `DASH_API_TOKEN`, is blocked at Caddy, and returns a curated summary without addresses or physical-security data (see [API](#read-only-api-for-ai-assistants)).
- **Error messages are scrubbed.** Connector errors show only the HTTP status or error type, never headers or tokens.

## Install

Two ways, same app. Both use the ready-made image from GitHub Container Registry (`ghcr.io/ojplayerone/labsight`, amd64 + arm64), so nothing is built on your host. Your settings and secrets stay in files on the host and never go into the image or into git.

### Option A: Docker Compose (recommended)

On a Docker host, e.g. an Ubuntu VM:

```bash
# 1. Get the files
sudo mkdir -p /opt/labsight && sudo chown $USER: /opt/labsight
git clone https://github.com/ojplayerone/labsight.git /opt/labsight
cd /opt/labsight

# 2. Create your private files (ignored by git)
cp .env.example .env && chmod 600 .env
cp config/config.example.yaml config/config.yaml
sudo chown 10001:10001 notes          # the app runs as uid 10001 and writes notes here

# 3. Pull the image, then create the password hash
docker compose pull
docker compose run --rm --no-deps dashboard python -m app.cli hash-password
#    -> paste the printed lines into .env, and set DASH_HOST and DASH_USERNAME

# 4. Fill in config/config.yaml and the tokens in .env (next section), then start
docker compose up -d
docker compose logs -f dashboard
```

Open `https://<DASH_HOST>:8443`. Until you trust the local CA, the browser will warn about the certificate (see below).

**Try it first:** set `DASH_DEMO=true` in `.env` to run with sample data and no tokens.

**Prefer to build the image yourself?** Use `docker compose up -d --build` instead of `pull`; the result is the same.

### Option B: Portainer

Portainer runs the stack from this repository with [`compose.portainer.yml`](compose.portainer.yml). The app still needs a few files on the Docker host, so prepare those first.

**1. On the Docker host, create the folders and files:**

```bash
sudo mkdir -p /opt/labsight/config /opt/labsight/notes /opt/labsight/deploy
cd /opt/labsight
BASE=https://raw.githubusercontent.com/ojplayerone/labsight/main
sudo curl -fsSL -o deploy/Caddyfile      $BASE/deploy/Caddyfile
sudo curl -fsSL -o config/config.yaml    $BASE/config/config.example.yaml
sudo chown 10001:10001 notes

# Password hash, printed ready for Portainer (2FA is set up later in the profile panel):
docker run --rm -it ghcr.io/ojplayerone/labsight:latest python -m app.cli hash-password
```

Edit `config/config.yaml` for your lab (`sudo nano /opt/labsight/config/config.yaml`).

**2. In Portainer:** *Stacks → Add stack*, name it `labsight`, choose **Repository**:

| Field | Value |
|---|---|
| Repository URL | `https://github.com/ojplayerone/labsight` |
| Repository reference | `refs/heads/main` (or a release tag such as `refs/tags/v1.1.1`) |
| Compose path | `compose.portainer.yml` |
| Authentication | off (public repository) |

Under **Environment variables** add the same variables as [`.env.example`](.env.example). At least:

| Variable | Value |
|---|---|
| `DASH_HOST` | IP or name you open the dashboard on, e.g. `192.168.1.50` |
| `DASH_USERNAME` | your login name |
| `DASH_PASSWORD_HASH` | the **Portainer** line printed by `hash-password` (every `$` doubled as `$$`) |
| `DASH_TOTP_SECRET` | optional; prefer **Profile → Manage** (2FA with recovery codes). If set, it takes precedence |
| `DASH_NAME` | optional local name, e.g. `labsight.home.arpa` (needed for passkeys) |
| `DASH_ALLOWED_NETS` | optional, e.g. `192.168.1.0/24 10.8.0.0/24` |
| tokens | `PROXMOX_TOKEN`, `UNIFI_API_KEY`, ... as used in your `config.yaml` |

⚠️ Portainer writes these to a `stack.env` file, and Docker Compose treats `$` as the start of a variable. That's why the password hash needs `$$`; do the same for any token that contains `$`.

Click **Deploy the stack**, then open `https://<DASH_HOST>:8443`.

**Updates:** open the stack and click **Pull and redeploy** (tick *Re-pull image*). Portainer can also do this on a schedule (*GitOps updates*). Your `config.yaml`, notes and settings live on the host and in volumes, so they are kept.

**Who can see the secrets:** Portainer stores stack environment variables in its own database and shows them to Portainer admins. That is fine for a single-admin lab; if others manage your Portainer, prefer Option A, where the secrets sit in a `chmod 600` file on the host.

## Read-only credentials for each source

| Source | Create | Permission |
|---|---|---|
| **Proxmox VE** | Datacenter → Permissions → Users: `dashboard@pve` (no password needed). API Tokens: token `dash` **with Privilege Separation**. Permissions: add both the user and the token, path `/`, role **PVEAuditor** | read-only |
| **PBS** | Configuration → Access Control: user `dashboard@pbs`, API token `dash`. Permissions for user + token: **DatastoreAudit** on `/datastore`, plus **Audit** on `/` with *Propagate* off (only needed to list PBS package updates) | read-only |
| **Portainer CE** | Users: create a **standard user** `dashboard` and give it access to the environment. Log in as it → My account → Access tokens | ⚠️ CE has no read-only role; the token can do what that user can. Keep it out of the admin team. A standard user only sees stacks shared with it: set each stack's **Access control** to *Restricted* and add the user |
| **Home Assistant** | **Push (recommended):** no HA account or token. Home Assistant sends its status to Labsight, see [Home Assistant push](#home-assistant-push) below. *Pull instead:* a non-admin user (local only) → Profile → Security → Long-lived access token | push: read-only by design; pull: ⚠️ HA has no read-only users |
| **UniFi Network + Protect** | Settings → Integrations → Create New API Key. One key covers both. | ⚠️ UniFi keys carry the rights of the admin who made them; the dashboard only reads. Keep the key in `.env` only and revoke it there if needed |
| **GitHub** | Settings → Developer settings → Fine-grained tokens. Only select your repos. Repository permissions, all **Read-only**: Metadata, Contents, Actions, Pull requests, Dependabot alerts | read-only |
| **Cloudflare** (optional, for [Websites](#websites)) | My Profile → API Tokens → Create Token → *Custom token*. Account permissions: **Workers Scripts: Read**, plus the read-only **Registrar** / domain registration permission if your token page lists one (for domain expiry and auto-renew; without it that row is skipped). Zone permissions: **Zone: Read**, **Analytics: Read**. Account resources: your account only; zone resources: only the site's zone | read-only |

The token formats go in `.env`:
- Proxmox: `user@realm!tokenid=secret`
- PBS: `user@realm!tokenid:secret`

Store the originals in your password manager.

### Any other UPS, over NUT

Labsight reads UniFi UPS units by itself. Any other UPS that [Network UPS Tools](https://networkupstools.org) supports works too: connect it by USB to one machine, run NUT's `upsd` there (`MODE=netserver`, a `LISTEN` line for that machine's address) and add:

```yaml
nut:
  name: Server UPS        # the same name under topology.power draws what is plugged into it
  host: 192.168.1.13
  ups: apc                # the [name] in ups.conf
```

It then gets the same card, Overview tile, alerts, charts and place on the Power layer. Labsight only sends NUT's `LIST VAR`, which needs no login, so there is no credential to store and nothing it could switch off. What a UPS doesn't report (many leave out the load) is shown as such, never as 0. Anyone who can reach port 3493 can read the same values: keep it on a trusted network.

If the machine with the cable is down, Labsight can't read the UPS: that is a warning, not "all fine".

## Home Assistant push

Home Assistant has no read-only accounts: any token Labsight held could also switch devices or disarm an alarm. So Labsight doesn't hold one. Instead, Home Assistant sends a small status summary to Labsight once a minute, signed with a shared secret. If that secret ever leaked, someone could only send fake status to your dashboard; they could not touch your home.

What is sent: alarm panels, people, door/window/garage/motion sensors, update entities, the number of entities, the IDs of unavailable entities, how many lights are on and the Home Assistant version. Nothing else. The file is [`deploy/homeassistant/labsight.yaml`](deploy/homeassistant/labsight.yaml); read it before you install it.

**1. Create the shared secret** (on the Labsight host):

```bash
docker compose run --rm --no-deps dashboard python -m app.cli push-secret
```

Put the `HA_PUSH_TOKEN=` line in Labsight's `.env`, and keep the `labsight_push_auth:` line for step 2.

**2. In Home Assistant** (File editor or Studio Code Server add-on, folder `/config`):

- Save [`labsight.yaml`](deploy/homeassistant/labsight.yaml) as `/config/packages/labsight.yaml`.
- In `configuration.yaml`, make sure packages are loaded:

  ```yaml
  homeassistant:
    packages: !include_dir_named packages
  ```
- In `secrets.yaml`, add:

  ```yaml
  labsight_push_url: "https://<DASH_HOST>:8443/api/push/homeassistant"
  labsight_push_auth: "Bearer <HA_PUSH_TOKEN>"
  ```
- *Developer tools → YAML → Check configuration*, then restart Home Assistant.

**3. In Labsight's `config/config.yaml`:**

```yaml
homeassistant:
  url: http://<HA_IP>:8123
  push_token: ${HA_PUSH_TOKEN}
  push_from: [<HA_IP>/32]
```

Then `docker compose up -d`. The Home Assistant page fills in within a minute. If pushes stop for 3 minutes (`stale_after`), the page and Alerts say so.

**Notes:** the request stays on your LAN; Home Assistant must be able to reach Labsight (it is in `DASH_ALLOWED_NETS` if it's on the same network). `verify_ssl: false` is set because Labsight uses its own local CA. To remove it later: delete the package file and the two secrets, and the `homeassistant:` section in Labsight.

## Trust the HTTPS certificate (once per device)

```bash
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
```
Import `caddy-root.crt` into:
- **Windows:** "Trusted Root Certification Authorities" (`certmgr.msc`)
- **macOS / iOS:** Keychain / Settings → Profile, then on iOS enable it under Settings → General → About → Certificate Trust Settings
- **Android:** Settings → Security → Install certificate

Then delete the local copy. The CA lives in the `caddy_data` volume: back it up, or every device has to trust a new one.

## Local name (`DASH_NAME`)

Labsight answers on the IP (`DASH_HOST`) and, optionally, on a local name such as `labsight.home.arpa`. Passkeys need the name: they belong to a host name and never work on an IP address.

1. In your router's local DNS, point the name at the Docker host with an A record (UniFi Network 9.4 and later: **Settings → Policy Table → Create New Policy → DNS → Host (A)**; older versions: Policy Engine → DNS, or Settings → Routing → DNS). `.home.arpa` is the name space reserved for home networks, so it never clashes with a real domain. Only clients that use the router as their DNS server resolve it, so check your VPN profiles hand out that DNS server too.
2. Add `DASH_NAME=labsight.home.arpa` to `.env` (Portainer: the stack's environment variables).
3. `docker compose up -d --force-recreate`. Caddy issues a certificate for the name from the same local CA, so devices that already trust it need nothing new.
4. Open `https://labsight.home.arpa:8443`. The IP keeps working.

To undo it: remove `DASH_NAME` and the DNS record, and recreate.

## Passkeys

Once `DASH_NAME` is set, open Labsight **at the name**, then **Profile → Manage → Passkeys → Add a passkey**. Confirm with your password (and a 2FA code if it's on); your device then asks for Face ID, Touch ID, Windows Hello or its PIN. Afterwards the login page shows **Sign in with a passkey**.

- Add one per device, or let iCloud Keychain, Google Password Manager or 1Password sync it ("synced" in the list).
- The password, the authenticator app and the recovery codes keep working as the fallback. Keep them.
- Removing a passkey needs the password. Adding or removing one sends a security notification.
- On the IP address, the login page shows a link to the name instead of the passkey button.

## Install as an app

Labsight can sit on your home screen and open full screen, without the browser bar.

- **iPhone / iPad (Safari):** Share → **Add to Home Screen**.
- **Android (Chrome):** ⋮ → **Install app** (or **Add to Home screen**).
- **Windows / macOS (Chrome, Edge):** the install icon in the address bar, or ⋮ → **Cast, save and share → Install page as app**.

The icon matches what Labsight looks like on that device when you add it: with the default **Auto** logo you get the light icon in the light theme and the dark one in the dark theme, and every logo colour in **Profile** has its own icon. Phones keep the icon they were added with, so to change it later, switch the theme or logo colour, then remove the icon and add it again. (`tools/make_icons.py` regenerates the icons if you change a logo colour.)

The device has to trust Caddy's local CA first (see above), or the browser won't offer to install. It's the same site with the same sign-in, and nothing is cached offline: with no connection to the lab it shows nothing rather than old data.

## Pages

| Menu | Shows | Source |
|---|---|---|
| Overview | Health summary, node gauges, services, alerts | all |
| UniFi Network | Devices, clients, and a **Power** card for UniFi UPS units: battery, runtime, load, input/output voltage, self-test, safe-shutdown point and every outlet (battery-backed or surge-only). Alerts when the UPS is on battery (critical near the shutdown point), on a battery fault, above 80% load or when the monthly self-test is overdue. The Overview gets a UPS tile | UniFi Network API (same API key; the UPS data comes from the classic `stat/device` call) |
| History | Charts over time for anything Labsight watches: node and guest CPU, memory and network (from Proxmox's own RRD), storage and datastore use, disk temperatures and wear, UPS battery and load, service and website response times, UniFi client count, running containers and alert counts. Ranges from 1 hour to 2 years, an events timeline (alerts, backups, migrations, power, updates, UniFi network events) drawn on the charts as markers, and a chart button on node cards, the VMs table, the UPS card and the Disks table. See [History](#history) | Proxmox RRD, plus Labsight's own `history.db` |
| Topology | Four layers. **Network**: gateway, switches, access points and machines as a tree, with ports, speed and PoE; blocked (STP) and slow links stand out. **Compute**: cluster, nodes, VMs, CTs and Docker stacks with live meters. **Storage**: what lives on the NAS and on each node, and the replication between them. **Power**: UPS, outlets and PoE. Known link warnings can be hidden. A note under the map says what Labsight can't see, such as containers the Portainer user has no access to. Optional: `unifi.topology.endpoints`, `topology.nas_mounts`, `topology.power` | UniFi Network, Proxmox, Portainer, UNAS, PBS |
| UniFi Protect | Cameras, sensors, lights, chimes, batteries | UniFi Protect API |
| UniFi Drive | Pool health (RAID, cache, scrub) and every drive bay, plus share and datastore usage | UniFi Drive (same `unas:` data as the Disks page), Proxmox, PBS; falls back to the NAS status from UniFi Network |
| Proxmox | Cluster, nodes, storage, replication | Proxmox VE |
| Disks (bottom of the sidebar) | S.M.A.R.T. of every node's physical disks, plus the UNAS pool (RAID, cache, scrub) and every drive bay: health, life used, temperature, power-on time, bad sectors, risk reasons. The entry turns amber/red on a disk problem | Proxmox VE (same read-only token); UniFi Drive (API key on the UNAS, unofficial endpoint) |
| VMs | VMs and LXC containers with last backup | Proxmox VE + PBS |
| Containers | Docker containers per host | Portainer |
| Backups | Datastores, backup age per guest | PBS |
| GitHub | CI, releases, PRs, Dependabot alerts | GitHub API |
| Websites | Your public sites: up/down, response time, TLS expiry, security headers, `www` redirect, CI, last deploy, domain expiry, 24 h traffic | HTTPS checks from the Labsight host; optional GitHub + Cloudflare (read-only) |
| Home Assistant | Alarm, people, doors/windows/motion | Home Assistant |
| Services | Your links with up/down checks | HTTP checks |
| Notes | Your Markdown docs | `notes/` folder |

The name top-left is `site_name` in `config/config.yaml`.

**Search** (top bar, or press `/` or Ctrl/⌘+K): finds anything Labsight is showing (nodes, VMs and containers, UniFi devices, clients and networks, Protect devices, drives and pools, backups and snapshots, pending updates, Home Assistant entities, repos, sites, services, alerts and page names) plus the text of your notes. Arrow keys and Enter pick a result; it opens the right page, filters it where the page has a filter box, and highlights the match. Search runs in your browser on data already loaded; only the notes part asks the server (`/api/notes?q=`).

## Websites

Lists the public sites you run, for example a portfolio on Cloudflare. For each site Labsight checks, **from the Labsight host**:
- whether it answers and how fast (a plain GET, no credentials)
- days until the TLS certificate expires, and who issued it
- the security headers (`content-security-policy`, `strict-transport-security`, `x-content-type-options`, `x-frame-options`, `referrer-policy` by default; change with `expect_headers`)
- that aliases such as `www` answer with a 301/308 redirect (`redirects`)

Optional, all read-only:
- `github: you/site-repo`: CI on the default branch, using the token from the `github:` section (give that token access to the repo)
- `cloudflare:` with a [read-only API token](#read-only-credentials-for-each-source) and your account ID (Cloudflare dashboard → Account home, right-hand side): latest Worker deployment (`worker: <name>`), domain expiry / auto-renew / lock from Cloudflare Registrar, and requests, visitors and threats in the last 24 h

```yaml
websites:
  refresh_seconds: 300
  cloudflare:
    token: ${CLOUDFLARE_API_TOKEN}
    account_id: <ACCOUNT_ID>
  sites:
    - name: example.com
      url: https://example.com
      redirects: [https://www.example.com]
      github: you/website
      worker: website
```

Alerts: a site that is down (critical), a certificate with less than 14 days left, a missing redirect, failing CI, a domain expiring within 30 days with auto-renew off, and (as info) missing security headers or Cloudflare data that the token can't read.

## Read-only API (for AI assistants)

`GET /api/v1/summary` returns a curated, read-only summary of the lab for [labsight-mcp](https://github.com/ojplayerone/labsight-mcp), which lets an AI assistant such as Claude answer "is my lab healthy?".

1. Generate a token: `docker compose run --rm dashboard python -m app.cli api-token`
2. Put `DASH_API_TOKEN=...` in `.env` and add the `api:` block to `config/config.yaml` (see the example).
3. `docker compose up -d`. Without the token the endpoint answers 404.

What it returns: cluster and node health, guests, storage use, failing replication, backup age per guest, datastore use, containers per host, UniFi devices and firmware, Home Assistant version and unavailable count, service checks, GitHub CI and Dependabot counts, website health, all alerts and pending updates.

What it never returns: IP or MAC addresses, client lists, internal URLs, notes, tokens, camera snapshots. **UniFi Protect** (alarm state, sirens, sensors, cameras) is excluded unless `api.include_security: true`, because it tells an outsider when the house is empty or unprotected.

**Diagnostic detail (1.18.0).** The summary also carries the HA manager (quorum, master, fencing, LRMs, resources, rules), every replication job with its timing and last error, and the Proxmox tasks of the last 24 hours. Two more read-only endpoints use the same token and gate:

- `GET /api/v1/task-log?upid=…&lines=150`: status and last lines of one Proxmox task. The UPID is validated strictly and must name a known node.
- `GET /api/v1/network-events?hours=24&match=…&limit=200`: the UniFi Network system log (UniFi Network 9+; client connects, drops and roams, wired port changes, admin access), rendered from names only. **Off unless `api.network_events: true`**: Wi-Fi drops include cameras and doorbells.
- `GET /api/v1/topology?layer=network|compute|storage|power`: one layer of the Topology map as names, links and states. No addresses; clients are only a count per device.
- `GET /api/v1/history/metrics`, `GET /api/v1/history?keys=…&range=24h` (or `start`/`end` in Unix seconds) and `GET /api/v1/events?range=7d&kinds=…`: the History data, at most 12 series and 800 points each. Security events need `api.include_security`, network events need `api.network_events`.

Free text from other systems (task logs, events, replication errors) has IP addresses, MAC addresses and URLs replaced before it leaves Labsight.

Caddy answers 404 for `/api/v1/*`, so only containers on the Labsight Docker network can call it, and `api.from` can narrow that to one subnet.

## Alert limits (thresholds)

CPU and memory alerts fire only when a limit is exceeded **for at least N minutes**, so a backup, a reboot or a
transcode doesn't page you. Defaults: nodes CPU or memory above 90% for 10 min; VMs CPU above 95% for 15 min;
containers (LXC) CPU or memory above 95% for 15 min; storage above 85%. **VM memory is off by default**: VMs
count page cache as used, so a busy VM sits at 90%+ all day. Change any of it under `thresholds:` in
`config.yaml`, including per-node or per-guest overrides by name or VMID. The limits in force are shown under
the Nodes and Guests tables.

Also on the pages: live **disk and network rates** per guest (VMs page, from Proxmox's counters, so the first
value appears after one refresh), **snapshots** with their age (Backups page; a warning when one is older than
`proxmox.snapshot_max_age_days`, default 14), and **why a backup or shutdown task failed** (read from the
Proxmox task log, e.g. "stale NFS file handle on the backup storage"), which overdue-backup alerts repeat.

## Notifications

Labsight can push alerts to your phone through [ntfy](https://ntfy.sh). Set it up in `config/config.yaml`:

```yaml
notify:
  ntfy:
    url: https://ntfy.sh               # or your own ntfy server
    topic: labsight-<RANDOM>           # treat the topic like a password on a public server
    token: ${NTFY_TOKEN}               # access token (tk_...), in .env
    # link: https://<labsight-host>:8443   # tapping the message opens Labsight
  min_level: warning                   # or critical
  delay_seconds: 120                   # an alert must last this long (one failed poll is not a message)
  include_security: false              # true also sends UniFi Protect alerts (alarm, sirens, sensors)
  updates: true                        # one message when new updates appear (see below)
```

Then `docker compose up -d`, open **Alerts** and press **Send test**.

- A message when an alert has lasted `delay_seconds`, again only if it gets worse (warning → critical), and a "resolved" message when it clears. More than 5 at once arrive as one summary.
- With notifications on, Labsight keeps checking in the background even when no browser has it open.
- Messages hold the alert text only (names, never addresses or tokens). They do leave your network: on the public ntfy.sh server anyone who knows the topic can read them, so use a long random topic and an access token, or run your own ntfy server. Protect alerts stay out unless `include_security: true`, because they tell someone when the house is empty or unprotected.
- **Update notifications** (`updates: true`): one message when something new appears on the Updates page (Proxmox and PBS packages, UniFi firmware, Portainer, Docker images, Home Assistant, Dependabot pull requests), listing what's new and how many are pending in total. What's already pending when you turn it on is recorded silently, and what has been announced is remembered across restarts (`updates-seen.json` in `dash_data`), so you hear about each update once. An update that disappears for over a week and comes back is announced again.
- **Acknowledge** an alert to hide it until it changes (another level) or clears. **Silence** it for 1 hour to 1 week. Both stop notifications and move the alert to "Acknowledged and silenced". The state is kept in `alerts.json` in the `dash_data` volume. labsight-mcp sees silenced alerts marked as such.

## MCP

With [labsight-mcp](https://github.com/ojplayerone/labsight-mcp) 0.2.0+ on the same Docker host, the **MCP** page shows what your AI assistant has been looking at:
- server version and uptime, tool calls per day (14 days) and per tool, the last 20 calls with ok/error and duration
- failed token attempts (last hour / 24 h)
- alerts: labsight-mcp unreachable (warning) and `auth_alert` or more failed tokens in an hour (default 5)

labsight-mcp records only the tool name, time, result and duration, never the question or the answer. Labsight reads `GET /stats` over the Docker network with its own token, which opens the counts and nothing else; Caddy never proxies `/stats`.

1. In labsight-mcp's folder: `grep -q '^MCP_STATS_TOKEN=' .env || echo "MCP_STATS_TOKEN=$(openssl rand -base64 36 | tr -d '/+=' | cut -c1-48)" >> .env`, then `docker compose up -d`.
2. Copy the same `MCP_STATS_TOKEN=` line into Labsight's `.env`.
3. Add to `config/config.yaml`:
   ```yaml
   mcp:
     url: http://mcp:8765
     token: ${MCP_STATS_TOKEN}
   ```
4. `docker compose up -d`.

Counts live in labsight-mcp's memory, so they start again from zero when it restarts.

## Customize the sidebar

Click **Customize sidebar** (bottom of the menu) to:

- **Reorder**: drag pages within a group, between groups, and drag whole groups.
- **Rename, add or delete groups** (a group can be deleted once it's empty).
- **Remove a section** with ×, and choose:
  - **Hide from the menu**: the page disappears, but its alerts, updates and Overview tiles keep working.
  - **Turn off**: Labsight stops checking it altogether, so no data, alerts or updates.
- **Add a section** back, including ones you haven't connected yet. Their page then shows a **setup guide** with the read-only credential to create and the exact lines for `config/config.yaml` and `.env`. Secrets are never entered in the browser.

Sections that aren't set up in `config.yaml` are hidden until you add them, so a new install only shows what it uses. **Reset to default** brings back the original menu. The sidebar is stored on the server (`dash_data` volume, `sidebar.json`), so every device shows the same. Alerts and Updates always stay at the bottom.

## Layout, updates and live view

- **Edit layout** (move icon, top right): drag cards within a section. The layout is stored in the `dash_data` Docker volume, so it is shared by all your devices. Back it up with the other volumes if you care about it.
- **Updates** lists what can be updated. Proxmox packages are read from Proxmox's own daily check (every 30 min here), container images are checked hourly through Portainer, the rest on every refresh. Nothing is installed by the dashboard.
- **Cameras**: click a snapshot for a near-live view (about one picture every 2 seconds). Real video would need a stream converter such as go2rtc and RTSPS enabled in Protect.

## Notes

Put Markdown files in `notes/` (subfolders allowed, up to 2 levels), or use **+ New note**, **Edit** and **Delete** on the Notes page. Notes have full-text search, a Markdown preview, and relative links between notes (`runbooks/updates.md`) work. Raw HTML in Markdown is not rendered.

The app runs as user `10001`, so give it write access to the folder once (otherwise Notes stays read-only):
```bash
sudo chown -R 10001:10001 /opt/labsight/notes
```
Afterwards edit notes in the dashboard, or on the server with `sudo nano`. Back up `notes/` with the rest.

## Update

```bash
cd /opt/labsight
git pull                    # new compose file, examples and docs
docker compose pull         # new image (or: docker compose up -d --build to build it yourself)
docker compose up -d
docker image prune -f
```
**Pin a version:** set `DASH_VERSION=1.1.1` in `.env` to stay on a release until you change it.

**Rollback:** set `DASH_VERSION` to the previous release (see [Releases](https://github.com/ojplayerone/labsight/releases)) and run `docker compose up -d`. If you build locally: `git checkout <previous-tag>` → `docker compose up -d --build`.

With Portainer: open the stack and click **Pull and redeploy**.

### Upgrading from `homelab-dashboard` (before 1.2.0)

The project was renamed to **Labsight** in 1.2.0. Existing installs keep working; to keep your current volumes (HTTPS certificates, local CA, card layout and profile), tell Compose to keep the old project name **before** you update:

```bash
cd /opt/homelab-dashboard
echo 'COMPOSE_PROJECT_NAME=homelab-dashboard' >> .env
git pull && docker compose pull && docker compose up -d
```

Without that line Compose would start a new `labsight` project with empty volumes (a new CA that devices don't trust yet, default layout). Your `.env`, `config/` and `notes/` are not affected either way. GitHub redirects the old repository URL, but you can point git at the new one: `git remote set-url origin https://github.com/ojplayerone/labsight.git` (or your SSH alias).

## History

Labsight keeps its own history in `history.db` (SQLite) in the `dash_data` volume: every sample for 7 days, 5-minute averages with min and max for 90 days, hourly averages for 2 years, and no more than 500 MB (the oldest data goes first, and an alert says so). Keys and labels are names only; event text has addresses removed. Node and guest CPU, memory and network are read from Proxmox's RRD instead, so they go back as far as Proxmox keeps them, even before Labsight was installed. Storage use is recorded by Labsight, and Proxmox's RRD (up to a year) fills in the time before that. A backup datastore on a NAS shows the whole NAS volume there, because that is what Proxmox sees; its own size is under PBS.

Housekeeping runs by itself: rollups every hour, a consistent copy to `history-backup.db` at 00:45 (back up that file, not the live one) and a VACUUM at 03:30. A damaged `history.db` is moved aside on start and a new one begins. Tune or turn it off with the `history:` block (see the example); `history: {enabled: false}` stops recording but keeps the Proxmox charts.

## Backup

Back up `.env`, `config/`, `notes/`, the `caddy_data` volume and the `dash_data` volume (2FA, passkeys, layout, alert state, and `history-backup.db`):
```bash
docker run --rm -v labsight_caddy_data:/d -v "$PWD":/b alpine tar czf /b/caddy_data.tgz -C /d .
```
The code itself is in git.

## Configuration reference

See [`config/config.example.yaml`](config/config.example.yaml) and [`.env.example`](.env.example). Leave out any section you don't use and that page shows "not connected". Alerts are worked out from:
- unreachable sources
- quorum, node and HA state
- failing replication jobs and failed tasks in the last 24 h
- storage above 85 %
- backups older than `max_backup_age_hours`
- restarting or unhealthy containers
- offline UniFi devices
- a UPS (UniFi or NUT) on battery, low, overloaded, switched off or asking for a new battery
- services that are down
- websites that are down, expiring certificates or domains, missing redirects or security headers
- labsight-mcp unreachable or repeated failed tokens

Acknowledged and silenced alerts are listed separately and don't notify (see Notifications).

## Develop

```bash
pip install -r requirements-dev.txt
ruff check .          # lint
pytest -q             # smoke tests (demo mode)

# run locally with sample data on http://127.0.0.1:8000
DASH_DEMO=true DASH_COOKIE_SECURE=false DASH_USERNAME=dev \
DASH_PASSWORD_HASH="$(python -c 'from argon2 import PasswordHasher;print(PasswordHasher().hash("dev-password-123"))')" \
DASH_CONFIG=config/config.example.yaml DASH_NOTES_DIR=notes uvicorn app.main:app --reload
```

CI runs lint, tests, a JavaScript syntax check, compose validation and a Docker build with a start-up check on every push and pull request.

## Project files

- [CHANGELOG.md](CHANGELOG.md): release history
- [SECURITY.md](SECURITY.md): how to report a vulnerability
- [LICENSE](LICENSE): MIT
- [Third-party licenses](app/static/vendor/LICENSES.txt): Cytoscape.js and dagre (MIT) and the JetBrains Mono font (OFL), used by the Topology page
