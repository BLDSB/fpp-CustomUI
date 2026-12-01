# FPP Custom Web UI

A mobile-friendly, password-protected control panel for [Falcon Pi Player](https://www.falconchristmas.com/). Runs on the same Raspberry Pi as FPP and gives you a clean, easy-to-use interface for managing your light show from any device on your network.

---

## Features

- **Controls** — one-click play buttons for all FPP playlists and sequences
- **Custom Color** — per-zone color picker across up to 15 pixel overlay zones
- **Scenes** — save named color combinations across multiple zones and recall them instantly
- **Scheduler** — view, create, and edit FPP schedule entries including solar-time events
- **Settings** — customize site name, colors, background, and zone display names
- **Show tools** — skip tonight's show, pause the schedule for a while, run a playlist for a set time, and a one-tap "check my show" before the evening
- **Staff PIN** — an optional second PIN that opens Controls, Color and Effects only
- **Activity log** — who signed in and what was changed, and when
- **BLD Remote** — optional remote monitoring through the BLD portal: status, health alerts, restarts and updates, and settings backups
- **PIN management** — change your 4-digit PIN from the Settings page
- **Port 80 access** — available at `http://<pi-ip>/CustomUI` alongside the standard FPP UI
- **Per-deployment URL** — rename the path for each install, e.g. `http://<pi-ip>/cityname`

---

## Requirements

- Raspberry Pi running **FPP 9.x or later** (tested on FPP 9.5)
- Python 3.9 or higher (pre-installed on all FPP OS images)
- Must run **on the same Pi as FPP**

---

## Installation via FPP Plugin Manager (recommended)

1. In FPP go to **Content → Plugins**
2. In the search box, paste the URL below and click **Get Plugin Info**:
   ```
   https://raw.githubusercontent.com/BLDSB/fpp-CustomUI/main/pluginInfo.json
   ```
3. Click **Install**
4. Watch the progress popup until it finishes
5. Open `http://<pi-ip>/CustomUI` from a device on the same network and choose a 4-digit PIN (first-run setup)

> Lost the PIN? Run `sudo bash fpp_reset_pin.sh` on the controller to start first-run setup again.

---

## Manual Installation

```bash
cd /home/fpp
git clone https://github.com/BLDSB/fpp-CustomUI.git fpp-CustomUI
cd fpp-CustomUI
bash scripts/setup.sh
```

The setup script will:
- Create a Python virtual environment and install dependencies
- Generate a `.env` file with random secrets
- Leave the PIN unset so first-run setup asks for one
- Install and start the `fpp-ui` systemd service
- Configure the Apache reverse proxy at `/CustomUI` (renameable — see below)

---

## Accessing the UI

| URL | Notes |
|-----|-------|
| `http://<pi-ip>/CustomUI` | Port 80, alongside the FPP UI (recommended) |
| `http://<pi-ip>:5000` | Direct Flask port (always available) |

### Changing the URL path

Every install starts at `/CustomUI` and can be renamed per deployment — a city
project at `http://<pi-ip>/cityname`, a bank at `http://<pi-ip>/bankname`. There
are three ways to set it:

1. **During first-run setup** — after choosing a PIN, the setup page asks for a
   name. Leave it blank to stay on `/CustomUI`.
2. **Settings → Web Address** — change it later from the UI. The browser is
   moved to the new address automatically.
3. **Over SSH:**
   ```bash
   sudo fpp-ui-set-path cityname
   ```

Names may use 1–32 letters, numbers, hyphens or underscores. Paths used by FPP
itself (`api`, `playlist`, `settings`, …) are refused, since mounting over one
would break the stock FPP interface.

The choice is stored as `UI_PATH` in `.env` and survives `git pull` upgrades.
Changing the path is immediate and the old address stops working — update any
bookmarks, saved shortcuts, or kiosk start pages. Port 5000 is unaffected and
always reachable, which is the way back in if a rename goes wrong.

---

## Environment Variables

All settings live in `.env` (created automatically during install). The `.env.example` file documents each variable.

| Variable | Description |
|----------|-------------|
| `SECRET_KEY` | Flask session secret — auto-generated |
| `ADMIN_PASSWORD_HASH` | Bcrypt hash of the admin password — set during install |
| `FPP_BASE_URL` | FPP REST API base URL (default: `http://localhost/api`) |
| `INTERNAL_TOKEN` | Token for internal FPP playlist callbacks — auto-generated |
| `UI_PATH` | URL path this install is served at (default: `CustomUI`) — see [Changing the URL path](#changing-the-url-path) |

---

## FPP Setup: Pixel Overlay Models

The Custom Color and Scenes pages work with FPP's **Pixel Overlay Models**. Create models named `Zone 1` through `Zone 15` (and optionally `All`) in FPP under **Content Setup → Pixel Overlay Models**. The Settings page lets you rename or hide zones that don't apply to your setup.

---

## Updating

**Via plugin:** go to FPP → Content → Plugins → Installed Plugins → Check for Updates.

**Manually:**
```bash
cd /home/fpp/fpp-CustomUI
git pull
sudo bash fpp_install.sh
```

---

## Versions and upgrade testing

The bottom of the Settings page shows the build, for example
`Version 1.1.0 (ce8100a)`: the release number from the `VERSION` file, then the
git commit.

**Releasing:** raise the number in `VERSION` in the pull request, then tag the
merged commit on `main` (`git tag v1.1.0 <commit>`, `git push origin v1.1.0`).
`v1.0.0` is the last build without a version on its Settings page.

**Loading an old release on a test controller.** Uninstall the plugin in FPP
first, so no newer database or settings are left behind. Uninstalling also ends
the remote access tunnel, and the new install has a new master PIN. Then, over
SSH as `fpp`:

```bash
cd /home/fpp/media/plugins
git clone https://github.com/BLDSB/fpp-CustomUI.git fpp-CustomUI
cd fpp-CustomUI
git reset --hard v1.0.0
sudo bash fpp_install.sh
```

Use `git reset`, not `git checkout <tag>`: the controller has to stay on `main`
or the later `git pull` fails.

**Testing the upgrade.** On the old release, set up scenes, zone names,
schedules, saved colors and a logo, and download a backup. Upgrade from FPP →
Content → Plugins → Check for Updates. Then confirm the new version on the
Settings page, that the data is still there, and that a scheduled show runs.

---

## Troubleshooting

**View logs:**
```bash
sudo journalctl -u fpp-ui -f
# or
tail -f /home/fpp/fpp-CustomUI/fpp-ui.log
```

**Restart the service:**
```bash
sudo systemctl restart fpp-ui
```

---

## Compatibility

Tested on FPP 9.5.3, Raspberry Pi 4, Raspberry Pi OS (Debian 12).
