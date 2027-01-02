# Menu bar icon (macOS)

A grass block in the menu bar with a status dot and the number of players. Click it for a menu with your worlds in it.

The dot shows the worst thing going on: green is fine, blue means something is starting, stopping or connecting, orange needs a
look, grey means nothing is running. A crash has its own shape, a red triangle, so you can tell it apart without the colour.

The icon appears when a world or the VPN starts, and by default it stays, so you can start a world from it. Turn off
"Keep the icon when nothing runs" to have it leave about 20 seconds after the last world and the VPN stop.

## Using the menu

At the top is the world picker: the world's name and how it is doing. Click it to see every world, each with its own Start or
Stop button. Click a name to look at that world. With more than seven worlds, scroll or use the "more" rows.

Under it are four tabs:

- **Overview**: status, players, the address to join (click to copy), memory, and Stop, Restart, Back up (or Start and Back up).
  It also says when another world has crashed, when internet play is down or when the background helper is not running.
- **Players**: who is on, with OP marked, and a button that copies the invite for friends.
- **Settings**: the world's settings (see below).
- **More**: World (version, port, tick time, CPU, memory, whitelist, last backup), Mac, Internet, Activity and Menu bar.

A button answers as soon as you click it: "Starting..." or "Stopping...", then a tick, or the reason it failed. The reason
stays until you click it away or ask for something else. Stopping or restarting with players on asks first.

Rows that copy have a copy symbol, rows that lead somewhere have an arrow, and buttons light up under the pointer and show a
tip. With the keyboard: arrows and Tab move, Return or Space presses, Esc closes the list of worlds and then the menu.
VoiceOver can read and press everything.

## mc serv

When the mc serv web page answers on this Mac, "Open mc serv" appears beside "Open Dashboard". The address is
http://localhost:8080 unless you change it under More, Menu bar. Only an address on this Mac is accepted.

Worlds that mc serv runs are marked "run by mc serv". This app does not stop them or change their settings: the Stop button
opens mc serv, where you can.

## Install or update

    cd "/path/to/Minecraft Local"
    git pull
    ./install.sh

`./install.sh` installs PyObjC on a Mac (that is what draws the icon). Check it with:

    .venv/bin/python -c "import AppKit; print('PyObjC ok')"

## Show it

    mc start                 a world starts -> the icon appears
    mc vpn start             the VPN starts -> the icon appears
    mc menubar               show it now
    mc menubar --stay        show it now and keep it until you quit it, whatever the switch says

## Control it

    mc menubar status        is it running, where did it put itself, the last lines of its log
    mc menubar restart       take it away and show it again on the newest code (add --stay to keep it)
    mc menubar stop          take it away now (servers keep running)
    mc menubar off           never show it by itself
    mc menubar on            show it by itself again (the default)

In the icon: left click opens the menu. Right click (or Control-click) gives Open Dashboard, Open mc serv, Show Player Count,
Keep Icon When Nothing Runs and Quit. Click anywhere else, or switch to another app, and the menu closes. More, Menu bar has
switches for the player count, for showing the icon when a world starts, for keeping it when nothing runs and for the cats.
Quit always takes the icon away, until the next time a world starts.

## Staying up

The icon is built to survive its own mistakes, and to come back if it does die:

- **Nothing AppKit calls can throw into it.** A click, a redraw, a menu action or a timer that hits a bug is logged once (`menubar problem: ... failed` and a
  traceback in `logs/menubar.log`; the full traceback also goes to `logs/mc-errors.log`) and the icon carries on. The same trouble is not logged again.
- **One bad server does not blind it.** If a server's details cannot be read, that server still shows (its name and whether it is up) so the icon does not
  think nothing is running and leave.
- **New code is tried before it is used.** When `mcctl` changes on disk the icon waits until the files have stopped changing for about 10 seconds, then lets a
  second Python import the new code, and only restarts into it if that works. A half-saved file just means "keep running the old code" (the log says
  `mcctl changed but does not import yet`), and it looks again every 30 seconds.
- **It comes back if it crashes.** The icon keeps a heartbeat in `.mc-menubar.json`. If the background agent (`mc agent install`) finds the icon gone
  without a goodbye, and it is set to stay or a world or the VPN is on, it starts it again, at most 3 times in 15 minutes. Quit, the idle exit,
  `mc menubar stop` and `mc menubar off` all count as a goodbye and are never undone. `mc menubar status` says when the icon died and how often the agent brought it back.
