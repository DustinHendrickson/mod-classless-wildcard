# Client setup

Required for every player on a Classless Wildcard realm. The
[module README](../README.md) explains why.

> ## Close World of Warcraft before you run this
>
> The installer deletes your client cache for you, every time it runs, and it
> checks afterwards that the files are really gone. A running game holds those
> files open: nothing is deleted, and the installer will say so in capitals at
> the end of its report.
>
> If you see that message: close the game, delete the `Cache` folder in your WoW
> directory, and start the game again. Until you do, new items draw the wrong
> icon or a question mark and ranged weapons say "Out of range".

**One installer sets up the full Hero client:**

- every class shows as **Hero**, everywhere it appears
- the creation screen offers a **single class per race** (no class to choose)
- the creation-screen **class description** is the Hero pitch, and the leftover
  class selector is hidden
- new characters wear an **armored Hero outfit** on the creation screen
- the **Hero emblem** replaces the class icon *for the Hero only*: on unit
  frames, the raid window, calendar invites and the battleground scoreboard.
  Every other class icon is kept, so your addon can still group abilities by class
- Heroes get their own **class color**, jade, in place of the Paladin's pink:
  class-colored chat names, the raid and party frames, and enemy nameplates
- a Hero's **pet** shows in the raid window's Pets group, and the character
  sheet shows what a hunter pet or a demon gains from your stats
- your **stance, pet and totem bars share one row** under the action bar, more
  than ten forms included, laid out by the game's own code so nothing is
  blocked in combat
- a **warrior stance** can be clicked off on the stance bar, like a druid form,
  so your normal action bar comes back
- **combo points** show on your target's frame, the stock way, as they do for a
  Rogue, and in floating combat text when that option is on
- **rage and runic power off your main bar** show what the server has, instead
  of freezing at their peak after a fight
- **reagent-free auras** such as Decimation and the reagent glyphs let the
  spell cast without the reagent
- a **relic** can be dragged onto the ranged slot and shows in its flyout
- the **elemental ability variants**: the spell rows, tooltips and badged icons
  for the Fiery, Frozen, Earthen, Venomous, Arcane, Shadow and Holy versions of
  the physical strikes that have them (`--no-elemental` leaves them out)
- class spells no longer ask for a **class tool** such as an Earth Totem, so the
  tooltip drops the red `Tools:` line and the spell casts. The server clears the
  same requirement; both halves are needed or the client refuses the cast on its
  own. Reagents are untouched
- **every talent tree is opened to every class**, so the client accepts a Hero's
  cross-class talents instead of dropping them. It does NOT make spell tooltips
  count them -- the addon does that. The stock talent frame draws three trees
  and there are now thirty, so read a build in the addon's talent browser
- **talent-reduced costs can be paid**: the client checks power itself before
  it will send a cast and cannot count a cross-class talent, so its copy of
  each cost is lowered to the least any build could pay and the server
  decides. The addon writes the true cost back onto the tooltip
- **talent-shortened cooldowns can be used when they are ready**: the server
  shortens a cooldown and only ever tells the client at login, so the client ran
  its own sweep and refused the cast while the ability was up. Shield Mastery
  left Shield Block grey for the full minute on a 40 second cooldown. Its copy
  of every cooldown a talent can shorten is lowered the same way the costs are,
  and the addon writes the true cooldown onto the tooltip
- **Overpower opens on a dodge, not on a combo point**: the client lights it
  when your target has dodged, the same way the server allows it, so combo
  points from Sinister Strike or Claw never light Overpower and Overpower never
  spends them. Without this patch the client keeps asking for a combo point and
  Overpower cannot be cast
- **one class no longer locks out another's reactive abilities**: Blizzard files
  Mongoose Bite, Wolverine Bite, Overpower and Revenge in one five second
  cooldown group, and 25 other groups mix classes the same way -- Aspects with
  Stances and Presences, Kick with Pummel and Counterspell, Taunt with Growl and
  Feint. The server has always kept them apart by class and the client did not.
  Each class gets its own copy of the group, so abilities of the SAME class
  still share, as they do in stock
