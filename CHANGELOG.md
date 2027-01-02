# Changelog

All notable changes. Versions are dates (`YYYYMMDD`, plus `.2`, `.3` … for extra releases on the same day); `vpn update` shows the entries newer than yours.

## [20270102] - 2027-01-02
- Watch mode no longer gives up when the server is down for a while (maintenance at night): after 5 failed tries it goes on every 15 minutes, as long as no login was sent
- Lockout protection: if Ivanti refuses the password or the account, that now counts like a failed code. Two within an hour and the tool stops
- A wrong PC clock is noticed before a code is sent: the tool says how far it's off instead of using up your tries

## [20270101.2] - 2027-01-01
- Fixed: reading the session time could take the keyboard away while you were writing. It counted a pause of 2 seconds as "idle", and repeated every minute when another window covered Ivanti. Now it waits for 30 idle seconds, gives the keyboard back in every case, stops after 3 tries, and says so under Recent when it used the mouse

## [20270101] - 2027-01-01
- `c` also works while the tool waits for the next try: it tries again at once. The bottom line says what `c` does at the moment
- Lid closed or screen off: noticed on more laptops (four Windows signals instead of one). If Ivanti's window still doesn't react, that no longer counts as a failed login: the tool doesn't give up after 5 tries, and tries again as soon as you're back
- Ivanti stuck before Connect could be pressed: it's restarted once, instead of waiting 300 seconds every time

## [20261231.6] - 2026-12-31
- Fewer updates: new versions are first published as test versions, and offered to everyone only once they have proved themselves. `vpn config` > test versions = yes gets them all at once
- An update no longer fails when a virus scanner or OneDrive has the new file open for a moment

## [20261231.5] - 2026-12-31
- A mistyped command no longer asks for administrator rights, and the help says which command it didn't know

## [20261231.4] - 2026-12-31
- Update from the watch screen: when a new version is out, an Update line stays in the status list. `u` shows what's new, `u` again installs it and carries on in the same window. The VPN stays connected, and Windows doesn't ask for administrator rights again
- If a new version doesn't start, the old one comes back by itself and that version isn't suggested again
- Looks for updates at every start and every 4 hours while watching (before: at a start, once a day at most). A release is only offered once its files are there

## [20261231.3] - 2026-12-31
- No administrator question any more for `vpn config`, `update`, `rollback`, `setup`, `profile`, `install` and `help`. It stays for the commands that change routes (`vpn`, `watch`, `routes`, `off`) and those that read Ivanti's window (`report`, `inspect`)
- `vpn update` now also updates the small Win+R launcher. This first time it happens by itself at the next start of `vpn`; no need to download vpn.exe again

## [20261231.2] - 2026-12-31
- `vpn config` is now a list in the terminal: arrow keys to choose, Enter to change, `d` for the default. Each setting is explained, mistakes are refused before they are saved. No Notepad and no `#` lines any more (a config.txt you already have still counts)

## [20261231] - 2026-12-31
- Only one window logs in and watches. A second `vpn` says so and offers to take over; the other one then stops watching, the VPN stays up. Before, two windows could both start a login after a drop
- Lockout protection counts failed codes across windows and restarts of the tool. After a failed one, a manual start sends one code at most for the next hour. No code is ever sent twice, even by two windows
- New `vpn config`: your settings (company networks to keep on the VPN, check interval, proxy ...) in a file of their own, so `vpn update` no longer resets them. Also works with vpn.exe
- Suspending in Ivanti shows one line, "suspended by you", instead of "VPN dropped - reconnecting" and two more
- `vpn off` tells you when another window is watching and would add the routes again

## [20261230.4] - 2026-12-30
- Fixed: wrong session end after Suspend / Resume. Ivanti restarts "Session duration" at zero then, so the tool learned a limit that was too short and used it for the next login too. The end now comes only from "Session time remaining", and the limit is measured from the tool's own login. A wrong limit saved by an earlier version is ignored
- After Resume the known session end is kept, without asking Ivanti again

## [20261230.3] - 2026-12-30
- New UI: reading the session time also works when another window covers Ivanti. While you're idle, Ivanti comes to the front for about a second and goes back behind your window
- When the way that worked is known, the others aren't tried any more

## [20261230.2] - 2026-12-30
- New UI: reading the session time no longer moves the mouse while you use the laptop. It first tries without the mouse; if a click is needed, it waits until you haven't touched mouse or keyboard for 2 seconds
- Opening a connection's details also tries other ways before the mouse

## [20261230] - 2026-12-30
- Classic UI: the session time is now read by really choosing File > Connections > Advanced Connection Details (Ivanti ignored the direct command). Enter is only sent while exactly that item is highlighted

