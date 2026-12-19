# VISE Mod Studio

A lightweight, open-source desktop mod manager for **VISE** (works with **Larp More Better / LMB**, **VODKA**, and other VISE-based runners).

Built as a single Python file using only the standard library (`tkinter`).

## Features

- **Multi-Runner Support** — Supports both **LMB** (`bin\plugins`, `bin\mods`, `bin\scripts`) and **VODKA** (flat `plugins`, `mods`, `scripts`) layouts.
- **Mod Installer (`Install Mod…`)** — Auto-sorts `.zip`, `.asi`, `.dll`, and `.luau` files with companion folders/configs, previews paths before extracting, and protects core VISE DLLs.
- **Misplaced-File Detection** — Highlights `.asi`, `.dll`, and `.luau` files placed in the wrong folder in red and offers a one-click fix.
- **Backup Trash & Snapshots (`Backups ▾`)** — Reversible uninstalls to `.mod-trash\`, plus one-click **`Mods + Configs`** or **`Full bin\`** snapshots and rollback.
- **Two-Way Migration (`Migrate Mods…`)** — Moves mods and user configs between **VODKA** and **LMB** with a **`⇄ Swap`** button, skipping conflicting `vise-mnk.asi`, core files, and newer destination files.
- **Health Check & Keybinds** — Checks for common mod conflicts, missing core files, Kerosene `auto` hotkeys, and auto-discovers keybinding files across installed mods.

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
- Python 3.10+ (standard library only)

## Quick Start

1. Download **`VISE-Mod-Studio-v1.0.0.zip`** and extract the folder anywhere you like.
2. Double-click **`vise_mod_studio.pyw`** (or run `pythonw vise_mod_studio.pyw`).
3. Follow the **First-Time Setup** window to select your LMB or VODKA folder.

> Close the game before enabling, disabling, uninstalling, or restoring mod files.

## Windows `.exe` Status

A standalone Windows executable is ready, and a false-positive review (common on unsigned PyInstaller builds) has been submitted to Microsoft Defender (**Submission ID:** `c03f605e-1647-424c-bd30-192b73641d3e`). It will be attached to the [v1.0.0 release](https://github.com/triksterismm/VISE-Mod-Studio/releases/tag/v1.0.0) once cleared.

## Building a Standalone `.exe` (Optional)

To compile a standalone executable with PyInstaller:

```bash
pip install pyinstaller
pyinstaller --onefile --noconsole --name "VISE Mod Studio" vise_mod_studio.pyw
```

## License

[MIT](LICENSE)
