# CHANGES - Minecraft Local (`mc`)

```
 /\_/\
( o.o )  changes log for future reading
 > ^ <
```

Written: 2026-10-11, updated: 2026-12-24.
Record of progress bars, spinners, and interactive indicators added across long-running CLI commands.

---

## 2026-12-29: restart and new world from mc serv

- **`mc api`** has four more requests: `server.restart` (at once, or after `seconds` with the in-game countdown),
  `server.countdown`, `server.cancel` and `world.new`. New error codes: `running` and `not_running`.
- **`mc world new`** makes a full backup and checks it first (`--no-backup` to skip), copies the world's data packs into the
  new world (`--no-datapacks` to skip), and takes `--same-seed` and `--type same`. If anything fails, the old world and
  `server.properties` stay as they were.
- **Seeds** are no longer written into events or `logs/mc.log`, and `mc api events` leaves out the ones written before.
- The same seed can now be read from a Minecraft 26.1 or newer world (`data/minecraft/world_gen_settings.dat`).
- `mc cancel` still says the countdown is cancelled when the console doesn't answer.

---

## 2026-12-24: 3.1.1, safer when Docker or RCON doesn't answer

- **Docker saying nothing is no longer read as "stopped".** `mc stop` and `mc kill`, backups and world changes refuse, or say
  that they can't tell, and the agent leaves the server alone until Docker replies. More of Docker's (and Podman's) wordings
  for "no such container" are recognised.
- **Countdowns.** Stopping a server drops its pending restart. A restart countdown no longer starts a server that stopped
  meanwhile, and one for a Docker world isn't dropped because Docker is silent.
- **Agent.** A server stopped while the agent was checking its mods after a crash stays stopped.
- **`mc world compact`** only moves chunks. A region file that doesn't add up is left exactly as it was and named in a warning,
  writes are complete before they replace the original, the pre-compact backup must verify first, and the server is checked
  again inside the lock. The upgrade step stops the converted server cleanly and has up to 6 hours instead of 10 minutes.
- **Worlds run by mcserve** are reached over RCON only: no backup unless saving can be paused, and `mc console` points to the
  portal. A marker left from before a reboot, whose process number was reused, counts as stale.
- **Settings.** `mc set` shows "-" for game rules it can't read, and says so when a change is saved but not applied live.
- The dashboard reads each mod jar once until it changes, instead of every 10 seconds.

After updating, run `mc agent reload` so the background agent uses the new code. Tests: 1,583 passed, 5 skipped.

---

## 2026-12-23: Published to the public repo (draft PR), CI fixes, re-locked

The working copy went to S-k404/mc-server-manager as draft PR #17 (branch `sync/2026-12-23`), not merged. To get there: sample data
uses neutral places and documentation addresses (203.0.113.x), the publish sweep skips base64 inside `data:` URIs (the public SVGs embed
fonts), `mc_agent.py` is synced, and the public lint (ruff E4/E7/E9/F) and Windows test failures were fixed: macOS/POSIX-only
tests skip on Windows, one test finds the repo with pathlib, and the agent install test seeds an older boot time. Public CI is
green on Ubuntu 3.12-3.14, macOS and Windows. `uv.lock` re-locked to match `pyproject.toml` (typer 0.29.5, pytest 9.2.0); the
venv is not re-synced yet.

---

## 2026-12-22: Sharing MC_HOME with mcserve (contract v1)

mc and the mcserve web portal can run from one folder. `Server.mcserve_run()` reads mcserve's `servers/<name>/.mcserve-run.json`
(live while its process is alive or its container runs; a stale one is ignored, never deleted) and `Server.owner()` says
"mc", "mcserve" or nobody. A world mcserve runs counts as up and shows "managed by mcserve" in `mc status`, `mc list`, the
dashboard and the menu bar. mc refuses to start, stop, restart, kill, restore, import, rename, delete, upgrade it or count down
to a restart (one message: stop it from the mcserve portal); bulk stops skip it with a note, and `mc fix` leaves it alone. The
agent skips it entirely (one log line when that starts and ends) and hands over a leftover `desired: running`, so it can't
"crash-restart" the world after mcserve stops it. `mc start` refuses when the game or RCON port already answers ("port <p> is
in use by another program (mcserve?)"), checked before anything touches `server.properties`. Clones and world duplicates drop
the marker and the `"mcserve"` key of `instance.json`; backups skip the marker; the file browser hides it. `.gitignore` lists
mcserve's `consent/`, `archives/`, `routes.json` and the marker. Tests: `tests/test_mcserve.py`.

**Verified live (2026-12-23, scratch `MC_HOME`, mcserve release build):** a vanilla 26.3 world and a Fabric 26.4.1 world made by
`mc create` were adopted by mcserve and run natively and (Fabric) in Docker; each time `mc status`/`mc servers` said "managed by
mcserve" and `mc start`/`stop`/`restart` refused. `mc` then started the Fabric world itself (tmux `mc-fab1`) and mcserve answered
409 `managed_by_mc`; `mc stop` worked. Not tried: mc's own Docker runtime against mcserve (only a stand-in `minecraftvps-<name>`).

---

## 2026-12-20: Native Windows support merged back from the public repo

The public repo had gained native Windows 11 support, a UTF-8 rule for text files and test fixes (public `339c162`) that were
never copied back, so the next publish would have deleted them. Merged by hand (three-way: base public `b8fae5f` = private
`0bd5871`, ours `aa455f5`): `mcctl/winrunner.py` runs a server as a detached process, the agent runs as a Task Scheduler task
through `mc_agent.py`, locks go through `platform.lock_fd`/`lock_path`, and every text file names `encoding="utf-8"`
(`tests/test_text_encoding.py`, `tests/test_win32_compat.py`). Where both sides changed the same code, the config lock, the Java
download's SHA-256 check and autostart-by-boot-time were kept. `pyproject.toml` now asks for typer `>=0.29.3,<0.30` and pytest
`>=9.2.0`; `uv.lock` is not regenerated yet. Not run on real Windows from this copy.

---

## 2026-11-09: OpenVPN over TCP for the container's VPN (merged from a 2026-10-09 branch)

`mc vpn setup --openvpn [--user U] [--password P]` runs gluetun over Proton's OpenVPN on TCP, for a managed Wi-Fi that drops WireGuard, with no Proton app needed on the Mac. The user name gets `+pmp` for port forwarding; names and passwords are checked before they reach the env file. `mc vpn test`, the fix hint and a failed start point at it when WireGuard is in use. Docker waits are shorter when Docker lags (pull 45 s, exec 10 s, logs 20 s).

**Not verified live:** Proton's OpenVPN TCP port in gluetun, that a given firewall passes it, and that port forwarding works with `+pmp`. The dashboard's setup dialog still only asks for a WireGuard key.

---

## 2026-11-08: Resilient Player Detection, RCON Decoupling, and Socket Timeout Fixes

### 1. Problem & Motivation
Under active gameplay (especially with modded Fabric servers with heavy world/chunk workloads and macOS Proton VPN active), `mc` commands (`mc game where`, `mc do where <player>`, `mc speedtest --players`, `mc whitelist online`, and the TUI dashboard) reported "no players" / "nobody online" or failed with errors (`player is not online`, `Server 'main' is not running`), even though players were actively playing in the world. Furthermore, `voice.maintain()` occasionally concluded that nobody was online and scheduled an automatic server restart mid-session, disconnecting players.

### 2. Root Cause Analysis
1. **Aggressive Localhost Port Timeout:** `port_open()` artificially capped localhost socket connection timeouts to 400 ms (`min(timeout, 0.4)`). Under real player traffic, entity ticking, and G1 GC pauses, Netty's socket accept queue on port 25565 took longer than 400 ms, causing `listening()` and `accepting()` to falsely report `False`.
2. **Coupling RCON to Game Port:** `Server.run()` gated RCON commands behind `if client and self.accepting():`. When port 25565 flapped, `run()` skipped RCON (port 25575) entirely and fell back to tmux console logging.
3. **Async Logging Lag:** In modern Fabric/Minecraft, Log4j asynchronous log appenders do not flush immediately to `latest.log`. Reading the log after 1.5s returned empty strings, causing commands to parse as empty.
4. **Early Exit in `players.online()`:** `players.online()` immediately returned `[]` if `not s.accepting()`, discarding running instances without querying.
5. **Roster Max-Players Ignored:** `Sampler._game_stats` failed to capture player names if `max_players` was absent in the server list reply.

### 3. Enhancements Implemented
1. **Uncapped Localhost Socket Timeouts (`mcctl/core.py`):**
   - Removed the artificial 400 ms clamp on localhost connections in `port_open()`, allowing callers' requested timeouts to be respected.
2. **Dual-Port Readiness in `Server.accepting()` (`mcctl/core.py`):**
   - Updated `s.accepting()` to check RCON port connectivity (port 25575) when the primary game port (25565) is slow under player traffic.
3. **Decoupled RCON from Game Port (`mcctl/core.py`):**
   - Updated `Server.run()` to allow RCON execution when `self.up()` is True without gating on the game port's accept latency.
4. **Resilient Player Listing (`mcctl/players.py`):**
   - Updated `players.online()` to query the server whenever the process is alive (`self.up()`), preventing false zero-player returns.
5. **ANSI Stripping in `parse_player_list()` (`mcctl/core.py`):**
   - Added regex-based ANSI escape code stripping to `parse_player_list()` to prevent terminal/color formatting from corrupting player names.
6. **Robust Player Stats Caching (`mcctl/resources.py`):**
   - Updated `Sampler._game_stats` to always store `st.players` when a valid player list is returned, even if `max_players` is `None`.
7. **Comprehensive Unit Tests (`tests/test_core.py`, `tests/test_resources.py`):**
   - Added unit tests for ANSI player parsing, no-max player parsing, RCON fallback readiness, and resilient player discovery.

---

## 2026-10-11: Progress Bars and Interactive Spinners for CLI Commands

### 1. Problem & Motivation
Long-running CLI operations-especially `mc vpn start` (waiting up to 120s for Gluetun WireGuard tunnel handshake and up to 30s for Proton NAT-PMP port forwarding), `mc vpn stop`, `mc fix`, and `mc vpn test`-lacked real-time visual progress or feedback in interactive terminals. To users, the commands appeared frozen or stuck with no feedback during multi-second sleeps and container negotiations.

### 2. Enhancements Implemented
1. **Batch Progress Bar Architecture (`mcctl/core.py` & `mcctl/cli.py`):**
   - Added `batch_start(description, total, status)`, `batch_update(completed, advance, total, status)`, `batch_print(msg)`, and `batch_finish(status)` to `core.Reporter` and the module level.
   - Enhanced `RichReporter` in `cli.py` to drive a multi-column Rich `Progress` display with quarter-circle spinner, circle progress, percentage bar, task counter, and dynamic status text.
   - Guarded non-terminal / headless executions (e.g. pytest and piped scripts) to bypass rich progress bars seamlessly.
   - Supported live stdout logging alongside progress bars via `batch_print`.

2. **VPN Command Progress (`mcctl/vpn.py` & `mcctl/cli.py`):**
   - `mc vpn start`: Added a 5-step interactive progress bar with live second countdowns:
     - Checking Docker images (`IMAGE_VPN`, `IMAGE_FORWARD`).
     - Launching Gluetun VPN container.
     - Live handshake countdown: `Connecting VPN tunnel (Xs / 120s)...`
     - Starting port forwarder container.
     - Live port allocation countdown: `Waiting for forwarded port (Xs / 30s)...`
   - `mc vpn stop`: Added multi-step batch progress bar tracking world shutdowns and container removals.
   - `mc vpn test`: Added hop-by-hop progress bar tracking all network hops (VPN, port, redirects, forwarders, server).
   - `mc vpn fix`: Added batch progress bar tracking diagnostics and automatic VPN recreation.
   - `mc vpn status` & `mc vpn address`: Wrapped in animated circular status spinners (`circle_status`).
   - `mc vpn voice`: Added circular status spinner during Simple Voice Chat inspection.

3. **System & Repair Commands (`mcctl/repair.py` & `mcctl/cli.py`):**
   - `mc fix` / `mc fix all`: Added 8-stage batch progress bar with step notifications (`Checking Docker & servers`, `Checking mod configurations`, `Repairing mods`, `Verifying server states`, `Checking local share mode`, `Checking internet path`, `Checking voice chat`, `Checking mod health`).
   - `mc net auth`: Added circular spinner while probing direct and proxy auth servers.
   - `mc llm start` & `mc llm stop`: Added circular status spinners during model container startup/shutdown.

4. **Full CLI Audit & Interactive Enhancements (`mcctl/cli.py`):**
   - `mc datapack add`, `search`, `install`, `update`: Added circular status spinners during Modrinth search, dependency resolution, and file downloads.
   - `mc pack set`: Added spinner while downloading resource pack to calculate SHA-1 checksum.
   - `mc pack export`: Added spinner while scanning client mods and packing `.mrpack` archive.
   - `mc backup push`: Added spinner during remote SSH connection and rsync world transfer.
   - `mc remote setup`: Added spinner during remote host dependency installation.
   - `mc deploy`: Added spinner during full server deployment over rsync.
   - `mc mods explain`: Added spinner during Ollama neural network inference.
   - `mc mods rollback`: Added spinner while restoring mods directory snapshot.
   - `mc support`: Added spinner while aggregating multi-server diagnostics.
   - `mc world new`: Added spinner while putting aside old world and creating fresh world.
   - `mc world compact`: Added multi-server batch progress bar across targeted worlds.
   - `mc pregen start`: Added spinner while verifying Chunky mod installation and starting pre-generation.
   - `mc create --mrpack`: Added spinner while resolving and building from modpack.

5. **Testing & ASCII Compliance:**
   - Strict ASCII compliance verified with `tests/test_ascii.py`.
   - Added unit test suite `tests/test_progress_bars.py` (9 automated tests).
   - Full test suite passing.

---

## Prior Updates (2026-10-10)

This document also provides a record of the dashboard features, layout decluttering,
responsiveness optimizations, and automated test additions implemented during prior sessions.

---

## 1. Overview of Changes

1. **Group A Backlog Features (Part C Dashboard Items):**
   - Implemented all unbuilt dashboard items from `FUTURE_LOG.md`: Mods toggle/undo/presets,
     Players access mode/IP bans/blocklist, standing health indicators, Game admin actions,
     Files singleplayer world import, and first-run new-server dialog.
2. **Dashboard Decluttering & Minimal Layout:**
   - Unified duplicate sections on the Game tab into one consolidated `WORLD & ACTIONS` section.
   - Replaced lengthy sentence button labels with crisp single-word actions.
   - Restructured button bars from overflowing 9-button rows into balanced 4-5 button groups.
   - Streamlined the standing health indicator into a clean status line without bulky card borders.
   - Arranged file actions into a responsive 2-column grid, saving 16 vertical terminal rows.
3. **Responsiveness Optimization:**
   - Added terminal height responsiveness (`-compact` class under 32 rows) to reduce log heights
     and preserve visibility of tables and controls on standard 24-row terminals.
   - Added terminal width responsiveness (`-narrow` bounds) so modal dialogs never exceed 95% width.
   - Constrained form dropdowns (`Select`) to proportional widths (28 chars) instead of 100% width.
   - Reduced button padding (`0 1`) and minimum widths (`8`-`10`) to eliminate horizontal clipping.
4. **Automated Testing & Quality Assurance:**
   - Created `tests/test_dashboard_group_a.py` with 7 automated end-to-end tests (all 7 passing).
   - Full suite verified: 1,362 passed, 0 failed.
   - Strict ASCII verified (`tests/test_ascii.py`).
   - Ruff linting clean (`uvx ruff check --isolated --select F,E9`).

---

## 2. Detailed Changes by Feature & Tab

### A. Mods Tab (`ModsPane` in `mcctl/tui/panes.py`, `mcctl/tui/app.py`)
- **Switched-Off Mods Display:**
  Disabled mods (`*.jar.disabled`) now appear in `#mods-table` with strike-through styling,
  yellow `off` indicator, and key prefix `disabled:<filename>`.
- **Toggle Button (`#mods-toggle`):**
  Switches selected enabled mods off (`mods.disable`) or switched-off mods on (`mods.enable`).
- **Undo Change (`#mods-undo`):**
  Reverts mod state to the previous snapshot using `mods.rollback`.
- **Preset Dropdown (`#mods-preset`, `#mods-preset-add`):**
  Select from curated presets (`performance`, `admin`, `voice`) and install them in one click.
- **Button Balancing:**
  Divided the previous single overflowing row of 7 buttons into two balanced rows of 5 buttons each:
  - Row 1: `Check updates`, `Update all`, `Switch off/on`, `Undo change`, `Open config`
  - Row 2: `Pin / unpin`, `Remove`, `Find problems`, `Fix problems`, `Explain (local AI)`

### B. Players Tab (`PlayersPane` in `mcctl/tui/panes.py`, `mcctl/tui/modals.py`, `mcctl/tui/app.py`)
- **Access Mode Dropdown (`#pl-access`, `#pl-access-set`):**
  View and switch between `open`, `whitelist`, and `maintenance` modes via `moderation.set_access`.
  Automatically initializes to the server's current access mode on tab load.
- **Ban IP (`#pl-ban-ip`):**
  Prompts for confirmation before banning an IP address via `moderation.ban_ip`.
  Refused with an explanatory notification if the server is in `hidden` share mode.
- **Blocklist Regex Modal (`BlocklistModal`, `#pl-blocklist`):**
  Modal dialog to view, add (`moderation.block_add`), and remove (`moderation.block_remove`)
  regular expression patterns for auto-kicking/banning matching usernames on join.
- **Button Reorganization:**
  Replaced the single 9-button row with 3 clean, balanced rows:
  - Row 1 (Roles & Access): `Whitelist +`, `Whitelist -`, `Make op`, `Remove op`, `Reset password`
  - Row 2 (Moderation): `Kick`, `Ban`, `Ban IP`, `Unban`
  - Row 3 (Tools & Lists): `Details`, `Latency`, `Bans...`, `Blocklist...`, `Whitelist everyone online`

### C. Health Indicators (`OverviewPane` & `ResourcesPane` in `mcctl/tui/panes.py`)
- **Standing Health Line on Overview (`#ov-health`):**
  A sleek, non-intrusive standing status line (`Health: [ok] Healthy`) above server info,
  computed in the background (`refresh_health`) at most once every 10 seconds.
- **Health Section on Resources (`#res-health-sec`, `#res-health-body`):**
  Dedicated card displaying verdict, issues found, and suggested CLI fixes (`-> mc fix ...`),
  computed in the background only when the Resources tab is active.

### D. Game Tab (`GamePane` in `mcctl/tui/more_panes.py`, `mcctl/tui/app.py`)
- **Unified Actions Section:**
  Merged the duplicate `WORLD` and `ADMIN ACTIONS` sections into `WORLD & ACTIONS`.
- **Minimal Button Labels:**
  Replaced lengthy labels like "Freeze the game (time stops, mobs stop)" with clean buttons:
  `Day`, `Noon`, `Night`, `Midnight`, `Clear`, `Rain`, `Thunder`, `Save world`, `Freeze`,
  `Unfreeze`, `Count entities`, `Clear items`.
- **Command Palette Integration (`Ctrl+P`):**
  Parameterless actions from `admin_actions.ACTIONS` are dynamically registered in
  `get_system_commands` under `Admin: <label>`, complete with danger confirmations.

### E. Files Tab (`FilesPane` in `mcctl/tui/files_pane.py`, `mcctl/tui/modals.py`)
- **Singleplayer Saves Picker (`SingleplayerPicker`, `#fl-import-sp`):**
  Inspects local singleplayer and Prism Launcher saves (`worlds.singleplayer_saves`), displaying
  world name, version, source, and last played time. Prompts confirmation before importing.
- **Grid Layout for Actions (`#files-actions`):**
  Arranged actions into a 2-column grid (`grid-size: 2`) in CSS, saving 16 vertical lines and
  preventing the `ServerTree` from being cramped.

### F. First Run Wizard (`Dashboard.first_run_wizard` in `mcctl/tui/app.py`)
- If no servers exist yet, the `NewServer` dialog is automatically shown once on startup
  (`first_run_new_server_shown`).

---

## 3. Responsiveness & Minimal Design Enhancements

- **Form Controls:** `.inline-form Select` (`#pl-access`, `#mods-preset`) styled to `width: 28;`
  rather than ballooning across `1fr` screen width.
- **Button Spacing:** Default button padding changed from `0 2` to `0 1`, `min-width: 10`,
  and `.buttons Button` `min-width: 8`, saving ~15-20 columns per row.
- **Terminal Height Breakpoint (`Screen.-compact`):**
  When terminal height is under 32 rows:
  - Cat widget hidden to preserve layout.
  - DataTable max height reduced to 10 rows.
  - Event and activity logs reduced to 6 rows.
- **Terminal Width Breakpoint (`Screen.-narrow`):**
  When terminal width is under 110 columns:
  - Sidebar width reduced to 22 columns.
  - Overview tiles wrap 2x2.
  - Dialogs constrained to `max-width: 95%`.
- **Dialog Tables (`#bl-table`, `#sp-table`):**
  Styled with `height: 1fr; max-height: 20;` to expand smoothly within tall modals.

---

## 4. Modified Files Inventory

| File | Changes Made |
|---|---|
| `mcctl/tui/panes.py` | Overview `#ov-health`; Resources `#res-health-sec`; Players `#pl-access`, `#pl-ban-ip`, `#pl-blocklist`, button rows; Mods `#mods-toggle`, `#mods-undo`, `#mods-preset`, disabled mods display. |
| `mcctl/tui/more_panes.py` | Consolidated `WORLD & ACTIONS` section in `GamePane`; button click handlers for `gm-act-*`. |
| `mcctl/tui/files_pane.py` | `#fl-import-sp` button calling `SingleplayerPicker` modal with `backups.world_import`. |
| `mcctl/tui/modals.py` | Added `BlocklistModal` and `SingleplayerPicker` modal classes. |
| `mcctl/tui/app.py` | `first_run_wizard` new-server check; dynamic Ctrl+P admin actions; button handlers for access, ban IP, blocklist, mod toggle/undo/preset; `-compact` resize hook; thread-safe `pane(name)` lookup. |
| `mcctl/tui/app.tcss` | Responsive styles: `-compact`, `-narrow`, compact button padding/min-width, inline select width, 2-column files grid, standing health line, dialog table heights. |
| `mcctl/cli.py` | Added `@completer complete_commands`, `_show_root_help`, `_show_command_help`, `_list_all_commands`, `help_cmd`, `commands_cmd`, `list-commands` and `list` aliases, and `Help & Commands` panel in `HELP_PANELS`. |
| `docs/COMMANDS.md` | Regenerated with `mc docs` to include `mc help` and `mc commands` (182 commands). |
| `tests/test_help_commands.py` | 12 automated unit tests for `mc help`, `mc commands`, `mc list-commands`, `mc list of commands`, `complete_commands`. |
| `tests/test_dashboard_group_a.py` | 7 end-to-end automated tests for all Group A features and layout integration. |
| `FUTURE_LOG.md` | Checked off completed items in Part C backlog. |
| `docs/PROJECT_LOG.md` | Added 2026-10-10 session log entry. |
| `AGENT_PROGRESS.md` | Updated test count (1,374 passing) and active hand-over notes. |

---

## 5. CLI Help & Commands Navigation (`mc help`, `mc commands`, `mc list-commands`, `mc list`)

- **`mc help [topic]`**:
  - Without arguments: displays the root help overview organized into rich categorized panels (`Server`, `Players`, `Worlds & Backups`, `Health`, `Help & Commands`, etc.) with usage instructions and tips.
  - With a topic (e.g. `mc help backup`, `mc help backup restore`): walks the command hierarchy and renders the exact formatted options, arguments, and help for that command.
  - Typo tolerance: if an unknown command name is passed (e.g. `mc help backpu`), suggests closest matching valid commands and exits with a friendly message.
- **`mc commands [topic] [--all]`**:
  - Without arguments: displays categorized command panels with a guidance tip.
  - With `--all` / `-a`: lists all 182 commands and subcommands with their one-line descriptions in a neat, aligned view.
  - With a topic: displays help for that specific command.
- **Aliases & Natural Language Handling**:
  - `mc list-commands`: hidden alias pointing to `commands`.
  - `mc list`: hidden alias supporting `mc list` (commands overview), `mc list of commands` (commands overview), and `mc list servers` (delegates to server listing).
- **Tab Completion**:
  - `@completer def complete_commands`: enables shell completion for all visible commands.
- **Help Panels Integration**:
  - `"Help & Commands": "help commands"` registered in `HELP_PANELS` in `mcctl/cli.py` ensuring compliance with `test_cli_nav.py`.
- **Documentation**:
  - `docs/COMMANDS.md` regenerated via `./mc docs`.

---

## 6. Test Suite Verification

- **New Tests:**
  - `tests/test_help_commands.py` (12/12 passed)
  - `tests/test_dashboard_group_a.py` (7/7 passed)
  - `tests/test_cli_nav.py` (15/15 passed)
  - `tests/test_ascii.py` (3/3 passed)
- **Total Test Suite:** 1,374 passed, 0 failed.
- **Linter:** `uvx ruff check --isolated --select F,E9 mcctl tests` -> **clean**.
- **Agent State:** `mc agent reload` + `mc agent hold off` ready.

---

## 7. Modal Dialog Text-Wrap & Width Fix

- **Problem:**
  Long confirmation prompts (such as `"Run Remove every dropped item? This removes every item lying on the ground."`) were rendered on a single line inside `.dialog-title`. Because `.dialog-title` lacked `width: 100%`, Textual did not wrap the `Label` and clipped the text at column 52 (`... This removes every it`).
- **Solution:**
  - In `mcctl/tui/app.tcss`: added `width: 100%` to `.dialog-title`, `.dialog-desc`, and `.dialog > Label`, and widened `.dialog` from 60 to 64 columns.
  - In `mcctl/tui/modals.py`: updated `Confirm.compose()` to split multi-line prompts (`\n`) into a bold `.dialog-title` (question) and a clean `.dialog-desc` (warning/explanation).
  - In `mcctl/tui/more_panes.py` and `mcctl/tui/app.py`: formatted admin action confirmation prompts with `\n` between the action label and danger warning.

---

## 8. Local LLM Setup & Dashboard Integration

- **Local Model Container:**
  - Started the local Ollama Docker container (`minecraft-llm`) running `ollama/ollama:latest` on loopback `127.0.0.1:11434`.
  - Pulled and verified the default model `qwen2.5:1.5b` (~1 GB), configured for mod documentation summaries.
  - Verified `mc llm` status reporting and tested `mc mods explain c2me-fabric` CLI output.
- **Dashboard Auto-Prompt:**
  - In `mcctl/tui/app.py`: updated the "Explain (local AI)" button handler on the Mods tab.
  - If the local model is off (`not llm.enabled() or not llm.ready()`), the dashboard prompts the user with a `Confirm` modal:
    `"The local model is off.\nStart it in Docker to explain '<mod>' (about 1 GB)?"`
    When confirmed, the model is started automatically in background before generating and displaying the explanation in a modal.

---

## 9. `mc vpn stop all` & Simple English Feedback

- **Stopping All Worlds and Containers:**
  - Supported `mc vpn stop all` and `--all` (`-a`).
  - Safely stops all active Minecraft worlds (`servers.stop(s)`), saving world data and reporting each stopped server to the terminal.
  - Stops and removes VPN Docker containers (`minecraft-vpn`, `minecraft-forward`, and legacy containers), reporting each stopped container explicitly.
  - Cleans up VPN settings and cache file.
- **Friendly English Error Handling:**
  - If Docker is offline when running `mc vpn stop all`, worlds are still safely stopped first, and a friendly warning explains that Docker is down.
  - If an unrecognized target is passed (e.g. `mc vpn stop invalid`), an error directs the user to `mc vpn stop` or `mc vpn stop all`.

---

## 10. Non-Destructive Background Agent & Change Logging

- **Strictly Non-Destructive Operation:**
  - The agent never deletes world saves or data files; any auto-repaired configs or superseded files are moved into `backups/<server>/...`.
- **Change Audit Log (`logs/agent-changes.log`):**
  - Added `log_change(action, reason, server)` in `mcctl/agent.py`.
  - Records every automated state modification (autostarts, reboot recoveries, crash restarts, scheduled countdowns, idle stops, scheduled backups, ban expirations, VPN healing, auto-fixes) alongside the exact reason why the agent triggered the change.
  - Emits `agent_change` events to `.mc-events.jsonl` for dashboard and event tracking.
- **CLI Inspection:**
  - Added `mc agent changes` to inspect the recent change log directly from the terminal.

---

## 11. `mc fix` Optimization & CLI Command Improvements

- **Intelligent VPN Respect in `mc fix`:**
  - `mc fix` now checks `vpn_wanted = vpn.enabled() and bool(setting("vpn_desired", True))`.
  - When the user has stopped the VPN via `mc vpn stop`, `mc fix` no longer attempts to recreate Docker containers, reallocate NAT-PMP ports, or force tunnel re-establishment.
  - When VPN is stopped, `mc fix` outputs `[ok] Internet play (VPN) is stopped  It was stopped with 'mc vpn stop'. Turn on: mc vpn start` and completes in **~0.8s** (down from 48.7s).
- **Voice Chat Route Synchronization (`mcctl/voice.py`):**
  - Updated `voice.route()` to check `setting("vpn_desired", True)`.
  - Audio routes straight to the Mac when VPN is stopped, eliminating unwanted 15-second server restart countdowns on `main`.
- **Fast Sign-in Auth Probing:**
  - Sign-in reachability probes execute concurrently across endpoints so live checks complete swiftly without hanging the CLI.
- **TUI Interactive Console Help Priority (`mcctl/tui/app.py`):**
  - Prioritized console shortcuts (`/help`, `help`, `?`) in `#console-input` before CLI command routing, preventing CLI `mc help` dispatch from shadowing interactive in-dashboard console guidance.
- **Test Suite Stabilization:**
  - Fixed test port collisions in `tests/test_safety.py`, `tests/test_share.py`, and `tests/test_tmux_missing.py` to use non-colliding test ports when a local server is running on port 25565.
  - Corrected LLM readiness mocking in `tests/test_modnotes.py`.
  - Added unit test in `tests/test_repair.py` validating that stopped VPNs are never recreated during repair.

---

## 12. Cat ASCII Art Enhancements & Appearance Frequency

- **6 New Cat Avatars (`mcctl/cat.py`):**
  - Added `gamer` (headphone-wearing gaming cat), `curled` (curled up sleeping cat), `peeking` (peeking over desk/wall), `partyhat` (celebratory party hat cat), `detective` (fedora and magnifying glass cat), and `coffee` (cat sipping from a warm mug). Total unique cat combinations increased from 3,545 to **5,076**.
- **Expanded Command Occurrences:**
  - Added 12 additional commands to `COMMAND_MOODS`: `fix`, `health`, `res`, `mods`, `share`, `tune`, `commands`, `help`, `pregen`, `world`, `speedtest`, and `cat`. Cats can now appear across virtually all everyday `mc` operations.
- **Notification Tiny Faces:**
  - Added 4 additional one-line faces (`/{L}.{R}/`, `(~{L}.{R}~)`, `(<{L}.{R}>)`, `(={L}{m}{R}=)`), boosting unique notification cat lines from 500 to over **1,500**.
- **User-Configurable Frequency (`mc cat`):**
  - Supported `mc cat often` (50% appearance chance), `mc cat always` (100% chance after every command), `mc cat normal` (default 18%), and count arguments (`mc cat 3` prints 3 distinct cats).

---

## 13. CurseForge API Integration, Security Protections & Command Progress Indicators

- **CurseForge API v1 Client (`mcctl/curseforge.py`):**
  - Full client for `https://api.curseforge.com/v1` (`gameId: 432`).
  - Loader mapping for Fabric (`4`), Quilt (`5, 4`), NeoForge (`6, 1`), Forge (`1`), and Paper plugins (`0`).
  - Murmur2 hash computation and jar fingerprinting (`/fingerprints/432`) to identify local manual jars.
  - Automatic selection of latest compatible release files and resolution of required dependencies (`relationType: 3`).
  - Author-restricted downloads (`downloadUrl: null`) handled smoothly with detection in `~/Downloads` and browser links.
- **Key Storage & Git Leak Protection:**
  - Keys stored in `.mc-settings.json` with strict `0600` file permissions (`-rw-------`).
  - Environment variable override supported: `CURSEFORGE_API_KEY`.
  - `.gitignore` enhanced to ignore `*.key`, `.env`, `.env.*`, and `.secrets*` (in addition to `/.mc-*`).
  - Added CurseForge key pattern detection (`$2a$10$...`) to `SECRETS` scanner in `tools/publish_public.py`.
  - Added regex redaction to `mcctl/redact.py` so keys and headers never leak into logs or error traces.
- **Command Responsiveness & Progress Circles:**
  - Added dynamic transfer progress bars via `rich.progress.Progress` with circular progress indicators (`CircleProgressColumn` and `SpinnerColumn("circleQuarters")`) during file downloads in `core.download` and `cli.RichReporter`. Shows circular progress glyph (`○ ◔ ◑ ◕ ●`), percentage, download rate, and ETA.
  - Implemented circular progress status spinners (`circle_status(...)` with `circleQuarters` / `◴ ◷ ◶ ◵`) across long operations so commands provide immediate visual feedback and never feel unresponsive:
    - Server command execution: `mc cmd <command>` shows spinning circle quarters while waiting for server/RCON execution.
    - Backup operations: `mc backup`, `mc backup restore`, and `mc backup verify` show active circular progress spinners.
    - Mod operations: `mc mods` (sync/checking), `mc mods search`, `mc mods add`, and `mc mods update`.
    - Admin actions: `mc do <action>` displays active execution status.
  - Added fleet-level animated Rich progress bars (`Progress`) with `SpinnerColumn("circleQuarters")`, `CircleProgressColumn`, percentage, counter (`[completed]/[total]`), and active status updates across multi-server operations:
    - `mc stop all` and `mc down all` render a live circular progress bar tracking each server's shutdown and world save progress.
    - `mc start all` and `mc up all` render a live circular progress bar tracking each server's boot and port readiness.
    - `mc restart all` renders a live circular progress bar tracking each server's restart sequence.
    - `mc backup all` renders a live circular progress bar tracking each server's backup compression.
    - `RichReporter` intercepts incremental start/stop dots into live progress refreshes without polluting the terminal with raw dots.
    - Completed server notifications (`[ok] '<server>' stopped.`, `[ok] '<server>' is up...`) and error alerts are printed cleanly above the live bar, finishing with a 100% completion summary.
  - Added instant stdout flushing in `RichReporter.progress` so incremental progress during server start and stop renders to terminals immediately without buffering delay.
  - Optimized `mc servers` and `mc ls` to fetch tmux session names once in batch (`session_names()`) and pass `sessions` to `Server.state(sessions=sessions)`, eliminating redundant `tmux list-sessions` subprocess invocations per server.
  - Capped localhost socket TCP probes in `core.port_open` (0.4s) and `Server.accepting` (0.5s), avoiding multi-second delays on unopened ports.
  - Optimized `mc tune` to cache `tune.check(s)` results and prevent redundant re-analysis of speed mods.
  - Added responsive circular spinners (`circle_status(...)`) to all diagnostic, analysis, and data-heavy commands across the project:
    - `mc doctor`: shows live spinner during system, firewall, network, and security diagnostic sweeps.
    - `mc health`: shows live spinner during health evaluation and report gathering.
    - `mc tune`: shows live spinner during speed mod analysis and application.
    - `mc mods doctor`: shows live spinner during mod inspection, dependency checking, and automatic fixes.
    - `mc versions`: shows live spinner during Mojang version manifest retrieval.
    - `mc clone`: shows live spinner during server duplication.
    - `mc world export`, `mc world import`, `mc world duplicate`: show live spinners during large file archive and extraction operations.
    - `mc sysinfo`: shows live spinner while gathering system hardware and runtime details.
  - TUI console command execution now logs active status (`-> <command>`) to the Overview activity pane.
- **World Compaction & Optimization (`mc world compact`, `mc world optimize`):**
  - Added Anvil (`.mca`) region defragmentation and compaction in `mcctl/worlds.py` (`compact_region_file`, `compact_world`):
    - Scans all dimensions (Overworld `region/`, `poi/`, `entities/`, Nether `DIM-1`, End `DIM1`, and Paper split dimensions).
    - Eliminates dead and abandoned sectors caused by chunk modifications and terrain updates, packing chunks contiguously.
    - Preserves all valid chunk payloads, compression schemes, and timestamps with 100% data fidelity.
    - Automatically cleans up leftover temporary `.part` files in world directories.
    - Generates an automatic pre-compaction courtesy backup (`pre-compact-...zip`) unless `--no-backup` is specified.
    - Added `--dry-run` flag to analyze potential disk space savings without modifying files on disk.
    - Added `--upgrade` flag to run Minecraft's native `--forceUpgrade --eraseCache` to upgrade chunk schemas, lighting, and DFU caches.
    - Added TUI command palette integration (`Compact world` / `action_compact_world`).
- **macOS & Apple Silicon Optimizations:**
  - Implemented APFS Copy-on-Write (CoW) cloning in `mcctl/platform.py` (`clone_file` and `clone_tree`) leveraging macOS `libc.clonefile(2)`:
    - Zero-allocation instantaneous cloning (<1ms) for multi-gigabyte server and world trees during `mc clone`, `mc world duplicate`, and `mc world export`.
    - Integrated CoW cloning into `mc mods` snapshots before adding/removing mods and during rollbacks (`mc mods rollback`).
    - Integrated CoW cloning into server upgrade staging (`mc upgrade`) and datapack additions (`mc datapack add`).
    - Transparent fallback to `shutil.copy2` / `shutil.copytree` on non-APFS volumes, cross-device mounts, and non-macOS systems.
  - Upgraded power assertion in `platform.keep_awake_prefix` to `caffeinate -i -s`, preventing both idle sleep and AC-connected system sleep while servers are running.
  - Eliminated repetitive subprocess spawns via TTL caching for macOS `memory_pressure -Q` in `platform.memory_pressure_free_percent` and `sysctl machdep.cpu.brand_string` in `platform.cpu_name`.
  - Expanded `platform.tmux_path` detection to automatically find tmux on both Apple Silicon (`/opt/homebrew/bin/tmux`) and Intel Macs (`/usr/local/bin/tmux` / MacPorts).
  - Added `.DS_Store` exclusion to `COPY_SKIP` and backup archive creation, keeping server directories and backup archives clean of macOS Finder metadata.
- **Automated Tests:**
  - Added `tests/test_curseforge.py` with 9 unit tests covering Murmur2 hashing, key storage, masking, redaction, publish-sweep detection, search, null `downloadUrl` fallback, `cf:<slug>` adding, and download progress hooks.
  - Added unit tests in `tests/test_stop_fix.py` validating `stop_each`, `start_each`, `restart_each`, `backup_each` fleet progress bar activation, failure handling, and `RichReporter` progress interception.
  - Added unit tests in `tests/test_worlds.py` validating Anvil `.mca` region defragmentation math, data preservation, dry-run safety, and `mc world compact` / `mc world optimize` CLI execution.
  - Added `tests/test_platform_mac.py` validating APFS file/tree cloning, fallback handling, `caffeinate -i -s` arguments, memory pressure caching, CPU identification, and tmux path resolution.
  - Complete test suite verified: **1,409 passed, 0 failed**. Zero secret leaks verified across repository tree.
  - Strict ASCII source conformance verified (`tests/test_ascii.py`).

---

## 14. Proton VPN Port Forwarding, Network Diagnostics & Repair State Fixes

- **Accurate VPN Diagnostics (`mcctl/cli.py`):**
  - Updated `vpn_status()` to only display NAT-PMP port forwarding warnings (`NEED_NATPMP`) when the VPN container is actually healthy.
  - Eliminated false alarms when the VPN is connecting or unhealthy due to network firewall blocks.
  - Filtered Gluetun startup ASCII box-drawing tree characters (`|`, `├`, `└`, etc.) from `forward_clues()`, preventing config banners from being misreported as port forwarding failures.
- **VPN Lifecycle & Repair State Tracking (`mcctl/vpn.py`, `mcctl/repair.py`):**
  - Updated `vpn.start()` to record `save_setting("vpn_desired", True)` immediately at start initiation, ensuring user intent is remembered even if container initialization times out.
  - Updated `repair.run()` to treat the VPN as desired whenever containers exist in Docker (`dk.state(vpn.VPN) != "missing"`), preventing `mc fix` from erroneously declaring "It was stopped with 'mc vpn stop'".
- **Managed Network & Firewall Diagnosis (`mcctl/vpn.py`):**
  - Added explicit network diagnosis in `vpn.start()`: when container health checks time out while the Mac's host VPN is off (`not platform.vpn_active()`), warns that plain WireGuard UDP (port 51820) is blocked by the local network/firewall (e.g. campus or corporate Wi-Fi), and instructs the user to enable Proton VPN on macOS with "Allow LAN connections" enabled.
- **Python Compatibility:**
  - Fixed escaped quote syntax inside f-string expressions in `mcctl/cli.py` line 2294 to maintain compatibility across Python versions < 3.12.
- **Test Suite Verification:**
  - Full test suite verified: **1,409 passed, 0 failed**.


---

## 15. mc serv door, your own Ollama, and Friends on my Wi-Fi (2026-12-26)

- **The local model uses the Ollama on this Mac first** (`mcctl/llm.py`): `mc llm` no longer says Docker isn't running when
  the Ollama app answers. The Docker copy is only used without Ollama. `mc llm stop` leaves your Ollama running, and mc never
  downloads a model unless you ask. `mc doctor` reports the model.
- **`mc api <verb>`** (hidden, for mc serv): one JSON answer per request, arguments on stdin, a fixed list of checked verbs,
  no passwords or keys. Worlds mc serv runs are read only. It can explain a mod, crash, setting or problem, and suggest up to
  three settings changes that only a person can apply.
- **Friends on my Wi-Fi** (`mcctl/relay.py`), per world, off by default: the world and its console stay on this Mac and a small
  relay opens only the game and voice chat ports. Not offered while the whitelist is off, in hidden mode, or while
  EasyAuth still remembers logins by address (unpaid accounts). IP bans don't work
  for players who join this way.
- `.gitignore`: `/install/` and `/exports/`. `scripts/pre-push-check.sh` + `.githooks/pre-push` (turn on with
  `git config core.hooksPath .githooks`).

---

## 16. A menu bar menu that is easier to read and click (2026-12-26)

- **Layout** (`mcctl/menupages.py`, `menubar_mac.py`): a world picker (every world, each with Start or Stop) and four named
  tabs: Overview, Players, Settings, More. Larger text, rows and buttons at least 28 points high, hover highlight, tips,
  keyboard (arrows, Tab, Return, Esc) and VoiceOver.
- **Clicks answer at once**: "Starting..." or "Stopping...", then a tick or the reason it failed, in the menu.
- **The icon stays by default** (new switch "Keep the icon when nothing runs"). A crash shows a triangle, not a dot.
- **mc serv**: "Open mc serv" appears while its page answers on this Mac (`mcserve_url`, default http://localhost:8080).
  Worlds mc serv runs are marked and stopped there.
- **Updates** (`mcctl/menubar.py`): `mc agent hold` now keeps the icon on its current code too, and an icon that lands behind
  the notch after restarting itself starts afresh once.


---

## 17. A running world is never called stopped because of where mc was run (2026-12-27)

- **Fixed:** run from inside another tmux, `mc` asked that tmux, so a running world showed as "stopped" and could be started
  twice or have its files changed. mc now always talks to your own default tmux server, and `mc console` works from inside
  another tmux (press Ctrl-b twice, then d, to leave it).
- **Second guard:** a world also counts as running when Java is working in its folder, even if tmux knows nothing about it.
  `mc` then says where it is; `mc stop` still stops it, and start, restore, upgrade and the like refuse. Changes to a world's
  files are also refused while something answers on its port.
- `mc config mcserve-url [address]` says where mc serv is when it isn't on port 8080 (this Mac's addresses only).
- **Fixed:** a Fabric mod with a raw line break or tab in its description was called broken and blocked the start, although
  Fabric loads it. `--force-mods` is no longer needed for that.
