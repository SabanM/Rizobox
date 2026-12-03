# Rizobox soil sensor logger (Raspberry Pi)

A desktop app for the Pi that reads the 6 soil probes (temperature, moisture, EC) from the
**JDRK / Renke RS-XZJ-100 Environment Monitor Host** over Ethernet. It shows the readings live, appends them to
`data/sensors/YYYY-MM-DD.csv` inside this repo folder (a new file starts each day), and commits and
pushes them to GitHub.

## Files

| File | What it is |
|---|---|
| `rizobox_logger.py` | The app (window in `ui/index.html`, shown by Chromium). Refreshes every 5 s; **Save & Sync** saves one row and uploads |
| `config.json` | Connection settings and which channel/field holds each value. **Edit this** |
| `host_push.py` | Receives and decodes the data the host pushes over Ethernet |
| `modbus_scan.py` | Prints the host's raw registers so you can match them to the screen |
| `config_direct_sensors.json` | Alternative config for reading the probes directly, without the host |
| `install.sh` | One-time setup: installs packages, creates a venv, adds the desktop icon |
| `run.sh` | Starts the app (the desktop icon calls this). Errors go to `app.log` |

## Updating

The Pi folder is a git clone of https://github.com/SabanM/Rizobox. To get the latest version:

```bash
cd ~/Documents/rizobox-logger && git pull
```

Your own `config.json` is not tracked by git, so pulling never overwrites it. New default settings
arrive in `config.default.json`; compare with `diff config.default.json config.json`.

## 1. Install on the Pi

Copy this folder to the Pi (for example `~/rizobox-logger`), then:

```bash
cd ~/rizobox-logger
bash install.sh
```

Log out and back in once so your user can open the serial port. A **Rizobox Sensors** icon (`~/Desktop/rizobox-logger.desktop`)
appears on the desktop and in the menu (Science / Utility). If the desktop asks, choose
"Execute".

To start it automatically at login:
`mkdir -p ~/.config/autostart && cp ~/.local/share/applications/rizobox-logger.desktop ~/.config/autostart/`

## 2. Connect the host over Ethernet

The host does **not** answer Modbus requests with live data. Instead it connects by itself, as a
TCP client, to a server at **192.168.0.30, port 2404** and pushes its readings there. The Pi plays that
server, so the Pi needs the address 192.168.0.30 on its Ethernet port. The host itself is 192.168.0.7.

Make the address permanent (Raspberry Pi OS Bookworm, NetworkManager):

```bash
nmcli con show                                   # find the wired connection name
sudo nmcli con mod "Wired connection 1" +ipv4.addresses 192.168.0.30/24
sudo nmcli con up "Wired connection 1"
```

(`+ipv4.addresses` adds the address and keeps DHCP working if the cable also goes to a router.)
For a one-off test, `sudo ip addr add 192.168.0.30/24 dev eth0` does the same until the next reboot.

`config.json` uses `"mode": "host_push"`. The app listens on port 2404, acknowledges every frame, and
shows the latest real-time values. The USB/RS-485 adapter isn't used in this mode.

## 3. How the data is decoded

Worked out from captures, since there is no public spec (details in `host_push.py`):

* Frames look like DL/T 645: `68 addr 68 ctrl len data cs 16`, with every data byte +0x33.
  The host repeats each frame until the server sends it back with control code `0x20`.
* Frame type 3 = real-time values for channels 1–12. Each channel has 2 values: field 1 and field 2.
* Frame type 9 = stored history (every 30 min). The app writes it to `data/host_history.csv`, with
  timestamps from the **host's clock**, which is wrong at the moment (set it in the host menu).
* Probe *k* uses channels 2k-1 and 2k: channel 2k-1 has field 1 = temperature x0.1 °C and
  field 2 = moisture x0.1 %. Channel 2k is assumed to carry EC (field 1, µS/cm).
  **EC is unconfirmed** because it reads 0 in air. Check it with a probe in wet soil, and adjust
  `ec.field` / `ec.scale` in `config.json` if needed.

