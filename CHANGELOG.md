# Changelog

All notable changes to this project are written here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Menu bar icon (macOS).** `mc menubar` shows a status dot and the player count, with pages for players, the network, the system and recent activity.
- **Mod checks before launch.** `mc start` refuses a server with blocking mod problems (`--force-mods` overrides), keeps the last set
  of mods that booted (`mc mods rollback --good`), and `mc crash` names the mod behind a crash.
- **`mc pregen` and `mc tune`.** Pre-generate the world around spawn with Chunky; `mc tune` checks performance mods and warns about
  Low Power Mode, a hot CPU or battery power on a Mac. Java 25 compact object headers are a setting.
- **OpenVPN over TCP** for the container's VPN (`mc vpn setup --openvpn`), for networks that drop WireGuard.
- **Sharing a folder with the mcserve web portal.** Both tools take the same locks; a world mcserve runs shows "managed by mcserve"
  and mc leaves it alone (`servers/<name>/.mcserve-run.json`).
- Moderation, chat and admin actions, world tools, idle stop, health and sysinfo commands, `mc help` / `mc commands`.

### Fixed
- **Windows, text files.** `server.properties`, the logs and mc's own files are read and written as UTF-8 instead of the Windows code
  page, so a non-ASCII server name or message stays intact. A `server.properties` that is not UTF-8 (written by an older mc or by hand)
  still reads, and changing one setting leaves every other line byte for byte as it was, line endings included.
- **Windows, without administrator rights.** `mc agent install` no longer fails with "Access is denied" for a user who is not an
  administrator: the task then starts the agent when that user logs on, instead of when any user does.
- **Docker or RCON not answering.** A silent Docker is no longer read as "stopped": `mc stop`, `mc kill`, backups and world changes
  refuse, and the agent leaves the server alone until Docker replies.
- **Countdowns and crash restarts.** Stopping a server drops its pending restart, and neither a countdown nor the agent starts a server
  that was stopped meanwhile.
- **`mc world compact`** only moves chunks; a region file that does not add up is left as it was and named in a warning. The
  `--upgrade` step now stops the server when the conversion is done and allows up to 6 hours.
- **Worlds run by mcserve** are reached over RCON only, and are not backed up unless saving can be paused.

## [3.1.0] - 2026-12-06

The first public version: a command line and a dashboard for running Minecraft servers on your own machine.

### Added
- **Servers.** Create, start, stop, restart (with countdown warnings), clone, rename, delete (into `backups/`), upgrade to another
  Minecraft version, and run natively in tmux or in a Docker container on the same folder. Loaders: Fabric, Quilt, NeoForge, Forge,
  Paper and vanilla. Java runtimes are downloaded per Minecraft version.
- **A dashboard** (`mc` alone): Live console with a command line, Overview, Players, Game, Files (editor, import and export), Mods and
  datapacks, Backups, Network, Settings and Resources, with a status bar on every tab.
- **A background agent** (launchd on macOS, systemd on Linux, Task Scheduler on Windows 11): autostart, crash restarts, scheduled backups and restarts,
  notifications, alerts to a Discord webhook, and care of the VPN stack.
- **Windows 11.** Servers run natively without tmux through a detached subprocess runner, with `install.ps1` to set it up and `mc.ps1` / `mc.cmd` launchers.
- **Mods.** Modrinth search, install with dependencies, update and pin; `mc mods doctor` finds what is missing, in conflict or built for
  the wrong version, and fixes the safe cases; `mc mods config` checks every mod's config file; optional notes on a new mod from a tiny
  local model; `.mrpack` import and export.
- **Players.** Operators, whitelist, bans, kicks, messages, per-player profiles, offline-mode logins with EasyAuth, and UUID migration
  when switching modes. `mc game` helpers for time, weather, teleports, items and the border.
- **Backups** that are verified, with retention, offsite copies and a restore that keeps the current world.
- **Internet play.** A ProtonVPN port forward in Docker (`mc vpn`), a sign-in proxy for launchers, share modes (`hidden`, `local`),
  Simple Voice Chat through the forwarded address, `mc net auth`, `mc vpn test` (shows which hop of the path fails), `mc fix`
  (repairs what it can, in order) and `mc speedtest`. `mc remote` and `mc deploy` run servers on a VPS.
- **Diagnostics.** `mc doctor`, `mc support` (redacted), an event log and resource history.
- **Safety.** Atomic writes, per-server operation locks, disk-space checks, an error log, validated console input, owner-only secret
  files, and a rule that nothing is ever deleted: worlds and servers are moved into `backups/`.
- **Project files.** README, LICENSE (MIT), CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, issue and pull-request templates, continuous
  integration on Ubuntu, macOS and Windows, Dependabot, ruff, and `scripts/make_screenshots.py` for the pictures in `docs/images/`.

### Fixed
- **Windows.** `mc delete` and `mc rename` move the server's folder instead of failing half way, a busy server says what it is busy
  with, `mc mods config --fix` handles configs in sub-folders, and secret files are closed to other users.
- **Windows, running servers.** The dashboard shows a running native server as running instead of stopped, and a console command
  waiting its turn keeps waiting instead of failing after about 10 seconds.
- **Windows, the background agent.** The task that `mc agent install` registers can now find mcctl and your servers. If you installed
  the agent before, run `mc agent install` again.
- **Windows, keeping the agent alive.** The scheduled task has no time limit and keeps running on battery, the agent reloads
  itself when mcctl's code changes, servers it started keep running when the agent is uninstalled, and it runs without a console
  window.