## [20261229.12] - 2026-12-29
- Session end: if the VPN was already connected, Ivanti is asked once at start (New UI and Classic), so a reconnect by hand no longer leaves a wrong time. After its own logins the tool knows the time and doesn't touch Ivanti
- Remembers which way of opening Advanced Details works, so reading takes about a second

## [20261229.11] - 2026-12-29
- Fixed: the session end wasn't shown because Ivanti ignored the press on Advanced Details. The tool now checks that it really opened and tries other ways if not
- Classic UI: reads the session time by itself through File > Connections > Advanced Connection Details
- The session end stays known when you restart the tool ("~04:50" = from the last login, not confirmed by Ivanti)
- `vpn.log` says why when the session time can't be read

## [20261229.10] - 2026-12-29
- Watch mode shows when the server will end the session ("session ends 04:50"), read from Ivanti's own Advanced Details, so it's right for every user's limit. It warns 10 minutes before (`SESSION_WARN_MINUTES`)
- **c** twice in watch mode: disconnect and log in again for a full new session, e.g. before leaving the laptop for the night
- When the limit ends the session, Recent says so instead of "VPN dropped"
- Fixed: a login could get stuck when Advanced Details was left open in Ivanti
- Fixed: two connects within 30 seconds could send the same code twice

## [20261229.9] - 2026-12-29
- Every running step uses the breathing dot, so all symbols line up (the star was off-centre)
- Fixed: Watch showed a frozen "for 0s" while reconnecting - it now says "reconnecting", with the try number after a failure

## [20261229.8] - 2026-12-29
- Watch mode: **t** changes the colour (remembered; the last choice is random at every start)
- The Watch symbol lines up with the dots above it

## [20261229.7] - 2026-12-29
- New `vpn report`: one zip with the versions, routes, log and open Ivanti windows for bug reports - connection names, servers, addresses, user/PC names and codes are replaced first
- New `vpn rollback`: go back to the version before the last update; the version you left isn't suggested again
- `vpn inspect` also shows positions and which controls are disabled
- Automatic tests: whole Ivanti logins are replayed from real (anonymised) pages on every push and before every release

## [20261229.6] - 2026-12-29
- `vpn update`, `vpn profile`, `vpn setup`, `vpn install`, `vpn help`… use the new style too: the VPN TOOL logo header, steps as a tree, the picker as a tree, quiet grey details

## [20261229.5] - 2026-12-29
- Status screen: no more cut-off lines - the status area is as wide as its longest line (never wider than the window), and the accent line under the logo follows it (`STATUS_WIDTH = "full"` uses the whole window instead)
- Step times are shown only when a step took 1s or more

## [20261229.4] - 2026-12-29
- Status screen: finished lines and the newest recent event use the terminal's own text colour again (soft off-white in Windows Terminal) instead of pure white - easier on the eyes, and right for light themes too

## [20261229.3] - 2026-12-29
- New status screen: a **VPN TOOL** logo with version, mode and link beside it; a **status** tree (Routes, Internet, VPN, Watch) that is there from the first moment - the line being worked on shows live in yellow with its timer, finished lines show how long they took; a quiet **recent** tree (grey, red dot = failure, newest in white); keys in the footer
- Fixed: the screen showed a step only after it finished - it now shows it while it runs

## [20261229.2] - 2026-12-29
- Faster reactions: Ivanti is checked every 0.25s (was 0.4s), shorter pauses after Proceed / Retry, details menu reopened after 2s (was 3s)
- More reliable: if Ivanti still shows Failed / Disconnected 15s after pressing Connect (and no prompt came), Connect is pressed again (up to 3x) instead of waiting 90s and restarting Ivanti
- No more busy-looping when the Proceed button isn't ready yet
- `vpn.log` now records timing: every Ivanti page with its time since start and how long reading the window took, every button press (how and how long), slow window reads, and errors that were silently skipped before

## [20261229] - 2026-12-29
- Watch mode: also waits while the **display is off** (lid closed, screen timeout) - Windows pauses Ivanti's window then, so every attempt used to fail after 300s and watching stopped. It reconnects as soon as the screen is back on, not counted as a failure

## [20261225.2] - 2026-12-25
- Network adapters are read without asking each driver for traffic statistics (GetIfTable2Ex) - a stuck network driver no longer makes the tool hang at start; if Windows still doesn't answer within 10s, the tool says so (restart / update drivers)

## [20261225] - 2026-12-25
- Start-up shows what it's doing (checking packages, reading the TOTP secret) instead of an empty screen
- Reading the TOTP secret from Credential Manager has a 20s limit - a stuck Credential Manager now shows an error instead of hanging silently
- Fixed: the status screen could draw over the "paste your TOTP secret" question on a first run, hiding it

## [20261221.4] - 2026-12-21
- **Suspended** in Ivanti is respected: the tool shows "suspended · press Resume in Ivanti" and doesn't reconnect. Watch mode waits until you press Resume (or **c** in the tool to reconnect), and it isn't counted as a failure