- **the classless items are registered with the client**, so their icons draw
  the moment a bag is opened. A stock item's icon comes from the client's own
  Item.dbc; a custom one has no row there, so nothing can draw it until the
  server answers an item query and a bag addon shows a question mark instead
- the **ClasslessWildcard** addon is installed

The creation-screen text is a *signed* interface file, so the installer also applies
the well-known "allow custom interface" patch to `Wow.exe` (backed up first,
reversible with `--uninstall`). **Close World of Warcraft before installing.**

### About that cache

The client keeps its own copy of every item, spell and creature the server has
ever told it about, in

```
<your WoW folder>\Cache\WDB\<locale>\
```

for example `C:\Games\World of Warcraft\Cache\WDB\enUS\`. That copy is
stale the moment the realm's data changes, and a stale entry does not fix itself:
an item cached before its stats existed keeps drawing a red question mark and
refuses to equip, and a ranged weapon cached with no range keeps answering "Out
of range" whatever the database now says.

The installer deletes it, counts what it deleted, and tells you if anything
survived. One case it cannot cover: the realm applying new SQL without you
re-running the installer. Changed items reach you through the server, not the
patch, so nothing has cleared your cache. Delete `Cache` and log back in.

Deleting it is always safe. It is a cache: nothing of yours lives there, and the
client fills it in again as you play.

`--uninstall` restores everything the installer changed, `Wow.exe` included.

> The Hero emblem and the elemental ability icons are painted with the Python **Pillow**
> library. The installer installs it with pip when it is missing and stops if it cannot.

---

## What you need

- Your **World of Warcraft 3.3.5a** folder, the one with `Wow.exe` and `Data` in it.
- **Python 3** (any version from 3.7 up).
  Windows: get it from [python.org/downloads](https://www.python.org/downloads/) and
  tick **"Add python.exe to PATH"** on the first screen of the installer.
  Mac: the one that comes with Xcode's command line tools is enough.
- On a **Mac**: the realm's Mac client, `World of Warcraft.app`, in your WoW folder beside
  `Data`. See [macOS](#macos) below.
- For a **Switch**: the realm's Switch client, `WoW.nro` and `Wow.elf`, in `/switch/wow` on the
  SD card beside `Data`, and a PC to put the card in. See [Nintendo Switch](#nintendo-switch) below.
- For **Android**: the realm's Android client, the `.apk` file, in your PC's WoW folder beside
  `Data`, and a way to copy files to the phone. See [Android](#android) below.

Nothing else. No compiler, no StormLib, no MPQ editor, no extra downloads.

> The Hero emblem and the elemental ability icons are painted with the Python
> **Pillow** imaging library, so the install needs it. `install.bat`, `install.sh`
> and `install.py` each install it with pip when it is missing, and stop if that
> fails. Nothing else is downloaded.

---

## Install

### Windows

**Double-click `install.bat`.**

The first run asks for your WoW folder and remembers it in `install_path.txt`
beside the installer, so later runs go straight through without asking. Edit that
file to point somewhere else, or delete it to be asked again. You can also write
it yourself before the first run: one line holding the path, and lines starting
with `#` are ignored. Dragging your WoW folder onto `install.bat` still works and
takes priority over the file.

The installer shows what it is about to do and confirms once before touching
anything. **Close World of Warcraft first**, because the install patches
`Wow.exe`, which the running game locks.

### Windows, with the client built from source

If you play on the client you build yourself from
[dustins-client](https://github.com/DustinHendrickson/dustins-client) (`Wow64.exe` or
`WowClient64.exe` in its `bin/Win` folder, with `Data` copied in beside them), point the
installer at that folder: `install.bat "C:\path\to\dustins-client\bin\Win"`.

Every build is different, so the first install onto each one works its changes out on
your PC from the program and the `.map` file the build writes beside it (`Wow64.map`,
`WowClient64.map`), and checks them by running the patched code. It downloads three Python
libraries for that (`capstone`, `unicorn` and `keystone-engine`), the way it downloads
Pillow, and takes a minute or two longer, once per build. Both programs are patched when
both are there; each one you had is kept as `<name>.classless-bak` and comes back with
`--uninstall`. Rebuilding the client replaces the programs, so run the installer again
after each build. The 32-bit `Wow32.exe` is not patched.

