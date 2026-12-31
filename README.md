<div align="center">

<img src="docs/icon.png" alt="VPN Tool icon" width="96">

# VPN Tool for Ivanti Secure Access

**One command to connect Ivanti VPN with your TOTP code, keep the internet working over Wi-Fi, and reconnect automatically when the VPN drops.**

[![Latest release](https://img.shields.io/github/v/release/Ma7amed/ivanti-vpn-tool?label=release&color=d97757)](https://github.com/Ma7amed/ivanti-vpn-tool/releases/latest)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6)
![Python](https://img.shields.io/badge/python-3.9%2B-3776AB)
[![License](https://img.shields.io/github/license/Ma7amed/ivanti-vpn-tool)](LICENSE)
[![Downloads](https://img.shields.io/github/downloads/Ma7amed/ivanti-vpn-tool/total?color=2ea44f)](https://github.com/Ma7amed/ivanti-vpn-tool/releases)

<br>

<a href="https://github.com/Ma7amed/ivanti-vpn-tool/releases/latest/download/vpn.exe">
  <img src="https://img.shields.io/github/v/release/Ma7amed/ivanti-vpn-tool?label=Download%20vpn.exe&style=for-the-badge&logo=windows&logoColor=22252B&labelColor=FFC83D&color=22252B" alt="Download vpn.exe" height="44">
</a>

### Download

<table>
  <tr>
    <th></th>
    <th>File</th>
    <th>Needs</th>
  </tr>
  <tr>
    <td><b>App</b> <sub>(recommended)</sub></td>
    <td><a href="https://github.com/Ma7amed/ivanti-vpn-tool/releases/latest/download/vpn.exe">vpn.exe</a></td>
    <td>nothing — uses your Python if you have one, for a faster start</td>
  </tr>
  <tr>
    <td><b>Script</b></td>
    <td><a href="https://github.com/Ma7amed/ivanti-vpn-tool/releases/latest/download/vpn.py">vpn.py</a></td>
    <td>Python 3.9+ · then run <code>python vpn.py install</code></td>
  </tr>
</table>

<sub>Windows 10 / 11 (x64) · links always give the latest version ·
<a href="https://github.com/Ma7amed/ivanti-vpn-tool/releases/latest">release notes</a> ·
<a href="https://github.com/Ma7amed/ivanti-vpn-tool/releases">all releases</a></sub>

<br><br>

**Double-click `vpn.exe` → press <kbd>Y</kbd> → from now on: <kbd>Win</kbd> + <kbd>R</kbd>, type `vpn`, <kbd>Enter</kbd>.**

<br>

<img src="docs/screenshot.png" alt="VPN Tool live status screen" width="720">

</div>

---

## Why

Connecting to an Ivanti (Pulse Secure) VPN that uses a one-time code usually means: open Ivanti, click Connect, click Proceed, open your authenticator, copy the code, paste it, wait — and then lose internet access while the tunnel is up. When the VPN drops, you do it all again.

**VPN Tool does all of that for you** — press `Win + R`, type `vpn`, done.

## Features

| | |
|---|---|
| 🔐 **Hands-free login** | Presses *Connect* and *Proceed*, generates the TOTP code itself and submits it. Works with Ivanti's **Classic** and **New-UX** interfaces (auto-detected). |
| 🌐 **Internet keeps working** | Adds split-tunnel routes so public traffic goes over Wi-Fi while company traffic stays on the VPN. Routes are added *before* connecting, so there is no gap. |
| 🔁 **Watch & auto-reconnect** | Optional watch mode re-checks every 10 s, reconnects when the VPN drops and restores routes after network changes. |
| 🛡️ **Account-lockout protection** | One code per automatic retry, growing back-off (1 → 15 min) and a hard stop after failed logins — it never hammers your account. |
| 📴 **Offline aware** | No internet or VPN server unreachable? It waits instead of failing login attempts. |
| 🧰 **Handles Ivanti quirks** | Missing token box, "session already running", stuck *Connecting*, Ivanti not running — detected and fixed automatically (restart, replace session, …). |
| ⌨️ **Doesn't steal your keyboard** | Ivanti pop-ups are handed back to the app you were typing in within ~50 ms. |
| 👥 **Multiple connections** | Pick your connection once; it is remembered (with a few seconds to change it). Never touches the others. |
| 📺 **Live status screen** | A fixed header, one line per item (VPN / Routes / Internet / Watch) and the recent events — no endless scrolling. Full details go to a log file. |
| ⬆️ **Self-updating** | `vpn update` pulls the latest version from this repository. |

## Requirements

- Windows 10 or 11 with **Ivanti Secure Access Client** (Pulse Secure) installed and your connection already set up
- Administrator rights for the commands that change routes or read Ivanti's window (Windows will ask); the others start without
- Your authenticator's **TOTP secret** (see [First run](#first-run))
- **Python 3.9+** — *only* if you use `vpn.py`; the `vpn.exe` build needs nothing

## Installation

### Option A — `vpn.exe` (recommended, no Python needed)

1. Download **[`vpn.exe`](https://github.com/Ma7amed/ivanti-vpn-tool/releases/latest/download/vpn.exe)** — this link always gives the latest version.
2. Double-click it. It asks **"Set up Win+R → vpn?"** — press **Y**.
3. Done: from now on press `Win + R`, type **`vpn`**, press Enter. You can delete the downloaded copy.

What the setup puts on your PC:

| | |
|---|---|
| `vpn.exe`, `vpnoff.exe` in `%LOCALAPPDATA%\Microsoft\WindowsApps` | a tiny launcher (35 KB) — opens the tool **straight in Windows Terminal**, no black console window; as administrator only for the commands that need it. `vpn update` keeps it up to date |
| `%LOCALAPPDATA%\VPNTool\vpn.py` | if you have **Python 3.8+**: the tool runs with your Python — the fastest start (packages are installed once) |
| `%LOCALAPPDATA%\VPNTool\vpn-core.exe` | if you don't have Python: a copy of `vpn.exe` |

### Option B — Python script (for people who prefer the source)

1. Download **[`vpn.py`](https://github.com/Ma7amed/ivanti-vpn-tool/releases/latest/download/vpn.py)** (always the latest) into a folder you keep, e.g. `C:\Tools\vpn`.
2. In that folder run, once:
   ```bat
   python vpn.py install
   ```

Then press `Win + R` → **`vpn`**. Missing Python packages (`pywinauto`, `pyotp`, `keyring`) are installed automatically on the first run.

> `vpn install` also finds an **older VPN tool** in your home folder (`vpn.bat`, `vpn.py`, shortcuts …), offers to back it up and moves it out of the way — otherwise `Win + R` would keep starting the old one.

## First run

On the first connect the tool asks for your **TOTP secret** — the permanent key behind the 6-digit codes:

1. In the Chrome *Authenticator* extension: **Settings → Backup → Download backup file**
2. Copy the text after `secret=` (e.g. `JBSWY3DPEHPK3PXP`) and paste it when asked
3. Delete the backup file

The secret is stored in **Windows Credential Manager** (per user), never in a file. You can re-enter it any time with `vpn setup`.

## Usage

| Command | What it does | Admin |
|---|---|:-:|
| `vpn` | Connect if needed, add routes, check the internet — then offer to keep watching | ✔ |
| `vpn watch` | Same, then go straight into watch & auto-reconnect | ✔ |
| `vpn routes` | Only add the split-tunnel routes | ✔ |
| `vpn off` / `vpnoff` | Remove the routes again | ✔ |
| `vpn setup` | Save / replace the TOTP secret | |
| `vpn profile` | Choose which Ivanti connection to use | |
| `vpn config` | Change settings (they stay when you update) | |
| `vpn install` | Create the `Win + R` launchers (`vpn`, `vpnoff`) | |
| `vpn update` | Update to the latest version from GitHub | |
| `vpn rollback` | Go back to the version before the last update | |
| `vpn report` | Collect a bug report zip (private details removed) | ✔ |
| `vpn inspect` | Dump the Ivanti window controls (for troubleshooting) | ✔ |
| `vpn help` | Show the command list | |

All commands work from `Win + R`, `cmd` and PowerShell.

### The live screen

```
  VPN TOOL   v20261231.6
             connect + split-tunnel
             github.com/Ma7amed/ivanti-vpn-tool
  ───────────────────────────────────────────────────────────

  status
  ├ ● Routes    51 routes via Wi-Fi · 192.168.1.1 · already in place
  ├ ● Internet  Reachable via Wi-Fi · 47 ms
  ├ ● VPN       Connected · Juniper Networks Virtual Adapter   12s
  └ ● Watch     connected · up 2h 13m · session ends 20:19 · 1 reconnect

  recent
  │ 12:17:38  ● VPN dropped - reconnecting
  └ 12:19:19  ● Back online after 1m 41s

  esc to stop · r to redraw · t to change colour · c for a new session
```

`Esc` stops · `R` redraws · `T` changes the colour · `C` twice gets a new session · `U` twice installs an update (when there is one) · the window title shows the state too.

## How it works

```
 ┌───────────────┐   1. routes first    ┌──────────────────────────────┐
 │   vpn (you)   │ ───────────────────▶ │ Windows route table          │
 └──────┬────────┘                      │ public IPs → Wi-Fi gateway   │
        │ 2. UI Automation              └──────────────────────────────┘
        ▼   (reads & presses controls by name — no mouse, no screen images)
 ┌──────────────────────────┐  Connect → Proceed → TOTP code → Connect
 │ Ivanti Secure Access app │ ─────────────────────────────────────────▶ VPN up
 └──────────────────────────┘
        │ 3. checks: tunnel adapter up · routes in place · 8.8.8.8 via Wi-Fi
        ▼
   watch mode: every 10 s → reconnect / re-route when needed
```

- **Login** uses Windows UI Automation to read Ivanti's controls by name and ID and press them directly — the windows don't need to be visible or focused.
- **Codes** are generated locally from your secret (RFC 6238 TOTP), exactly like your authenticator app.
- **Routes**: all public IPv4 space (51 prefixes) goes via your Wi-Fi gateway; private ranges (10/8, 172.16/12, 192.168/16, …) and anything in `keep_on_vpn` (`vpn config`) stay on the VPN.

## Configuration

Run **`vpn config`**: a list of the settings. `↑`/`↓` choose, `Enter` changes, `D` goes back to the default, `Esc` closes. Changes are saved at once and count from the next start of `vpn`. They stay when you update (they are in `%APPDATA%\VPNTool\config.txt`, a plain text file with `name = value` lines).

| Setting | Default | Meaning |
|---|---|---|
| `keep_on_vpn` | none | Company **public** networks that must go through the VPN, e.g. `203.0.113.0/24, 198.51.100.7` |
| `watch_interval` | `10` | Seconds between checks in watch mode |
| `session_warn_minutes` | `10` | Warn this long before the server ends the session |
| `on_existing_session` | `replace` | "Session already running": `replace` the old one, or `keep` it and cancel |
| `ivanti_ui` | `auto` | `classic` / `newux` to force Ivanti's UI mode |
| `routes_before_connect` | `yes` | Add routes before connecting (no internet gap) |
| `minimize_ivanti` | `yes` | Minimize Ivanti's window once connected |
| `focus_guard` | `yes` | Hand the keyboard back when Ivanti grabs it |
| `test_versions` | `no` | `yes` = also get versions that are still being tested (pre-releases) |
| `proxy` | none | e.g. `http://proxy:8080`, for updates and first-run installs |

The lockout protection is fixed on purpose: watch mode stops after 2 failed logins with a code within an hour, counted across windows and restarts.

Per-user choices (selected connection, *keep watching* answer) live in `%APPDATA%\VPNTool\vpn_settings.json`; the log is `%APPDATA%\VPNTool\vpn.log`.

## Updating

```bat
vpn update
```

Downloads the latest `vpn.py` (or `vpn.exe`) from this repository, shows what changed and keeps the previous version as `vpn.py.bak`. Prefer downloading by hand? Run the new `vpn.exe` once — it offers to replace your Win+R copy. The tool looks for updates at every start and every 4 hours while watching. When one is out, the watch screen has an **Update** line: press `U` to see what's new and `U` again to install it — same window, the VPN stays connected.

Problems after an update? `vpn rollback` brings the previous version back, and that update isn't suggested again.

## Troubleshooting

**Reporting a problem:** open the Ivanti window where it got stuck, run `vpn report`, and attach the zip from your Downloads folder to an [issue](https://github.com/Ma7amed/ivanti-vpn-tool/issues). Connection names, servers, addresses, user and PC names and codes are replaced automatically — please still look through it before sharing.

<details>
<summary><b><code>Win + R → vpn</code> still starts an old tool</b></summary>

Run `vpn install` again — it detects old `vpn.*` files in your home folder and offers to back them up. To see what Windows starts, run `where vpn` in cmd.
</details>

<details>
<summary><b>The token is rejected</b></summary>

Check that the code printed by `vpn setup` matches your authenticator **at the same moment**. If not, the secret is wrong — or your PC clock is off: *Settings → Time & language → Sync now*.
</details>

<details>
<summary><b>Boxes / odd symbols instead of ✻ ⎿ ❯</b></summary>

Use **Windows Terminal** (*Settings → Startup → Default terminal application → Windows Terminal*). The old console font lacks these symbols; the tool falls back to plain ones there.
</details>

<details>
<summary><b>It stops with "can't find '&lt;name&gt;' in the Ivanti list"</b></summary>

Run `vpn profile` to pick the connection again, then `vpn inspect` and open an [issue](https://github.com/Ma7amed/ivanti-vpn-tool/issues) with the output if it persists.
</details>

<details>
<summary><b>Can it connect without the Ivanti app (OpenConnect, pulselauncher)?</b></summary>

Not on servers that require **Host Checker** plus a secondary token: `pulselauncher.exe` does not support secondary authentication and OpenConnect does not support Host Checker in Pulse mode. Driving the official client is the reliable way.
</details>

## Security & privacy

- The TOTP secret is kept in **Windows Credential Manager**, never written to disk by the tool.
- Nothing is sent anywhere except to your VPN server (by Ivanti) and, for `vpn update`, to GitHub.
- Storing the secret on the same laptop turns two factors into one — anyone who can use your Windows session can connect. **Check your organisation's policy** before using automated login or split tunneling.

## Contributing

Issues and pull requests are welcome. When reporting a UI problem, please attach the output of `vpn inspect` (it contains control names only — no passwords or codes).

## Disclaimer

This is an independent project, **not affiliated with or endorsed by Ivanti**. "Ivanti" and "Pulse Secure" are trademarks of their respective owners. Use at your own risk and in line with your organisation's IT policies.

## License

[MIT](LICENSE) © Ma7amed
