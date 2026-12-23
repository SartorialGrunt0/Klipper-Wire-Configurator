# Klipper Wire Configurator

Klipper Wire Configurator (KWC) is a web-based tool for inspecting, creating, and editing Klipper configuration files with an intuitive graphical interface. It simplifies configuration management by providing visual tools to view links between files, see communication paths, add components and features from the official reference, validate settings in real-time against the klipper runtime, and apply changes directly to your printer configuration files. The software runs locally on your SBC and is completely free and open-source under the GPL3 license.

Special thanks to the Klipper, Mainsail, Moonraker, Fluidd, and other teams whose work was heavily referenced for this project.

## Table of contents

- [Features](#features)
- [Installing](#installing/uninstalling)
- [Troubleshooting](#troubleshooting)
- [Security](#security)
- [Development](#development)
- [Environment variables](#environment-variables)

## Features

### Visual Tools

- View your printer's hardware as interactive cards and connection wires.
- Add any Klipper component or feature directly from the official Config Reference documentation.
- Import example configurations organized by board type (Mainboard, Toolhead, Probe, Expander).
- Delete, modify, or reposition components using drag-and-drop interactions.
- Auto-detect and manage USB, UART, and CAN communications with ID detection.

### Configuration Management

- See validation warnings and errors in real-time as you edit to catch mistakes before they cause runtime failures.
- Review a side-by-side diff of your changes before exporting or applying them to your printer.
- Save and apply configuration updates directly.
- Edit files in Text View with multi-file fuzzy search, per-line error highlighting, and traditional config management.

### Advanced Features

- Create, manage, and simulate macros that reflect your printer configuration.
- Add an AI assistant that references official Klipper documentation, Config Reference excerpts, and your current config with explicit review and approval before applying ([read about it](docs/AI_CHAT.md)).
- Build, download, and flash Katapult and Klipper firmware directly from the UI.

### Graphical UI

<img src="images/Graph_UI.png" width="100%">
<div style="height: 45%;"></div>

#### Side Menu

<img src="images/Side_Menu.png" width="25%">
<div style="height: 25%;"></div>

#### Live Errors

<img src="images/Live_Errors.png" width="25%">
<div style="height: 25%;"></div>

#### Diff Checking

<img src="images/Diff_Menu.png" width="67%">
<div style="height: 67%;"></div>

### Text UI

<img src="images/Text_UI.png" width="45%">
<div style="height: 45%;"></div>

### Macro Designer

<img src="images/Macro_Designer.png" width="65%">
<div style="height: 45%;"></div>

### Firmware Flash Tool

<img src="images/Flash_Tool.png" width="65%">
<div style="height: 45%;"></div>

### AI Chat

<img src="images/AI_Chat.png" width="100%">
<div style="height: 45%;"></div>

## Prerequisites

- Raspberry Pi OS or another linux distribution. Must be bookworm or newer. 
- Python 3.10+
- Git and internet access for the initial install.
- Klipper
- Moonraker
- Mainsail/Fluidd
- Katapult (optional)

## Installing/Uninstalling

### Install

On your Raspberry Pi:

```bash
cd ~
git clone https://github.com/SartorialGrunt0/Klipper-Wire-Configurator.git
cd Klipper-Wire-Configurator
bash scripts/install.sh
```

Run **without sudo** — the installer escalates internally wherever needed (apt, systemd, and writes into the Moonraker config dir). `sudo bash scripts/install.sh` resets `$HOME` to `/root`, so the Moonraker config directory isn't found, the update_manager/Mainsail sidebar setup is silently skipped, and the app installs into `/root` instead of your user's home. If you do run it with sudo anyway, the installer detects this and re-runs itself as your real user. (`curl ... | sudo bash` can't recover the invoking user and is rejected outright.)

Note: On 32-bit Raspberry Pi OS (`armv7` / `armhf`), the installer automatically uses the distro `nodejs` package.
A successful install ends by checking the service health and printing the installer log path under `/tmp/klipper-wire-configurator-install-*.log`.

### Mainsail sidebar link

If you are using Mainsail the installer adds a **KWC** entry to Mainsail's custom navigation — it writes `navi.json` into the `.theme` folder inside the Klipper config directory (`~/printer_data/config/.theme` on kiauh installs). The link opens `http://<this-host>:8099` in a new tab, positioned below Machine. Re-running the installer (or `--uninstall`) adds/removes only the KWC entry, leaving any other custom navigation entries untouched.

If using Fluidd or Octoprint, proceed to http://{your_ip_here}:8099 

### Moonraker update_manager

The installer automatically registers KWC with Moonraker's update manager when it finds a `moonraker.conf` (kiauh layout: `~/printer_data/config/moonraker.conf`): it writes a dedicated `klipper-wire-configurator-update.cfg` include file (same pattern as obico's) and adds `[include klipper-wire-configurator-update.cfg]` to the config. Updates then appear in Mainsail/Fluidd's update manager. Uninstall removes the include file and line.

To manage it manually instead, add the following section to `moonraker.conf`:

```ini
[update_manager klipper-wire-configurator]
type: git_repo
channel: dev
path: ~/Klipper-Wire-Configurator
origin: https://github.com/SartorialGrunt0/Klipper-Wire-Configurator.git
primary_branch: main
virtualenv: ~/Klipper-Wire-Configurator/venv
requirements: backend/requirements.txt
managed_services: klipper-wire-configurator
info_tags:
	desc=Klipper Wire Configurator
```

### Uninstall

If you installed into `~/Klipper-Wire-Configurator`:

```bash
bash ~/Klipper-Wire-Configurator/scripts/install.sh --uninstall
```

## Troubleshooting

### Service checks

```bash
sudo systemctl status klipper-wire-configurator
sudo systemctl restart klipper-wire-configurator
sudo journalctl -u klipper-wire-configurator -f
```

- If the installer fails or the app does not start, review the log path printed at the end of the install. Logs are written under `/tmp/klipper-wire-configurator-install-*.log`.
- Use the exact repo directory name that exists on disk for uninstall commands, Moonraker paths, and manual installer reruns.
- If Moonraker reports `Unit klipper-wire-configurator.service not found`, rerun the installer once from the repo root to migrate older user-service installs.
- If Moonraker reports untracked files under `frontend/public/reference/` that would be overwritten, remove that directory once inside the installed repo and retry the update.
- If the Flash dialog reports that it received HTML instead of JSON, the frontend bundle is newer than the backend service. Rerun the installer or restart the `klipper-wire-configurator` service from the updated repo.

## Security

KWC follows Moonraker's trusted-LAN posture: no login, no accounts, no TLS
by design. The one key-gated surface is the MCP endpoint
(`POST /api/mcp`): with no keys defined it behaves as it always has; after
you create a key in the gear menu (Security → Manage Keys), external MCP
clients must authenticate with `Authorization: Bearer *** Keys are plaintext on disk
(owner-only, `0600`), shown **once** at creation or rotation and never
re-displayable by design — lost a key, use **Replace** in the dialog. The web app itself never
authenticates, so a key can never lock you out. Environment knobs:
`KWC_MOONRAKER_API_KEY`, `KWC_EXTRA_CONFIG_DIRS`, `KWC_ALLOWED_HOSTS`.
Full threat model, implemented hardening, and key recovery:
[SECURITY.md](SECURITY.md).

## Development

Use this when you want backend and frontend running in separate terminals.

If you want to install or update a non-`main` branch, either check out that branch first and rerun the installer from that repo, or set `KWC_GIT_REF` explicitly:

```bash
cd ~/Klipper-Wire-Configurator
git checkout your-branch
git pull --ff-only
bash scripts/install.sh
```

```bash
KWC_GIT_REF=your-branch bash scripts/install.sh
```

### Backend

```bash
cd backend
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Frontend

From the repository root in a second terminal:

```bash
cd frontend
npm install
npm run dev
```

After startup:

- Frontend: http://localhost:5173
- Backend: http://localhost:8099

## Environment variables

Selected runtime overrides read by the backend (all optional; security and AI-chat flags are documented in [SECURITY.md](SECURITY.md) and [docs/AI_CHAT.md](docs/AI_CHAT.md)):

| Variable | Purpose | Default |
| --- | --- | --- |
| `KWC_KLIPPER_DIR` | Klipper checkout whose `docs/` are served by the docs tools and reference viewer | common install paths (`~/klipper`, `/home/pi/klipper`, `/usr/share/klipper`) |
| `KWC_LAYOUT_DIR` | State directory for `layout.json`, `settings.json`, API keys, flash profiles, acknowledgements and aliases | `~/.config/klipper-wire-configurator` |
| `KWC_MOONRAKER_URL` | Moonraker base URL | `http://127.0.0.1:7125` |
| `KWC_KLIPPER_SOCKET` | Klipper Unix API socket path | `/tmp/klippy_uds`, `~/printer_data/comms/klippy.sock` |
| `KWC_KLIPPER_SERVICE` | systemd service name for Klipper control | `klipper` |
| `KWC_KLIPPY_LOG` | `klippy.log` path used for error extraction | `~/printer_data/logs/klippy.log` |
| `KWC_KLIPPER_PATH` | Klipper firmware checkout path (flash target) | `~/klipper` |
| `KWC_KATAPULT_PATH` | Katapult firmware checkout path (flash target) | `~/katapult` |
| `KWC_MINIMAL_PROMPT` | Any non-`0` value sends only the tool list in AI chat (experiment gate) | off |
| `KWC_NO_SYSTEM` | Any non-`0` value sends no system content at all in AI chat (experiment gate) | off |
| `KWC_EDIT_APPROVAL_TIMEOUT` | Seconds before a pending edit approval times out | `90` |
| `KWC_FLASH_DEBUG` | Set `1` for DEBUG-level logging in `backend/flash.log` | off |
| `KWC_PORT` | Backend HTTP port (also used by the Mainsail sidebar link) | `8099` |
| `KWC_RELOAD` | Set `1` to enable uvicorn auto-reload (dev only; splits the in-process chat stop/session registries) | off |
