# VISE Mod Studio

<p align="center">
  <img src="assets/VISE-Mod-Studio-Cover.png" alt="VISE Mod Studio Cover" width="100%" />
</p>

A lightweight, open-source desktop mod manager for **VISE** (works with **Larp More Better / LMB**, **VODKA**, and other VISE-based runners).

Built as a single Python file using only the standard library (`tkinter`).

## Features

- **Multi-Runner Support & Quick Switcher (`LMB` | `VODKA`)** — Supports both **LMB** (`bin\plugins`, `bin\mods`, `bin\scripts`) and **VODKA** (flat `plugins`, `mods`, `scripts`) layouts with one-click switching between saved folders.
- **Mod Version Detection** — Automatically displays mod versions when available (from `vise-bundle.json`, PE `VS_VERSIONINFO` headers, companion update files, `.log` startup lines, `.luau` headers, or `.zip` filenames), plus manual right-click **Set Version…** overrides.
- **Smart Mod Installer (`Install Mod…`)** — Auto-sorts `.zip`, `.asi`, `.dll`, and `.luau` files, shows **Old → New** update warnings with one-click **`Snapshot & Install`**, protects core VISE DLLs/plugins, and saves install manifests for clean cross-folder uninstalls.
- **Misplaced- & Duplicate-File Detection** — Highlights `.asi`, `.dll`, and `.luau` files placed in the wrong folder in red (one-click fix), and catches active duplicate mods (versioned names like `Mod-1.3.0.asi` vs `Mod.asi`, copy tags, or identical SHA-256 hashes) with one-click disabling of older copies.
- **Backup Trash & Snapshots (`Backups ▾`)** — Reversible uninstalls to `.mod-trash\` (preserving manifests), plus one-click **`Mods + Configs`** or **`Full bin\`** snapshots and rollback.
- **Two-Way Migration (`Migrate Mods…`)** — Moves mods and user configs between **VODKA** and **LMB** with a **`⇄ Swap`** button, skipping conflicting `vise-mnk.asi`, core files, and newer destination files.
- **Health Check, Keybinds & Export** — Checks for common mod conflicts, missing core files, and Kerosene `auto` hotkeys; auto-discovers keybinding files; and exports your mod list (`Export ▾`) as Markdown, plain text, or JSON.
- **Keyboard Shortcuts** — `F5` refresh, `Ctrl+F` search, `Delete` uninstall selected, `Enter` open config.

## Screenshots

| Main Window |
| :---: |
| <img width="1920" height="1008" alt="VMS-GUI" src="https://github.com/user-attachments/assets/7888f6ec-66cc-4463-abc9-d1e51873bc5c" /> |

| Migrate Mods |
| :---: |
| <img width="779" height="499" alt="VMS-MM" src="https://github.com/user-attachments/assets/642747e9-f89a-472a-8090-7c30c7b51daa" /> |

| Snapshots & Rollback |
| :---: |
| <img width="895" height="536" alt="VMS-SN+RB" src="https://github.com/user-attachments/assets/1358faa0-ec38-47c1-b5b4-6206ffbcb617" /> |

## Requirements

- Windows 10/11
- Python 3.10+ (only if running from source — not needed for `VISE-Mod-Studio-win64.zip`)

## Quick Start

1. Download **`VISE-Mod-Studio-win64.zip`** from the [latest release](https://github.com/triksterismm/VISE-Mod-Studio/releases/latest) and extract the folder anywhere you like.
2. Run **`VISE Mod Studio.exe`**.
   - *Or run from source:* download **`VISE-Mod-Studio-v1.0.2-source.zip`** and double-click **`vise_mod_studio.pyw`** (Python 3.10+, standard library only).
3. Follow the **First-Time Setup** window to select your LMB or VODKA folder.

> Close the game before enabling, disabling, uninstalling, or restoring mod files.

## Building a Standalone `.exe` (Optional)

To compile a standalone executable with PyInstaller (uses `version_info.txt` and disables UPX to reduce antivirus false positives):

```bash
pip install pyinstaller
pyinstaller --noconfirm "VISE Mod Studio.spec"
```

## Uninstalling

VISE Mod Studio is fully portable and does not modify the Windows Registry or install background services. To uninstall, simply delete the extracted **VISE Mod Studio** folder (and optionally delete `.mod-trash`, `.config-snapshots`, `.mod-manifests`, and `.mod-versions.json` inside your runner folder if you no longer need backups).

## Code Signing Policy

Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

- **Authors / Maintainers:** Repository maintainers who commit reviewed changes to `main`.
- **Reviewers:** All pull requests and changes from external contributors are reviewed by a repository maintainer before merging.
- **Build & Signing:** Release binaries are intended to be built solely via GitHub Actions from public repository source code (see `.github/workflows/build.yml`).
- **Privacy:** VISE Mod Studio runs offline locally on the user's machine and does not collect telemetry or transmit personal data. It only opens GitHub release URLs in the user's browser when explicitly clicked.

## License

[MIT](LICENSE)