### macOS

The Mac client is `World of Warcraft.app`, the realm's Mac build, kept in your WoW
folder next to `Data`. The installer patches it the way it patches `Wow.exe` on
Windows:

```bash
./install.sh "/path/to/World of Warcraft"
```

The folder is the one that holds `Data` (and `World of Warcraft.app`). The
installer keeps the app you have as `World of Warcraft.app.classless-bak`,
patches it, and signs it again, which macOS needs before it will start it. Then
it installs the data patches and the addon, as on Windows. If the app cannot be
patched, it stops before touching anything else.

The folder is remembered, so later runs only need `./install.sh`.

If Homebrew's Python refuses to install Pillow, the installer sets up a Python
of its own in `client-patch/.venv` and uses that.

### Nintendo Switch

The Switch client is the realm's Switch build: `WoW.nro` and `Wow.elf`. Put both in
`/switch/wow` on the SD card, next to `Data`. The installer runs on a PC: put the SD card in
the PC (or reach it any other way the PC can open), then point the installer at that folder
on the card, for example:

```
install.bat "E:\switch\wow"
```

or `./install.sh "/Volumes/SWITCH/switch/wow"` on a Mac or Linux PC. Everything is written
straight onto the card: `WoW.nro` is patched (the one you had is kept as
`WoW.nro.classless-bak`), the patch archives go into `Data`, the addon into
`Interface/AddOns`, and the cache is cleared. Nothing has to be copied by hand. Put the card
back in the Switch and start the game as usual.

The first install onto a new build of `WoW.nro` takes a minute or two longer: the installer
reads `Wow.elf` to work out where the changes go in that build, and checks them by running
the patched code before it writes anything. It downloads two Python libraries for that
(`capstone` and `unicorn`), the way it downloads Pillow. The same happens once for a new
build of the Mac app.

### Android

The Android client is the realm's APK (for example `WoW-3.3.5a-Android-arm64.apk`). The
installer runs on a PC, on a WoW folder there: put the APK in your PC's WoW folder, next to
`Data` (the folder you copied `Data` to the phone from), and run the installer on it as on
Windows (`install.bat`, or `./install.sh` on a Mac or Linux PC).

The APK itself is not changed. The installer writes a patched copy beside it, named
`...-classless.apk`, signed with a key it makes once and keeps as
`client-patch/android-signing-key.pem`. Keep that file: later installs sign with it, so a
newer patched copy installs over the last one. It needs one more Python library for the
signing (`cryptography`), downloaded the way Pillow is; the first install onto a new build
of the APK works out its changes the way a new Switch build does (no extra file needed).

Then, on the phone:

1. **The first time only**, uninstall World of Warcraft. The `WoW335` folder with your game
   data stays. Android won't install an app over one signed with another key.
2. Install the `-classless.apk` (copy it to the phone and open it, or
   `adb install -r <file>`).
3. Copy the files the installer lists at the end from the PC's WoW folder into `WoW335`, at
   the same places: the two patch archives in `Data` (and `Data/<your locale>`) and the
   `Interface/AddOns/ClasslessWildcard` folder.
4. Delete `WoW335/Cache`, if there is one.

`--uninstall` removes the patched copy and the files from the PC's folder. On the phone,
uninstall the app, install the realm's own APK again, and delete those files from `WoW335`.

### Linux
### Any system, explicitly

```bash
python3 install.py "C:\Games\World of Warcraft"
```

Want to see exactly what would happen before committing to it?

```bash
python3 install.py --dry-run "C:\Games\World of Warcraft"
```

That writes nothing at all. It just prints the plan.

### What you should see

