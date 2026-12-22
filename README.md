# BO2 Split Launcher

A controller-driven launcher for Black Ops II local multiplayer with up to 8 players on one PC.
It does not modify the game. It starts one copy of the game per player through Plutonium's
LAN mode (no account needed) and tiles the windows, four per TV.

## Before you start

1. Install Plutonium and check that Black Ops II multiplayer starts on its own through it.
2. Install Python 3 from python.org and tick "Add python.exe to PATH".
3. Use an extended desktop (not mirrored) if you connect a second TV. One TV = up to 4 players, two TVs = up to 8.

## Build and run

- Double-click `build.bat`. It installs pygame and PyInstaller and produces `BO2SplitLauncher.exe`.
- Or double-click `run_without_building.bat` to run it straight from Python.

On first run it writes a settings file to `%APPDATA%\BO2SplitLauncher\config.json`.

**Steam is not required for the game files.** Choose **Game folder** on the launcher's main menu, then
**Browse for folder...**, and select any full Black Ops II installation folder. The folder must contain
`t6mp.exe` and `zone\all`; it can be on another drive or outside the Steam folders entirely. The choice is
saved and used for every player. **Auto-detect** still checks Plutonium's configured T6 folder and Steam libraries.

You can also edit `config.json` in Notepad and check:

- `game_folder`: your Black Ops II folder (the one with `t6mp.exe`).
- `bootstrapper`: path to `plutonium-bootstrapper-win32.exe` (default `%LOCALAPPDATA%\Plutonium\bin\...`).
- `update_repo`: GitHub repository used by **Settings > Check for updates** (default `T3chnobone/BO2SplitLauncher`).
- `game_args`: arguments passed to every copy. `{name}`, `{width}`, `{height}` and `{player}` are filled in.
- `host_extra_args` / `guest_extra_args`: extra arguments for player 1 and everyone else.
- `pass_couch_order`: see "Couch teams" below.
- `max_players`, `seconds_between_launches`, `back_hold_seconds`, `launcher_windowed`.
- `route_controllers`, `fake_focus`, `install_xinput_proxy_to`: see "Controller routing" below.
- `pad_hub`, `pad_hub_port`, `pad_hub_light_bars`: see "Pad Hub" below.

Profiles are saved in `%APPDATA%\BO2SplitLauncher\profiles.json`. If it crashes, details are in `crash.log` there.

## GitHub updates

Choose **Settings > Check for updates**. The launcher looks at the latest published release in
`T3chnobone/BO2SplitLauncher`. If its version tag is newer than the installed version, Settings says so and the
menu item changes to **Install update vX.Y.Z**. Pick it to download `BO2SplitLauncher.exe` (when running the EXE)
or `BO2SplitLauncher.zip` (when running from Python). The launcher checks the download, replaces its program
files and restarts. Settings and profiles stay in `%APPDATA%` and are not replaced.

Nothing is checked or downloaded unless you ask from Settings. Errors appear on the Settings screen; the installer
also writes `%APPDATA%\BO2SplitLauncher\updates\update.log`. The repository can be changed with `update_repo` in
`config.json`.

### Publishing an update

Raise `APP_VERSION` in `launcher.py` (e.g. `1.0.0` to `1.0.1`) and push to `main`. The **Build and release**
GitHub Action builds `xinput1_3.dll` and `BO2SplitLauncher.exe` on Windows, packs `BO2SplitLauncher.zip` and
publishes release `v1.0.1` with both files. Every copy of the launcher then finds it under Check for updates.
Pushes that keep the same `APP_VERSION` are built and checked but publish nothing.

## Controls

Every screen works with any controller: D-pad or left stick to move, A select, B back, Start confirm.
The keyboard also works: arrows, Enter = A, Esc = B, Backspace = X, Tab = Y, Space = Start, F1 = Back.

## How a session goes

1. **Main menu**: Play, Profiles (create, rename, delete), Settings (game folder and updates), Quit.
2. **Lobby**: each player presses A on their controller to join (up to 8), then picks a profile with
   left/right and A, or picks "+ New profile" to type one on the on-screen keyboard
   (A types, X deletes, Y caps, Start done). B unpicks or leaves.
3. When everyone shows READY, any player presses **Start**. The launcher starts one game copy per player,
   in join order, each in a temporary quarter of a TV, and hides itself.
4. Player 1 creates a private match in the game; the others join it over LAN. Choose mode and map as usual.
5. **Just before the match starts**, any player holds **Back + Start** together for a second. An overlay covers the TVs;
   each player moves to a quarter and presses A to claim it (B to change). When everyone has claimed one,
   the game windows move there. Start on the overlay keeps the current layout.