## [20261221.3] - 2026-12-21
- Status screen: **Recent** is quieter - older events are grey (their coloured dot stays), only the newest one is white

## [20261221.2] - 2026-12-21
- Watch mode: when the network changes while the VPN is down (home Wi-Fi → mobile data, another hotspot…), the routes are moved to the new network **before** reconnecting (before, only after a successful reconnect, or when the VPN stayed up)

## [20261221] - 2026-12-21
- New-UX: handles **"Select a Session"** (maximum sessions reached) - selects the old session, then presses Connect (before, Ivanti answered "please select a session"). `ON_EXISTING_SESSION = "keep"` cancels instead
- Status screen: the VPN / Internet / Watch lines now always show the current state while watching (before, "Connected" or "no internet" could stay after things changed)
- Status screen: what's happening right now is shown under the status lines (**Now**), not at the bottom of the window

## [20261220.2] - 2026-12-20
- Status on the taskbar: the Windows Terminal button shows a coloured bar - green = connected / watching, moving = connecting, yellow = waiting (screen locked, offline, next retry), red = failed / stopped. Also works with grouped taskbar buttons

## [20261220] - 2026-12-20
- Watch mode: when the VPN drops while Windows is **locked**, it waits and reconnects the moment you unlock - no more failed attempts while locked (Ivanti can't be operated then)
- A reconnect that gets interrupted by locking the screen stops at once and isn't counted as a failure (a code that was already sent still counts towards the lockout protection)

## [20261212.25] - 2026-12-14
- New-UX: reads the details panel when Ivanti lists each label twice ("Status", "Status", "Disconnected") - before, it waited forever at "opening … details"
- New-UX: connection names with a trailing line break (e.g. typed with Enter) are matched

## [20261212.24] - 2026-12-14
- Once you've answered **yes** to "Keep watching?", it no longer asks - it starts watching right away. Press Esc to stop; it then asks whether to keep watching automatically next time

## [20261212.23] - 2026-12-12
- After you type your username/password in Ivanti, the tool waits for the server (up to 90s) instead of restarting Ivanti
- The mouse is never left moved: Ivanti is brought forward without the mouse, and if a button can only be clicked, the pointer is put straight back (logged in vpn.log)

## [20261212.22] - 2026-12-12
- Long messages under **Recent** wrap onto the next line instead of being cut off

## [20261212.21] - 2026-12-12
- The GitHub link in the header is clickable in Windows Terminal (Ctrl+click)

## [20261212.20] - 2026-12-12
- New-UX: while Ivanti is still filling its connection list, waits up to 20s for your connection instead of failing at once with "can't find 'TE' in the Ivanti list"

## [20261212.19] - 2026-12-12
- New-UX: a connection without a saved login (Username / Password form) no longer restarts Ivanti - the tool waits while you sign in, then sends the token
- New-UX: right after an Ivanti restart, waits for the connection list instead of failing with "can't find … in the Ivanti list"
- The saved connection can be changed for 5s at start (was 3s) - press any key at "using TE in 5s"
- A failed run stays open (press any key) so you can read what happened; the Win+R window then closes cleanly

## [20261212.18] - 2026-12-12
- `vpn update`, `vpn setup`, `vpn help`… started from Win+R keep the window open (any key closes, or after 2 min) so you can read the result

## [20261212.17] - 2026-12-12
- Asks for the TOTP secret at the start when none is saved - also when the VPN is already connected
- Watch mode never stops to ask questions: a missing secret stops watching with a clear message
- When watching gives up, the window stays open (press any key) instead of closing by itself

## [20261212.16] - 2026-12-12
- The downloaded `vpn.exe` offers the Win+R setup whenever it isn't actually installed (before: only once per PC, even if the files were deleted later). Say No and it won't ask again

## [20261212.15] - 2026-12-12
- New-UX: handles Ivanti's error page with **Retry** (e.g. "User input timeout. (1382)") - presses Retry up to 3 times; never retries token / password errors
- New-UX: reads the newer details layout ("Status" / "Failed") and reconnects from **Failed**

## [20261212.14] - 2026-12-12
- `vpn update` and the daily update hint now use the latest **GitHub release**, not the main branch - pushing work-in-progress to main no longer reaches anyone

## [20261212.13] - 2026-12-12
- `vpn update` on an older install now also switches Win+R to the new launcher (before, you had to run `vpn install` once)

## [20261212.12] - 2026-12-12
- Win+R → `vpn` now opens **straight in Windows Terminal** - no black console window, no flicker
- Faster everyday start: the downloaded `vpn.exe` installs a tiny launcher (35 KB) for Win+R and, if you have Python, runs `vpn.py` with it (pip packages installed once). Without Python it uses a copy of the exe
- Everything lives in `%LOCALAPPDATA%\VPNTool`; `vpn update` keeps working for both
- Undone: hiding the console at start (v20261212.11) - it hid Windows Terminal too

## [20261212.10] - 2026-12-12
- Faster start of `vpn.exe`: the UI Automation helper is now built into the exe instead of being regenerated on every run
- Running a newer downloaded `vpn.exe` offers to replace your Win+R copy (download-and-run now updates)
- `vpn.log` records how long UI Automation took to load

## [20261212.9] - 2026-12-12
- Back to the terminal-only tool: the window/tray app (.6–.8) is removed for now (slow to start)
- Kept: Ivanti's New-UX window is never minimized (Windows suspends it and the tool couldn't read it)
- `vpn app` / `vpn terminal` left over from the test versions now simply connect

