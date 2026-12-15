# Sims 4 Save Backup

A tiny backup tool for The Sims 4 saves. One Python file, no installs, no dependencies.

Made it after losing a save to a corrupted mod. It copies your save folder into a
zip, and puts it back later if something goes wrong.

![screenshot placeholder]

## What it does

- **Back up** your saves (and optionally your mods) into `~/Sims4Backups` as dated zips
- **Name** a backup so you can tell them apart (`Before the wedding`, `Post-patch`)
- **Restore** any backup in two clicks. Before restoring, it takes a safety copy of
  what's currently there, so a restore is itself undoable
- **Delete** with multi-select, with an `Undo` in the footer until you close the app
- **Light and dark themes** that follow the seasonal-green palette of the game UI

Only backups you delete yourself are ever removed. The automatic cleanup
(`--keep`, default 20) only touches unnamed backups.

## Download

Grab the build for your system from [Releases](../../releases):

- **Windows:** `Sims4SaveBackup-windows.zip` -> unzip -> run `Sims4SaveBackup.exe`
- **macOS:** `Sims4SaveBackup-macos.zip` -> unzip -> drag to Applications

> The builds are **not signed**, so your OS will warn you the first time.
> - Windows: *More info* -> *Run anyway*
> - macOS: right-click the app -> *Open*, or run `xattr -dr com.apple.quarantine <app>`

Nothing is installed system-wide and no network access is used. The app reads your
save folder and writes zips next to your other backups.

## Run from source

Python 3.9+ with tkinter (bundled with the installers from python.org):

```bash
python sims4_backup.py                 # opens the app
python sims4_backup.py backup --name "Before the wedding" --include-mods
python sims4_backup.py list
python sims4_backup.py restore "Sims4Backups/Before the wedding__2026-01-01_12-00-00.zip"
python sims4_backup.py delete before-the    # part of a name; add --yes to skip the prompt
```

## Where your saves are

On Windows the game may live on another drive than your Documents folder. If the app
shows *no saves found*, check the path it names and use **Change** in the footer.

| | Saves | Your backups |
|---|---|---|
| Windows | `Documents\Electronic Arts\The Sims 4\saves` | `%USERPROFILE%\Sims4Backups` |
| macOS | `~/Documents/Electronic Arts/The Sims 4/saves` | `~/Sims4Backups` |

## Close the game first

Backing up while the game runs works, but can catch a save mid-write. Restoring is
only safe when The Sims 4 is closed, and the app refuses to restore otherwise.

## Settings

`%APPDATA%\Sims4Backup\config.json` on Windows,
`~/.sims4_backup_config.json` on macOS. Plain JSON, safe to hand-edit:

```json
{
  "theme": "dark",
  "backup_dir": "C:/Users/you/Sims4Backups",
  "tutorial_done": true
}
```

## Building it yourself

```bash
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name Sims4SaveBackup sims4_backup.py
```

The build must be made **on** each platform. Tagging a release (`git tag v1.0.0 && git push --tags`)
runs `.github/workflows/build.yml`, which builds both and attaches them to the release.

## Licence

MIT. Use it, change it, no warranty. Keep a copy of your saves somewhere else too.

## Disclaimer

No Generative AI or AI was used in this project. Human Powered all the way.