6. When all game copies are closed, the launcher comes back to the main menu.

## Controller routing

Each game copy only ever reads the first controller, and Windows' standard controller API stops at 4.
The launcher solves both on its own:

- It reads every controller itself (SDL, so more than 4 Xbox pads work).
- It copies a small stand-in `xinput1_3.dll` into the game folder and the Plutonium `bin` folder.
  Inside each game copy that DLL reports exactly one controller: the one belonging to that player,
  passed over from the launcher through shared memory. Rumble is passed back the same way.
- The same DLL keeps each game window acting as if it has focus, so all copies take input at once.
  The launcher also reasserts activation on every real `CoDBlackOps` window twice a second without
  switching the real foreground window.
- When the game is started normally (not from the launcher) the DLL just passes everything to the real
  Windows XInput, so leaving it in place is harmless. Delete it to remove it completely.
- While the screen picker is open, the game copies see idle controllers.

The DLL source is in `xinput_proxy/`. It was compiled for 32-bit Windows with `zig cc`.

## Pad Hub

If [Pad Hub](https://github.com/T3chnobone/Pad-Hub) is running in the tray, the launcher connects to it on its own
(it shows up as **Black Ops II**). Nothing waits on it: without the hub the launcher works exactly as before, and it
keeps trying every 2 seconds in the background, so the hub can be started at any time. The top-right corner always
shows **CONNECTED**, **NOT CONNECTED**, or **OFF**. The client uses Pad Hub's current JSON protocol for lobby entries,
profiles, People-page suggestions, pad names, menu ownership and light bars.

- **Lobby in the hub window:** each pad's card shows its player number, profile, lobby colour and, with more than
  4 players, its team (TV 1 or TV 2). While the game is running, player 1 is shown as the menu controller.
  It is all cleared when you go back to the main menu.
- **Light bars:** PS4/PS5 light bars take the player's lobby colour while they are in the lobby or the game, and get
  their old colour back afterwards. PS5 player dots follow the player number. Set `pad_hub_light_bars` to `false`
  to leave light bars alone.
- **Profiles:** the launcher's profiles are offered on the hub's People page. When a pad joins the lobby, it starts on
  the profile its owner already uses: the one linked on the People page, or the same name they use in another game
  that is in the hub's lobby (e.g. GoldenEye). If that name isn't a launcher profile yet, "+ New: name" is picked,
  with the name already typed.
- **Pad names:** lobby cards say which kind of pad it is, e.g. "Pad 2 (PS5)".

Pads are matched by their SDL device path (the same in every program), then by serial. Set `pad_hub` to `false` to
turn all of this off, or change `pad_hub_port` if you changed `port=` in `pad-hub.ini`.

## Couch teams (optional script mod)

The launcher passes the players' names, in join order, to player 1's game as the `couch_order` setting.
If the `couch_teams.gsc` script mod is installed, it uses that to put players 1-4 (TV 1) against
players 5-8 (TV 2) in team modes, so nobody gains from watching the other TV. Without the mod the
setting does nothing. Set `pass_couch_order` to `false` in config.json to stop passing it.

## Controller troubleshooting

If every pad works in the launcher lobby but only player 1 works in the game, close all game copies and
check `%APPDATA%\BO2SplitLauncher\proxy.log`. Each launched copy should report its routed slot, a shared
memory connection, its first XInput call, and the `CoDBlackOps` focus workaround. A missing slot means that
copy did not load the proxy; a shared-memory error means the game could not connect to the launcher. Keep
`route_controllers` and `fake_focus` enabled. Do not use BO2's own split-screen/player-join option: each
separate game copy receives one assigned controller.

Delete `proxy.log` before a fresh test to make the output easier to read. The log contains process IDs and
routing status, not profile names or controller button history.

## Known gaps

- Tested on Windows 10 with Plutonium r5369: copies start in LAN mode with no account, tile correctly,
  and load the stand-in DLL from Plutonium's `bin` folder. Plutonium must be started from its own folder
  (the launcher does this); started from the game folder it says "Unable to load binary into memory".
  In-game controller play with 2+ real pads still needs a check on the couch.
- If `game_folder` does not hold a full install (t6mp.exe plus `zone\all`), the launcher looks in
  Plutonium's own settings and your Steam libraries and fills it in. Use **Game folder > Browse for folder...**
  to override this with an installation anywhere else.
- If the game folder is under Program Files, copying the DLL may need the launcher run as administrator once.
- Plutonium may share one config between copies; per-profile settings are not separated yet.