## [20261212.8] - 2026-12-12
- App: no leftover black console window when started from `vpn.exe`; `vpn app` in a shell gives the prompt back
- App: Recent shows events from the very start

## [20261212.7] - 2026-12-12
- App: runs as its own process (closing a terminal no longer closes it)
- App: sharp on high-DPI screens, resizable window, cleaner connection picker
- App: VPN row always shows the real state after an action; crashes are written to vpn.log
- New-UX: the Ivanti window is no longer minimized (Windows suspends it and the tool couldn't read it)

## [20261212.6] - 2026-12-12
- **New: VPN Tool app** — a window + tray icon version (`VPNTool.exe`, or `vpn app`) next to the terminal one
- Choose what `vpn` opens: `vpn style app` / `vpn style terminal` (asked once on first run)
- App: status card, Connect/Disconnect, connection picker, auto-reconnect switch, recent events, Windows notifications
- App: *Start with Windows* (tray, connects on sign-in, no admin prompt)
- New engine actions used by the app: Disconnect (Classic and New-UX), Remove routes

## [20261212.5] - 2026-12-12
- Fixed: `vpn.exe` failed with "Failed to load Python DLL" when reopening in Windows Terminal

## [20261212.4] - 2026-12-12
- `vpn.exe` reopens itself in Windows Terminal instead of the old console window (bigger font, colours, symbols)

## [20261212.3] - 2026-12-12
- `vpn update` (exe): checks the version first and explains when a new release is still building
- Downloaded `vpn.exe` is sanity-checked before it replaces the old one

## [20261212.2] - 2026-12-12
- New app icon for `vpn.exe`: a flat lightning bolt
- Same-day releases are numbered `YYYYMMDD.2`, `.3` …

## [20261212] - 2026-12-12
- `vpn.exe` installs itself: on the first run it offers to set up Win+R → vpn
- `vpn install` works for `vpn.exe` too (copies it, creates `vpnoff`, moves old tools aside)

## [20261211] - 2026-12-11
- Support for Ivanti's **New-UX** interface (auto-detected, Classic still supported)
- Much faster: each Ivanti window is read in one call instead of control by control
- `vpn update` command and a daily "update available" hint
- `vpn inspect` finds Ivanti windows from any process (and ignores browser tabs)

## [20261209] - 2026-12-09
- New live status screen: fixed header, one line per item, recent events, nothing scrolls
- Full details written to `%APPDATA%\VPNTool\vpn.log`
- Status shown in the window title
- Keyboard guard: Ivanti pop-ups no longer interrupt your typing
- Ivanti's window is only opened when really needed

## [20261207] - 2026-12-07
- Checks that the VPN server is reachable before connecting; waits while offline
- Watch mode no longer counts offline time as failed attempts

## [20261206] - 2026-12-06
- Routes are added before connecting (no internet gap after the tunnel comes up)
- Restarts Ivanti when it is stuck "Connecting" for 90 seconds
- "Keep watching?" remembers your last answer

## [20261202] - 2026-12-02
- Text typed into the token box by accident is replaced
- Buttons are pressed without keystrokes

## [20261130] - 2026-11-30
- Fixed: with several connections, the wrong connection could be started
- Sign-in windows for other connections are cancelled, never filled
- Waits when Ivanti is already reconnecting by itself
- `vpn install` backs up older VPN tools found in the home folder

## [20261129] - 2026-11-29
- Watch mode with auto-reconnect (`vpn watch`)
- Account-lockout protection: one code per retry, back-off, stop after failed logins

## [20261126] - 2026-11-26
- Restarts Ivanti when the token box is missing; starts Ivanti if it isn't running
- Random soft accent colours

## [20261123] - 2026-11-23
- Several Ivanti connections: choose once, remembered
- First-run TOTP prompt, automatic package install, `vpn install`, `vpn.exe` build

## [20261122] - 2026-11-22
- First combined release: Ivanti login + split-tunnel routes + internet check in one tool