```
mod-classless-wildcard client installer
=======================================

World of Warcraft : C:\Games\World of Warcraft
Locales           : enUS
Class name        : Hero
Creation text     : yes
Armored outfit    : yes
Hero class icon   : yes
Patch Wow.exe     : yes
Addon             : yes

Install to this client? [Y/n] y

  ChrClasses.dbc   10 classes renamed to Hero
  ChrClasses.dbc   ranged slot restored on 4 relic classes (bows, guns and wands now show)
  CharBaseInfo.dbc all 10 races, one cosmetic class (shown as Hero)
  CharSections.dbc 2667 Death Knight skin, face and hair rows offered to every class
  CharSections.dbc 471 normal faces painted in the Death Knight tones (942 textures), 471 glowing faces borrow the drawn ones
  SkillRaceClassInfo.dbc  86 class skill lines opened to every class
  SkillLineAbility.dbc  3143 class spells now belong to every class (spellbook tabs for cross-class spells)
  TalentTab.dbc     30 talent trees opened to every class (the client accepts cross-class talents)
  Spell.dbc        class tool requirement cleared from 102 spells (totems, relics; reagents untouched)
  Spell.dbc        cost floor lowered on 273 spells (talent-reduced costs cast at the real price)
  Item.dbc         286 classless item(s) registered (so their icons draw before the server is asked)
  CharStartOutfit.dbc  armored Hero look on 18 races +Blood Elf
  -> Data/patch-Z.MPQ
  GlueStrings.lua  76 class strings rewritten
  CharacterCreate.lua  class selector hidden
  Hero class icon      emblem on the Hero cell, other class icons kept
  -> Data/enUS/patch-enUS-Z.MPQ  (DBCs here outrank the client's own locale patches)
  Wow.exe          patched 6 site(s) to accept custom interface files; Death Knight eye glow follows the face; spent runes come back on any power bar; Death Knight skins reachable from any face; the totem bar works without totems
  addon            16 files -> Interface/AddOns/ClasslessWildcard
  cache            cleared (the client rebuilds it on next login)

Done. Start the game and every class will read Hero.
```

Then just start the game.

---

## Update

Once you have these folders you never need a new download. When the realm
announces a client update, with WoW **closed**:

1. Run `update.bat` (Windows) or `./update.sh` (macOS / Linux) in `client-patch`.
   It fetches the latest `client-patch` and `client-addon` from GitHub and
   replaces the copies on your PC. About 30 MB.
2. Run `install.bat` or `./install.sh` as before.

`update.bat --check` only says whether there is anything new. The folder you
typed into `install.bat` is kept, so it does not ask again. `version.txt` beside
the scripts records which commit you are on.

If `update.bat` itself changed, the new copy is swapped in the next time you run
it; the script says so when that happens.

---

## Uninstall

```bash
python3 install.py --uninstall "C:\Games\World of Warcraft"
```

Windows users can run `install.bat --uninstall` instead.

This removes the patch archives, removes the addon, clears the cache, and restores
`Wow.exe` from its backup. Your client is back to stock.

On a Mac, `./install.sh --uninstall` also puts back the `World of Warcraft.app`
you had before, and for a Switch it puts back the `WoW.nro` you had before.

---

## Options

The full Hero client installs by default. These turn pieces off.

| Option                | Effect                                                                |
| --------------------- | --------------------------------------------------------------------- |
| `--dry-run`           | Print the plan and write nothing                                      |
| `--uninstall`         | Undo everything the installer did                                     |
| `--yes` / `-y`        | Skip the confirmation prompt                                          |
| `--name Champion`     | Call the class something other than `Hero`                            |
| `--no-creation-text`  | Skip the Hero text + armored outfit (and the `Wow.exe` patch they need) |
| `--no-hero-icon`      | Keep the stock class icon instead of the Hero emblem                  |
| `--no-forged`         | Leave out the Hero line's spells and the Hero spellbook tab           |
| `--no-elemental`      | Leave out the elemental variants' spell rows and icons                |
| `--no-exe`            | Install the text but not the `Wow.exe` patch (only for clients that already accept custom UI) |
| `--no-addon`          | Do not install the addon                                              |
| `--locale enUS`       | Patch one locale only, on a multi-language client                     |

