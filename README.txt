VISE Mod Studio (v1.0.5)
========================

A lightweight, open-source desktop mod manager for VISE (works with
Larp More Better / LMB, VODKA, and other VISE-based runners).

Features
--------
- Multi-Runner Support & Quick Switcher: Works with LMB, VODKA, and other
  VISE runners, and switches between two saved folders in one click. The
  header shows the runner and VISE versions.
- Start Launcher: Opens the launcher for the current runner, and won't start
  a second copy if it is already open.
- Mod Profiles: Save which mods are enabled as a named profile and switch
  setups in one click.
- Mod Name, Version & Page: Install fills in the mod name, version, and page
  when it can. The list can open a saved page, and Edit Mod Info changes
  those details later.
- Check Updates: Checks saved GitHub and GTAHub mod pages for newer releases.
  Mods with an update are marked Update in amber, and the update count stays
  at the bottom of the window.
- VISE Mod Studio Updates: On startup, the Windows app checks for a newer
  release. Yes downloads it, installs it, and reopens the app. config.json
  is kept.
- Install Mod & Drag and Drop: Drop .zip, .asi, .dll, .luau files, or mod
  folders onto the window to install them. Updates show an Old -> New diff,
  core files are protected, and read-me notes are skipped.
- Hide Core Mods & Installed Date: Hide Core Mods hides core VISE mods so
  they aren't uninstalled by accident. The list shows sortable installed dates.
- Game-Running Guard: Warns before changing mod files while the game is open.
- Misplaced & Duplicate Files: Flags files in the wrong folder and duplicate
  active mods, with a one-click fix.
- Backups & Snapshots: Uninstalls go to Backup Trash, and snapshots can be
  restored. Shows backup size and includes Empty Trash.
- Migrate Mods: Moves mods and user configs between VODKA and LMB.
- Health Check, Keybinds & Export: Checks for conflicts and missing core
  files, finds keybind files, and exports the mod list.
- Keyboard Shortcuts: F5 refresh, Ctrl+F search, Delete uninstall, Enter open
  config, and Esc close dialogs. Text fields support right-click cut, copy,
  and paste.

Requirements
------------
- Windows 10/11
- Python 3.10+ (only if running from source; not needed for VISE-Mod-Studio-v1.0.5-win64.zip)

Quick Start
-----------
1. Download "VISE-Mod-Studio-v1.0.5-win64.zip" from the latest GitHub release and
   extract the entire folder anywhere you like.
2. Run "VISE Mod Studio.exe". Keep the _internal folder next to the .exe.
   (Or run from source: download "VISE-Mod-Studio-v1.0.5-source.zip" and
   double-click vise_mod_studio.pyw — requires Python 3.10+, stdlib only.)
3. Follow the First-Time Setup window to select your LMB or VODKA folder.

Note: Close the game before enabling, disabling, uninstalling, or restoring
mod files. VISE Mod Studio warns you if it detects the game is still running.

Building a Standalone .exe (Optional)
-------------------------------------
To compile a standalone executable with PyInstaller (uses version_info.txt and
disables UPX to reduce antivirus false positives):

  pip install pyinstaller
  pyinstaller --noconfirm "VISE Mod Studio.spec"

Uninstalling
------------
VISE Mod Studio is fully portable and does not modify the Windows Registry or
install background services. To uninstall, delete the extracted VISE Mod Studio
folder (and optionally delete .mod-trash, .config-snapshots, .mod-manifests,
.mod-versions.json, and .mod-profiles.json inside your runner folder if you no
longer need backups or profiles).

Code Signing Policy
-------------------
Free code signing provided by SignPath.io, certificate by SignPath Foundation.
Release binaries are intended to be built solely via GitHub Actions from
public repository source code (see .github\workflows\build.yml).

License
-------
MIT (see LICENSE)
