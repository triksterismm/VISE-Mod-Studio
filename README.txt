VISE Mod Studio (v1.02)
========================

A lightweight, open-source desktop mod manager for VISE (works with
Larp More Better / LMB, VODKA, and other VISE-based runners).

Built as a single Python file using only the standard library (tkinter).

Features
--------
- Multi-Runner Support & Quick Switcher (LMB | VODKA): Supports both LMB
  (bin\plugins, bin\mods, bin\scripts) and VODKA (flat plugins, mods, scripts)
  layouts with one-click switching between saved folders.
- Mod Version Detection: Automatically displays mod versions when available
  (from vise-bundle.json, PE VS_VERSIONINFO headers, companion update files,
  .log startup lines, .luau headers, or .zip filenames), plus manual
  right-click "Set Version..." overrides.
- Smart Mod Installer (Install Mod...): Auto-sorts .zip, .asi, .dll, and .luau
  files, shows Old -> New update and duplicate warnings with one-click
  "Snapshot & Install", protects core VISE DLLs/plugins, and saves install
  manifests for clean cross-folder uninstalls.
- Misplaced- & Duplicate-File Detection: Highlights .asi, .dll, and .luau files
  placed in the wrong folder in red (one-click fix), and catches active
  duplicate mods (versioned names like Mod-1.3.0.asi vs Mod.asi, copy tags, or
  identical SHA-256 hashes) with one-click disabling of older copies.
- Backup Trash & Snapshots (Backups): Reversible uninstalls to .mod-trash\
  (preserving manifests), plus one-click "Mods + Configs" or "Full bin\"
  snapshots and rollback.
- Two-Way Migration (Migrate Mods...): Moves mods and user configs between
  VODKA and LMB with a Swap button, skipping conflicting vise-mnk.asi, core
  files, and newer destination files.
- Health Check, Keybinds & Export: Checks for common mod conflicts, missing core
  files, Kerosene auto hotkeys, and active duplicates; auto-discovers keybinding
  files; and exports your mod list (Export) as Markdown, plain text, or JSON.
- Keyboard Shortcuts: F5 refresh, Ctrl+F search, Delete uninstall selected,
  Enter open config.

Requirements
------------
- Windows 10/11
- Python 3.10+ (only if running from source; not needed for VISE-Mod-Studio-win64.zip)

Quick Start
-----------
1. Download "VISE-Mod-Studio-win64.zip" from the latest GitHub release and
   extract the folder anywhere you like.
2. Run "VISE Mod Studio.exe".
   (Or run from source: download "VISE-Mod-Studio-v1.0.2-source.zip" and
   double-click vise_mod_studio.pyw — requires Python 3.10+, stdlib only.)
3. Follow the First-Time Setup window to select your LMB or VODKA folder.

Note: Close the game before enabling, disabling, uninstalling, or restoring
mod files.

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
and .mod-versions.json inside your runner folder if you no longer need backups).

Code Signing Policy
-------------------
Free code signing provided by SignPath.io, certificate by SignPath Foundation.
Release binaries are intended to be built solely via GitHub Actions from
public repository source code (see .github\workflows\build.yml).

License
-------
MIT (see LICENSE)
