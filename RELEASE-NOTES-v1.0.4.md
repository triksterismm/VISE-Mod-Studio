# VISE Mod Studio v1.0.4

**Bug fixes**

- Drag & drop now installs only the files a mod needs. Licenses, readmes, changelogs, installer scripts, setups, and `source\` folders are skipped.
- Mods with a `bin\` folder install correctly from `bin\` instead of dumping everything into `plugins\`.
- Mods that can only be installed by their own setup program now show an "Installer Required" message instead of being copied incorrectly.
- Install / Cancel buttons stay visible on large mods.
- Your saved Mod Page link is no longer erased when you update or reinstall a mod.

**Improvements**

- The install dialog auto-fills Mod Name, Version, and Mod Page from the mod's README or manifest.
- New **Mod Page** column with small **Open Page ↗** / **Add URL…** buttons.
- Double-click a mod (or right-click → **Edit Mod Info…**) to edit its name, version, and page link in one dialog.
- Newest installed mods show at the top by default. Click **Installed** to flip the order.
- Sorting by **Mod File** uses the mod name, falling back to the file name.
- Columns auto-size to their content.
- Darker scrollbars.
- Only one copy of VISE Mod Studio can be open at a time.

**Install**

Download **`VISE-Mod-Studio-v1.0.4-win64.zip`**, extract the entire folder, and run **`VISE Mod Studio.exe`**. Keep the **`_internal`** folder next to `VISE Mod Studio.exe` (do not move the `.exe` out on its own).
