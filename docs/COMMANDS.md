# Every `mc` command

Generated from the CLI itself. Add `-s NAME` (or `-s all`) to act on a server; `mc -r REMOTE ...` runs on a VPS;
`mc COMMAND -h` shows every option. Run `mc` alone for the live dashboard (Ctrl+P = command palette).

In the dashboard's Live tab: plain text is a server command; `/start`, `/game time night`, `/backup`... run these `mc` commands.

```
mc access [mode]                     Who may join: mc access open | whitelist | maintenance. Without a word, shows the current mode.
mc agent                             Background agent: autostart, crash restarts, schedules, notifications.
mc agent changes                     Show what the background agent has changed and why.
mc agent hold <state>                Development switch: while on, the agent keeps running when mcctl's code changes (it used to restart on every save).
mc agent install                     Start the agent now and at every login.
mc agent logs                        Show what the agent has been doing.
mc agent notify <what> <state>       Mac notifications for crashes or player joins.
mc agent reload                      Restart the agent now so it runs the current code (after a hold).
mc agent uninstall                   Remove the agent.
mc alerts                            Alerts (lag, RAM, disk, internet address) by Mac notification and optional Discord webhook.
mc alerts joins <state>              Also post joins/leaves to the Discord webhook.
mc alerts off
mc alerts on
mc alerts test                       Send a test alert through every channel.
mc alerts webhook <url>              Send alerts to a Discord channel (the URL is a secret: stored owner-only, never shown).
mc backup                            World backups.
mc backup auto <state>               Back up automatically on every stop.
mc backup list                       List backups (newest first).
mc backup prune [keep]               Delete old zip backups, keeping the newest N.
mc backup push [remote_name]         Copy the newest verified backup to a remote machine (nothing is deleted there).
mc backup restore [which]            Restore a backup (current world is kept in backups/). Without a name or number, pick one from the list.
mc backup verify [which]             Check backups are readable zips containing a world.
mc ban <name> [reason]               Ban a player, for good or for a while (mc ban NAME 3d griefing). Works while the server is stopped.
mc ban-ip <target> [reason]          Ban an address (not available in hidden mode, where everyone arrives from the same one).
mc bans                              Banned players (with how long is left) and banned addresses.
mc blocklist                         Names that may not join: patterns (regular expressions); a matching name is banned when it joins.
mc blocklist add <pattern>           Block names matching a pattern, e.g. '^admin' or 'xX.*Xx'. The background agent bans a match within about 30 seconds of joining.
mc blocklist list                    Show the blocked name patterns.
mc blocklist remove <pattern>        Stop blocking a pattern.
mc cancel                            Cancel a restart/stop countdown (mc restart --in 5m).
mc cat [setting]                     Show a cat. `mc cat off` / `mc cat on` turns the occasional cats after commands off/on; `mc cat often` / `mc cat always`
mc chat                              The chat on its own: follow it live (Ctrl+C leaves), search the old logs (--search), or say something (--send, --talk).
mc clone <source> <new>              Copy a server's mods and settings into a new server.
mc cmd <command>                     Run any server console command and show the reply.
mc commands [topic]                  List all mc commands with descriptions, or inspect a specific command.
mc config                            Tool-wide settings (CurseForge API key, where mc serv is).
mc config curseforge-key [key]       Set, view or clear the CurseForge API key (stored securely in .mc-settings.json with 0600 permissions).
mc config mcserve-url [url]          Show or change where mc looks for mc serv (the menu bar's "Open mc serv" uses it). This Mac's addresses only.
mc console                           Live server console (type commands; Ctrl-b then d to leave it running). Only the chat: mc chat. Everything at once: mc.
mc cracked [state]                   Let non-Mojang ("cracked") accounts join: on (adds EasyAuth logins) / off. No argument shows the state.
mc crash                             Explain why the server last crashed.
mc create [name]                     Create a new server (asks questions if you leave things out).
mc dash                              Open the interactive dashboard.
mc datapack                          Datapacks: list, add, remove.
mc datapack add <path>               Add a datapack to the world (a running server runs /reload).
mc datapack install <names>          Install datapacks from Modrinth (a running server runs /reload).
mc datapack remove [name]            Move a datapack out of the world into backups/. Without a name, pick one from the list.
mc datapack search <query>           Find datapacks on Modrinth that work on this server's version.
mc datapack update                   Update Modrinth datapacks that have a newer build.
mc delete <name>                     Move a server into backups/ (never erased).
mc deop <names>                      Remove operator.
mc deploy <remote_name>              Copy a stopped server to a remote with rsync (never deletes anything remotely).
mc do [action] [words]               Do one admin thing: mc do heal Steve, mc do day, mc do count-entities. Without an action, lists them all.
mc doctor                            Check for lag, VPN, firewall, port and security problems.
mc down [which]                      Stop server(s); stops the Docker VPN when nothing else is running.
mc events                            What happened recently: starts, stops, backups, crashes, joins, alerts.
mc fix                               Repair everything mc can, in order: Docker, servers, share mode, the internet path, voice chat. Safe to run any time. Also: mc fix all (and the mods), mc fix auto on|off (the agent does the mods by itself).
mc fix all                           Everything `mc fix` does, plus the mods of every stopped server: missing libraries installed, old mods updated, junk moved to backups/.
mc fix auto [state]                  Let the background agent repair the mods of stopped servers by itself (every 30 minutes). Off unless you turn it on.
mc fly [state]                       Allow or forbid flying (server allow-flight). No argument shows the state.
mc game                              In-game helpers: time, weather, modes, teleports, items, border, who's where, stats, feed.
mc game border [size]                Show the world border, or set its size.
mc game feed [lines]                 Recent joins, leaves, chat, advancements and deaths.
mc game give <name> <thing> [count]  Give a player items: mc game give Steve diamond 16
mc game info                         World summary: version, seed, day, border, difficulty, who's online.
mc game mode <mode> <name>           Set a player's game mode: mc game mode creative Steve
mc game save                         Flush the world to disk right now (no backup).
mc game seed                         Show the world seed.
mc game spawn <x> <y> <z>            Set the world spawn point.
mc game time <value>                 Set the time of day.
mc game top [stat]                   Leaderboard from the world's stats (works while the server is stopped).
mc game tp <who> <target>            Teleport a player to another player or to coordinates.
mc game weather <kind> [minutes]     Change the weather.
mc game where [name]                 Where players are (coordinates + dimension).
mc health                            One traffic-light answer: is the server healthy, and if not, what to do (speed, memory, disk, crashes, backups, mods, security).
mc help [topic]                      Show help for any command, or the full list of commands.
mc info                              Addresses players use to join (what your share mode allows: see mc share mode).
mc kick <name> [reason]              Kick a player.
mc kill [which]                      Force-stop a frozen server (loses progress since the last autosave): mc kill, mc kill all.
mc lan                               Let friends on your Wi-Fi join by a name, not the number (the same as: mc share mode local).
mc llm                               A small language model on this Mac (your own Ollama, or a copy in Docker) that reads a new mod's page and explains things. mc only ever shows what it says.
mc llm model [name]                  Show or change the model (see ollama.com/library; a small one is plenty). Nothing is downloaded.
mc llm notes <state>                 Turn the notes after each new mod install on or off (the model stays available for `mc mods explain`).
mc llm start                         Use the Ollama on this Mac. Without one, run a copy in Docker (first time: downloads about 1 GB).
mc llm stop                          Stop using the model. Removes mc's own Docker copy only; your Ollama app is left running.
mc loaders                           What you can run: Fabric, Quilt, NeoForge, Forge, Paper or vanilla, and what each is for.
mc logs [lines]                      Show the server log.
mc menubar                           Menu bar icon (macOS): servers, Docker, VPN and players in a small popover.
mc menubar off                       Never show the icon by itself (mc menubar still works).
mc menubar on                        Show the icon whenever a server starts (the default).
mc menubar preview                   Draw the icon and every page into PNG files (logs/menubar-preview) to see how it really looks.
mc menubar restart                   Take the icon away and show it again, on the newest code.
mc menubar status                    Is the icon running, and where did it put itself on the screen.
mc menubar stop                      Take the icon away now (servers keep running).
mc mods                              Mods from Modrinth (filtered to the server's version + loader).
mc mods add [names]                  Install mods (+ required dependencies), or a named set with --preset.
mc mods add-jar <path>               Copy a downloaded mod or plugin .jar into mods/ or plugins/ (for ones that aren't on Modrinth); it must suit this server's loader.
mc mods config                       Look at every mod's config file: unreadable ones, empty ones, and Simple Voice Chat's port. --fix repairs them.
mc mods curseforge-key [key]         Set, view or clear the CurseForge API key.
mc mods disable [name]               Switch a mod off without removing it (the way to find which mod crashes the server). Stop the server first. Undo: mc mods enable.
mc mods doctor [jar]                 Find mods that need something (a library, setup, another version) or clash, and say how to fix it.
mc mods enable [name]                Switch a mod that was switched off back on. Stop the server first.
mc mods explain <name>               Have the small local model read a mod's page and say what it does and what setup it needs (uses your Ollama).
mc mods pin [name]                   Keep a mod at its current version. Without a name, pick one from the list.
mc mods remove [names]               Uninstall mods. Without a name, pick one from the list.
mc mods rollback [number]            Put the mods folder back as it was in a saved copy. What it replaces is kept too, so this can be undone. Stop the server first.
mc mods search <query>               Find mods that work on this server.
mc mods snapshots                    The saved copies of the mods folder (one is made before every add, remove, update and switch). Roll back with: mc mods rollback N.
mc mods unpin [name]                 Allow a pinned mod to update again. Without a name, pick one from the list.
mc mods update                       Update all unpinned mods.
mc net                               Network checks.
mc net auth                          Which Minecraft/Microsoft sign-in servers this network lets through, straight and via the Docker VPN proxy.
mc op <names>                        Make players operators.
mc pack                              Modpacks for friends' game clients.
mc pack clear                        Stop offering a resource pack.
mc pack export [folder]              Make a .mrpack of the client mods players need (import it in Modrinth App / Prism).
mc pack set <url>                    Offer a resource pack to players when they join (downloads it once to compute the checksum).
mc password                          EasyAuth login passwords.
mc password reset <name>             Forgotten password: lets the player /register again.
mc password set <name> <password>    Set a player's login password.
mc player <name>                     Everything known about one player: roles, ban, playtime, deaths, advancements, last seen.
mc players                           Everyone the server knows: online, ops, whitelist, bans.
mc pregen                            Make the land around spawn ahead of time with Chunky, so exploring new terrain isn't slow.
mc pregen cancel                     Stop the pre-generation for good (what is made so far stays).
mc pregen pause                      Pause the pre-generation (continue it with: pregen resume).
mc pregen resume                     Carry on with a paused pre-generation.
mc pregen start                      Pre-generate the world around spawn (installs Chunky first if it is missing).
mc pregen status                     How far the pre-generation has got.
mc private                           Hide this Mac: friends join only through the internet address (the same as: mc share mode hidden).
mc ram [gb]                          Show or change the server's max RAM.
mc remote                            Remote machines (a VPS) you run mc on over SSH: mc -r vps status.
mc remote add <name> <target>        Save a remote.
mc remote list                       Saved remotes.
mc remote remove [name]              Forget a remote (touches nothing on it). Without a name, pick one from the list.
mc remote setup [name]               Install mc itself on the remote (copies the tool only, no worlds). Without a name, pick one from the list.
mc rename <new>                      Rename the selected server (its folder, backups and settings move with it). Stop it first.
mc res                               System + server resource usage (CPU, RAM, disk, network, lag).
mc restart [which]                   Stop then start: mc restart, mc restart all.
mc runtime [where]                   Show or change where a server runs: natively (tmux) or in a Docker container. Same folder either way.
mc say <message>                     Broadcast a chat message.
mc schedule [kind] [value]           Automatic backups / daily restarts: mc schedule backup 6h | mc schedule restart 05:00.
mc servers                           List all servers with version, port, RAM, state and players.
mc set [key] [value]                 Show all settings, or change one: mc set difficulty hard.
mc share                             Invite message for friends, and how they find your server (hidden, or by a local name).
mc share mode [choice]               Show or choose how friends find your server: hidden (only the Docker VPN address) or local (a name, not the number).
mc speedtest                         Latency to the server, to each address people join by, and to each connected player.
mc start [which]                     Start the server (several can run at once): mc start, mc start all.
mc status                            State, players, mods and settings at a glance.
mc stop [which]                      Stop and save: mc stop, mc stop all. One that won't stop doesn't keep the others running; add --force to kill it after 2 minutes.
mc support                           Everything useful for a bug report in one block (copied to the clipboard; passwords and keys are stripped).
mc sysinfo                           This Mac and every server in one place: system, CPU, RAM, disk, power, Java, tmux, Docker, mc version, join addresses.
mc tell <name> <message>             Send a private message to one online player.
mc tune                              Check the speed mods (chunks, game logic, memory, many players) and the Mac, and install the missing mods with --apply.
mc unban <name>                      Unban a player (works while the server is stopped).
mc unban-ip <ip>                     Lift the ban of an address.
mc up                                Start server(s) + the Docker VPN (internet play) when it's set up.
mc upgrade [version]                 Move a server (and its mods) to another Minecraft version, safely.
mc use [name]                        Pick the default server.
mc versions                          Minecraft versions you can create a server on (newest first), with the loaders that support each.
mc vpn                               Internet play: ProtonVPN port forwarding in Docker (paid Proton plan). Friends join the VPN's IP and forwarded port; the Mac stays off the VPN so LAN play keeps working.
mc vpn address                       Show (and copy) the address friends use to join from the internet.
mc vpn fix                           Check the internet path and repair it: recreates the VPN when the tunnel, port or forwarder is bad (the address changes), then checks again.
mc vpn forward [name]                Choose which server the internet address leads to (Proton forwards one port, so one server is public).
mc vpn logs [which]                  Show container logs (the forwarded port shows up in the vpn logs).
mc vpn mtu [value]                   Show or set the container tunnel's packet size. A smaller one helps when this Mac's own VPN is on (a tunnel inside a tunnel).
mc vpn proxy                         Settings for your launcher's sign-in proxy (so Microsoft sign-in works without a Mac-wide VPN).
mc vpn setup                         Save your ProtonVPN WireGuard key (made with NAT-PMP / Port Forwarding ticked) and turn the Docker VPN on.
mc vpn start
mc vpn status                        Show the VPN, the forwarder, the internet address and what is wrong (same as plain `mc vpn`).
mc vpn stop [target]                 Stop the VPN stack, or pass 'all' to stop all running worlds and the VPN: mc vpn stop all.
mc vpn test                          Check every hop of the internet path (VPN, forwarded port, redirect, forwarder, server) and show where it stops.
mc vpn voice                         Simple Voice Chat through the internet address: where audio goes and the address players are given. Rewrites it when it is stale.
mc whitelist                         Whitelist: list, add, remove, on, off. `mc whitelist NAME` adds NAME.
mc whitelist add <names>
mc whitelist export [file]           Write the whitelist's names, one per line.
mc whitelist import <file>           Add every name in a file. Lines that aren't player names are reported and skipped.
mc whitelist off
mc whitelist on
mc whitelist online
mc whitelist remove <names>
mc world                             List, import, export, rename or duplicate the world, or start a new one.
mc world compact [which]             Defragment and compact region (.mca) files to reclaim disk space: mc world compact.
mc world duplicate <new>             Make a new server with a copy of this world, the same mods and settings. Stop this server first.
mc world export [folder]             Zip the world to share it, or copy it into your singleplayer saves (--singleplayer).
mc world import [path]               Swap in a world from a .zip or folder (old one kept). A world from a newer Minecraft than the server is refused.
mc world list                        The world, the worlds that were put aside, and the backups: size, Minecraft version, seed, and how to bring each back.
mc world new                         Put the world aside (into backups/) and make a new one the next time the server starts. Stop the server first.
mc world optimize [which]            Optimize and compact world files: mc world optimize.
mc world rename <new>                Rename the world (its folder and level-name). Stop the server first.
```
