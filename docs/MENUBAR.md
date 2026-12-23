# Menu bar icon (macOS)

A grass block in the menu bar with a status dot (and the number of players). Click it for a small, calm menu: the block with a one-line
headline ("main online | 2 players"), a chip per server (only when there are two or more), a row of seven page icons (Overview, Players,
Network, System, Activity, Server settings, Menu bar) of which only the open one is tinted, the page itself in rounded cards, and a quiet
footer with Open Dashboard and Quit. The Overview offers only what the server can do now: Stop, Restart and Back up while it runs, Start and
Back up while it is stopped. It appears by itself when a server or the VPN starts, and leaves about 20 seconds after both are off.

## Install or update

    cd "/path/to/Minecraft Local"
    git pull
    ./install.sh

`./install.sh` installs PyObjC on a Mac (that is what draws the icon). Check it with:

    .venv/bin/python -c "import AppKit; print('PyObjC ok')"

## Show it

    mc start                 a server starts -> the icon appears
    mc vpn start             the VPN starts  -> the icon appears
    mc menubar               show it now (needs a server or the VPN to be on)
    mc menubar --stay        show it now and keep it even when nothing is running

## Control it

    mc menubar status        is it running, where did it put itself, the last lines of its log
    mc menubar restart       take it away and show it again on the newest code (add --stay to keep it)
    mc menubar stop          take it away now (servers keep running)
    mc menubar off           never show it by itself
    mc menubar on            show it by itself again (the default)

In the icon: left click opens the menu, right click (or Control-click) gives Open Dashboard / Show Player Count / Quit.
Click anywhere else, or switch to another app, and it closes. The Menu bar page has switches for the player count,
for showing the icon with a server or the VPN, and for the occasional ASCII cat (`mc cat on|off` does the same).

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
  without a goodbye while a server or the VPN is on, it starts it again, at most 3 times in 15 minutes. Quit, the 20-second idle exit, `mc menubar stop` and
  `mc menubar off` all count as a goodbye and are never undone. `mc menubar status` says when the icon died and how often the agent brought it back.
- The log is kept small: a new icon starts a fresh `logs/menubar.log` when the old one is over 512 KB (the old one stays as `menubar.log.1`).

## Cats

An ASCII cat with a small caption turns up now and then. A cat is an **avatar** (14 drawings built from the classic ASCII-cat
families: the pointed-ear `/\_/\` head with `( o.o )` eyes, the boxy `|\---/|` head, the `=( o.o )=` whiskers, the walking cat,
the loaf, the sitting cat, and dressed-up ones: wizard, king, pirate, creeper, box, fish) wearing an **emotion** (25 of them, each
with its own eyes, mouth, aura and colour: `( -.- )` and zzZ when sleepy, `( T.T )` and sob when sad, `( x.x )` and RIP when dead,
`( ^.^ )` and `<3` in love, `( 8.8 )` when cool ...) saying one of that emotion's **captions**, from "i did not push the creeper" to
"wake me when it is morning". That is about 3,500 different cats. `mc cat all` is a gallery of every avatar and every emotion;
`mc cat sleepy` or `mc cat pirate` shows one of that mood or avatar.

- in the popover, with a one in three chance each time you open it, in an empty corner. The place picks the mood: a sleepy or bored
  one when a server is stopped, a sad, dizzy or dead one when it crashed, a keen one while it starts, a calm, proud or smug one when no
  one is online, a curious or worried one when the log is empty, any of them on the Menu bar page and the Access tab;
- as a one-line cat at the end of a notification when something went well (start, stop, restart, backup, invite), about one time in four.
  The action picks the mood: an excited one for a start, a sleepy one for a stop, a proud one for a backup;
- after everyday commands such as `mc start` (excited), `mc stop` (sleepy), `mc backup` (proud), `mc doctor` (curious or worried),
  about one time in five.

`mc cat off` (or the Cats switch on the Menu bar page, or MC_NO_CAT=1) keeps them all away, `mc cat on` brings them back.

## If you cannot see it

    mc menubar status        the "menubar: status item ..." line says where it is and whether anything was drawn
    mc menubar preview       draws the icon and every page into logs/menubar-preview/*.png with the real drawing code
    tail -40 logs/menubar.log

- `mc menubar status` ends with a `Verdict:` line that says all this in words. The macOS line `Task policy set failed` in the log is harmless noise.
- `drawn=0` means macOS never displayed the icon: the menu bar is full (the notch, a menu bar manager's hidden section),
  or System Settings > Menu Bar > Allow in the Menu Bar has "Python" switched off. Until it is drawn the bar shows the letters MC.
- `draw_errors` above 0 means the drawing code failed: the traceback is in logs/menubar.log.
- Running it in the foreground shows errors live: `mc menubar stop` then `.venv/bin/python -m mcctl menubar run --stay`.

## Server settings editor

The Server settings page edits the selected server through the same code as `mc set`: switches (PvP, flight, hardcore,
whitelist, autostart, restart after a crash, back up on stop), steppers for numbers (view and simulation distance, max players,
spawn protection, idle kick, backups kept, RAM) and for choices (difficulty, game mode, garbage collector). A star marks what
needs a restart and a button restarts the server for you (it asks first if players are on). Online mode and the port are never
changed from here: use `mc set`.

## Files

`mcctl/menuicon.py` (the cube), `mcctl/menupages.py` (what each page says, layout, click targets; pure),
`mcctl/menubar.py` (collecting, buttons, when the icon lives), `mcctl/menubar_mac.py` (the only file that draws),
`tests/test_menubar.py`. Log: `logs/menubar.log`. Lock: `.mc-menubar.lock`.