- **It waits while you are working on the code.** After `mc agent hold`, the icon keeps running the code it has: it does not
  restart into changed files and does not leave. `mc agent hold off` lets it update.
- **It does not stay hidden after an update.** macOS can put an icon that has just restarted itself behind the notch. If that
  happens, it starts once more as a new program. It does this only once, so it cannot loop.
- The log is kept small: a new icon starts a fresh `logs/menubar.log` when the old one is over 512 KB (the old one stays as `menubar.log.1`).

## Cats

An ASCII cat with a small caption turns up now and then. A cat is an **avatar** (14 drawings built from the classic ASCII-cat
families: the pointed-ear `/\_/\` head with `( o.o )` eyes, the boxy `|\---/|` head, the `=( o.o )=` whiskers, the walking cat,
the loaf, the sitting cat, and dressed-up ones: wizard, king, pirate, creeper, box, fish) wearing an **emotion** (25 of them, each
with its own eyes, mouth, aura and colour: `( -.- )` and zzZ when sleepy, `( T.T )` and sob when sad, `( x.x )` and RIP when dead,
`( ^.^ )` and `<3` in love, `( 8.8 )` when cool ...) saying one of that emotion's **captions**, from "i did not push the creeper" to
"wake me when it is morning". That is about 3,500 different cats. `mc cat all` is a gallery of every avatar and every emotion;
`mc cat sleepy` or `mc cat pirate` shows one of that mood or avatar.

- in the menu, about one time in three when you open it, and only on a page that would otherwise be empty (nobody online, a
  stopped world's Players page, an empty log, no worlds yet). The place picks the mood: a sleepy or bored one when a world is
  stopped, a sad, dizzy or dead one when it crashed, a keen one while it starts, a calm, proud or smug one when no one is
  online, a curious or worried one when the log is empty;
- as a one-line cat at the end of a notification when something went well (start, stop, restart, backup, invite), about one time in four.
  The action picks the mood: an excited one for a start, a sleepy one for a stop, a proud one for a backup;
- after everyday commands such as `mc start` (excited), `mc stop` (sleepy), `mc backup` (proud), `mc doctor` (curious or worried),
  about one time in five.

`mc cat off` (or the Cats switch under More, Menu bar, or MC_NO_CAT=1) keeps them all away, `mc cat on` brings them back.

## If you cannot see it

    mc menubar status        the "menubar: status item ..." line says where it is and whether anything was drawn
    mc menubar preview       draws the icon and every page into logs/menubar-preview/*.png with the real drawing code
    tail -40 logs/menubar.log

- `mc menubar status` ends with a `Verdict:` line that says all this in words. The macOS line `Task policy set failed` in the log is harmless noise.
- `drawn=0` means macOS never displayed the icon: the menu bar is full (the notch, a menu bar manager's hidden section),
  or System Settings > Menu Bar > Allow in the Menu Bar has "Python" switched off. Until it is drawn the bar shows the letters MC.
- `draw_errors` above 0 means the drawing code failed: the traceback is in logs/menubar.log.
- Running it in the foreground shows errors live: `mc menubar stop` then `.venv/bin/python -m mcctl menubar run --stay`.

## Settings

The Settings tab changes the chosen world through the same code as `mc set`: switches (players can fight, flight, hardcore,
whitelist, start by itself, restart after a crash, back up on stop), and arrows for numbers and choices (view and simulation
distance, max players, spawn protection, kick if idle, backups kept, memory, difficulty, game mode, memory cleanup). A star
marks what needs a restart, and a button restarts the world for you. Paid accounts only, the server list message and the port
are shown or left alone, never changed here: use `mc set`.

## Files

`mcctl/menuicon.py` (the cube), `mcctl/menupages.py` (what each page says, layout, click targets; pure),
`mcctl/menubar.py` (collecting, buttons, when the icon lives), `mcctl/menubar_mac.py` (the only file that draws),
`tests/test_menubar.py`. Log: `logs/menubar.log`. Lock: `.mc-menubar.lock`.
