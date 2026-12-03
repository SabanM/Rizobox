# Rizobox soil sensor logger (Raspberry Pi)

A desktop app for the Pi that reads the 6 soil probes (temperature, moisture, EC) from the
**JDRK / Renke RS-XZJ-100 Environment Monitor Host** over Ethernet. It shows the readings live, appends them to
`~/Desktop/sensors/data/YYYY-MM-DD.csv` (a new file starts each day) and pushes the `sensors`
folder to OneDrive with rclone.

## Files

| File | What it is |
|---|---|
| `rizobox_logger.py` | The app (Tkinter). Refreshes every 5 s; **Save & Sync** saves one row and uploads |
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

## 4. OneDrive sync with rclone

The app runs `rclone copy --update ~/Desktop/sensors onedrive:Raspberry_Rizobox/sensors`. It uploads
new or changed files and **never deletes** anything on OneDrive.

Do this once on the Pi, at its desktop (you sign in in the Pi's browser; your password is never stored
in the app):

```bash
rclone config
```

1. `n` (new remote), name: **`onedrive`**
2. Storage type: **`onedrive`** (Microsoft OneDrive)
3. `client_id` and `client_secret`: leave blank. Region: **`global`**
4. Edit advanced config: `n`. Use web browser to authenticate: `y`
5. Sign in with your **@ubu.es** account in the browser window that opens
6. Choose **`onedrive`** ("OneDrive Personal or Business"), then pick your drive (usually item 0, "OneDrive")
7. Confirm with `y`, then `q` to quit

Check that it sees the folder (the "Documents" library in your URL is the root of your OneDrive for
Business):

```bash
rclone lsd onedrive:Raspberry_Rizobox
rclone copy --update ~/Desktop/sensors onedrive:Raspberry_Rizobox/sensors -v
```

If `lsd` shows the folder under a different path, change `sync.remote` in `config.json`.

**If the Pi has no screen**, run `rclone authorize "onedrive"` on a PC with rclone installed, sign in
there, and paste the token it prints when `rclone config` asks for it on the Pi (answer `n` at step 4).

**If the sign-in says "Need admin approval"**, the university blocks third-party apps on Microsoft 365.
Ask UBU IT to approve rclone, or to register an app and give you a client_id/secret for step 3.

## 5. Daily use

* The table refreshes every `poll_interval_s` seconds (no saving).
* **Save & Sync** saves the current reading as one row and uploads.
* With `auto_save_minutes` > 0 (default 10) the app also saves and syncs on its own while it is open.
  Set it to 0 to save only when you press the button.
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