The old Modbus settings are kept in `config_modbus_rtu.json` and `config_direct_sensors.json`
(for reading the probes directly over USB, without the host). `modbus_scan.py` and `host_listen.py`
are diagnostic tools.

## 4. Pushing the data to GitHub

**Save & Sync** (and the automatic sync, every `sync.auto_sync_minutes`, default 60) runs:
`git add data/sensors` → `git commit` → `git pull --rebase` → `git push`.
The pull first brings in any code updates, so the Pi's data commits and code updates never block
each other. Only files under `data/sensors` are committed by the app.

The Pi needs permission to push. Use a **deploy key**, an SSH key that only works for this one repo.
Do this once on the Pi:

```bash
ssh-keygen -t ed25519 -C "rizobox-pi" -f ~/.ssh/rizobox_deploy -N ""
cat ~/.ssh/rizobox_deploy.pub
```

1. On GitHub open **SabanM/Rizobox → Settings → Deploy keys → Add deploy key**.
2. Paste the line printed above, give it a title (e.g. "Rizobox Pi") and tick **Allow write access**.
3. Back on the Pi:

```bash
cat >> ~/.ssh/config <<'CFG'
Host github.com
    IdentityFile ~/.ssh/rizobox_deploy
    IdentitiesOnly yes
CFG
ssh -T git@github.com            # answer "yes"; it should greet you with the repo name
cd ~/App/rizobox-logger
git remote set-url origin git@github.com:SabanM/Rizobox.git
git config user.name "Rizobox Pi"
git config user.email "rizobox-pi@users.noreply.github.com"
```

Then press **Save & Sync** in the app. The status line should say "Pushed to GitHub".

Note: while the repository is public, the sensor data is public too. Making it private
(Settings → General → Danger Zone) doesn't change anything above, because the deploy key also works for pulls.

To sync to OneDrive or another cloud instead, set `"method": "rclone"` in `sync` and configure an rclone
remote (`rclone config`).

## 5. Daily use

* The window is a local web page (`ui/index.html`) that the app opens in a Chromium app window
  (no tabs or address bar). Closing the window stops the app within about 20 seconds.
  Set `"fullscreen": true` in `config.json` to open it fullscreen; **F11** toggles it too.
* Top row: the average, range and today's trend of each value across the probes. Below, one card
  per probe, refreshed every `poll_interval_s` seconds (no saving). The chip shows its state:
  green **Live**, orange **Check** (the reason is shown under its name), grey **Waiting**.
* For the intended look, install the Inter font once: `sudo apt install fonts-inter`
  (`install.sh` does it).
* `python3 rizobox_logger.py --no-window` runs the logger without opening a window; open
  http://127.0.0.1:8765 in any browser on the Pi to see it (`ui_port` in `config.json` changes the port).
* **Save & Sync** saves the current reading as one row and pushes to GitHub.
* With `auto_save_minutes` > 0 (default 10) the app also saves on its own while it is open, and pushes
  every `sync.auto_sync_minutes` (default 60). Set `auto_save_minutes` to 0 to save only when you press the button.
* Columns: `timestamp, s1_temp_C, s1_hum_pct, s1_ec_uScm, … s6_ec_uScm`. A blank cell means that value
  could not be read.

## Why the channels skip, and why humidity reads 0

**Skipped channels.** Each probe measures 3 values (moisture, temperature, EC), but a channel on this
host holds only 2 (it is built for temperature and humidity transmitters). So each probe takes two
channels: sensor 1 uses channels 1 and 2, sensor 2 uses 3 and 4, and so on. Channel 2 most likely shows
sensor 1's EC. Nothing is wrong with the wiring.

**Humidity 0.** The probe measures *soil volumetric water content*, not air humidity. In open air
it correctly reads 0 %. Sensor 6 shows 2.6 % probably because it was touched or sits on a damp surface.
To test, push a probe into moist soil or dip the tips in a glass of water: it should jump to tens of
percent (water is close to 100 %). EC reads 0 in air for the same reason.
