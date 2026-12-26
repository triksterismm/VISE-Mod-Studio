VISE Mod Studio (v1.0.5)
========================

A lightweight, open-source desktop mod manager for VISE (works with
Larp More Better / LMB, VODKA, and other VISE-based runners).

Built as a single Python file using only the standard library (tkinter).

Features
--------
- Multi-Runner Support & Quick Switcher: Supports both LMB (bin\plugins,
  bin\mods, bin\scripts) and VODKA (flat plugins, mods, scripts) layouts, plus
  other VISE runners, with one-click switching between two saved folders.
  Switcher buttons are labeled automatically (LMB, VODKA, or the folder name),
  and the header shows a clear runner version badge (e.g. LMB v0.8.1,
  VODKA v0.9.0-rc.4) next to the VISE version.
- Start Launcher: Opens the right launcher for whichever runner you're on
  (larp-launcher.exe, vodka-launcher.exe, or another runner's launcher), and
  won't open a second copy if it's already running.
- Mod Profiles (Profiles): Save which mods are enabled as a named profile
  (e.g. Roleplay, Racing, Vanilla+) and switch setups in one click. The active
  profile is shown in the status bar; mods installed after a profile was saved
  are left untouched.
- Mod Name, Version & Page Detection: The install dialog auto-extracts a
  friendly mod name, version, and Mod Page / URL when available (from
  vise-bundle.json, PE VS_VERSIONINFO headers, companion update files, .log
  startup lines, .luau headers, .zip/folder filenames, manifest.json, or
  README/version.txt) and lets you add an optional Mod Page / URL. GitHub
  links work best for update checks. Right-click a mod, or double-click it,
  to edit its name, version, and page link.
- Mod Update Checks (Check Updates): Checks saved GitHub mod pages, and
  GTAHub Git pages, for a newer release. Mods with an update are marked
  Update in amber, and the update count appears at the bottom of the window.
  Mods are grouped by page so the same link is checked once.
- VISE Mod Studio Updates: On startup, the packaged app checks for a newer
  VISE Mod Studio release. If one is available, an orange Update Available
  for VISE Mod Studio button appears. Yes downloads the release, verifies
  it, installs it, and reopens the app. config.json is kept.
- Smart Mod Installer (Install Mod... or drag & drop): Drag .zip, .asi, .dll,
  .luau files, or unzipped mod folders onto the window (or use Install
  Mod...) to auto-sort them. Mixed bundles route .asi to plugins/, .dll to
  mods/, and .luau to scripts/ on both LMB and VODKA, with same-stem
  companions following their binary. Updating an installed mod shows an
  Old -> New diff with one-click "Snapshot & Install" / "Install Anyway",
  protect core VISE DLLs/plugins, skip loose README/LICENSE files and other
  read-me .txt notes, and save
  install manifests for clean cross-folder uninstalls.
- Hide Core & Installed Date: The Hide Core toggle hides core VISE plugins
  so they can't be uninstalled by accident, and the mod list shows sortable
  Installed dates (MM-DD-YYYY) instead of file size.
- Game-Running Guard: Shows a "Game running" indicator in the header and asks
  before installing, enabling/disabling, uninstalling, restoring, or migrating
  while the game is open.
- Misplaced- & Duplicate-File Detection: Highlights .asi, .dll, and .luau files
  placed in the wrong folder in red (one-click fix), and catches active
  duplicate mods (versioned names like Mod-1.3.0.asi vs Mod.asi, copy tags, or
  identical SHA-256 hashes) with one-click disabling of older copies.
- Backup Trash & Snapshots (Backups): Reversible uninstalls to .mod-trash\
  (preserving manifests), plus one-click "Mods + Configs" or "Full bin\"
  snapshots and rollback. Shows how much space backups use, with a one-click
  Empty Trash.
- Two-Way Migration (Migrate Mods...): Moves mods and user configs between
  VODKA and LMB with a Swap button, skipping conflicting vise-mnk.asi, core
  files, and newer destination files.
- Health Check, Keybinds & Export: Checks for common mod conflicts, missing core
  files, Kerosene auto hotkeys, and active duplicates; auto-discovers keybinding
  files; and exports your mod list (Export) as Markdown, plain text, or JSON.
- Keyboard Shortcuts: F5 refresh, Ctrl+F search, Delete uninstall selected,
  Enter open config, Esc close dialogs. Text fields everywhere support
  right-click Cut/Copy/Paste/Select All and Ctrl+A/C/V/X.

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