The `Wow.exe` patch is the well-known "allow custom interface" patch (the same one the
Project Reforged patcher uses), confirmed working on a stock 3.3.5a build 12340 client.
One more byte lets the Death Knight faces keep their glowing eyes on every class, and two
small additions keep the Face arrow on real faces while the Skin Color arrow reaches the
Death Knight skins from any face without changing it. One small rewrite lets a Hero use the
shaman totem bar without carrying totems. The installer also paints every
normal face in the three Death Knight skin tones from your own client (about 30 seconds,
32 MB), so a normal face keeps its own eyes on a Death Knight skin.
It is backed up to `Wow.exe.classless-bak` and restored by `--uninstall`.

---

## Troubleshooting

**"Python 3 is required and was not found."**
Install Python and make sure you ticked *Add python.exe to PATH*. Restart the
command prompt afterwards.

**"That is not a World of Warcraft folder."**
Give it the folder that directly contains `Wow.exe` and `Data`, not a parent
folder and not the `Data` folder itself.

**"Your login interface files are corrupt" at the login screen.**
The `Wow.exe` patch did not take. Most often that is because
the game was open when you ran the installer, so the exe could not be written (the
output would have said *"close the game and re-run"*). Close World of Warcraft
completely and run the installer again. If it still happens after a clean patch,
your client is one the known patch does not fit. Reinstall with `--no-creation-text`;
the Hero name and single-class list work without it.

**Permission denied writing Wow.exe.**
Close the game. On Windows, run the command prompt as Administrator if your WoW
folder lives under `C:\Program Files`.

**Classes still show their old names**, or an item shows a question mark, or a
bow says "Out of range".
Delete the `Cache` folder in your WoW directory and start the game again -- see
[About that cache](#about-that-cache).
The installer does this for you, but a client left running can write it back.

**Class icons show as a green box.**
That means the Hero emblem was written in a texture format the client could not read.
Current versions match the client's own texture format, so update and re-run; if
it persists, reinstall with `--no-hero-icon` to keep the stock icon; everything else
is unaffected.

**Switch: "put the Wow.elf from the same build next to it".**
Copy the `Wow.elf` that came with your `WoW.nro` into `/switch/wow` beside it, and run
the installer again. A `Wow.elf` from another build does not work. Nothing was changed.

**Windows (built from source): "has no Wow64.map beside it".**
The client's build writes the `.map` next to the program in `bin/Win`. If you copied the
program somewhere else, copy its `.map` with it; if it is gone, build the client again.

**Mac, Switch, Android or Windows built from source: "moved code the Hero patch relies on".**
This build of the client cannot be patched until the installer is updated for it. Run
the updater later, or ask on the realm's Discord. Nothing was changed.

**Android: "App not installed" or "conflicts with an existing package".**
The phone still has the app signed with the realm's key. Uninstall World of Warcraft
first (your `WoW335` folder stays), then install the `-classless.apk`.

**Mac: macOS says the game "cannot be opened" after installing.**
The patch signs the app again, and macOS can ask you to allow it once more, as it
did the first time: open **System Settings > Privacy & Security** and click
**Open Anyway** next to World of Warcraft.

**Mac: "Permission denied" for `./install.sh`.**
Run `bash install.sh` instead, or `chmod +x install.sh` once.

**The creation screen still shows the old class descriptions.**
The `Wow.exe` patch that lets the client load the custom text did not take, usually
because the game was open during install (it locks `Wow.exe`). Close the game fully and
run the installer again, or check with `--dry-run` whether it reports the exe as patched.

---

## A note on what gets shipped

This folder contains no Blizzard data. The installer reads the DBC and interface
files out of **your own client**, edits them on your machine, and writes the result
into a new patch archive next to the originals. Your original files are never
modified. Patch archives sit on top of them, and deleting them reverts everything.

Besides the new patch archives (which sit on top of your originals) and the addon
folder, the one file the installer changes is `Wow.exe`. The creation-screen text
ships as a rewritten `GlueStrings.lua`, and the "allow custom interface" patch to
`Wow.exe` lets the client accept it (`--no-creation-text` skips both); the exe is backed up to `Wow.exe.classless-bak`
first and `--uninstall` restores it. The patch only ever writes when its exact byte
sites are found in your exe, so a client it does not fit is left untouched rather than
corrupted.

Server admins and anyone curious about how the patch is built: see
[`MAINTAINERS.md`](MAINTAINERS.md).
