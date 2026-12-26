# VISE Mod Studio v1.0.5

**What's new**

- **Check Updates** looks up saved mod pages and marks mods that have a newer release. GitHub links work best. GTAHub Git pages are checked too.
- Mods with an update show **Update** in amber, with the installed and latest versions on the same row. The update count stays at the bottom of the window.
- The install dialog notes that GitHub links work best for update checks.
- Install skips read-me notes such as `READ ME FIRST.txt`, plus license folders, and still keeps a mod's own data files.
- If a site is limiting checks, mods already checked stay listed. Wait about an hour, then click **Check Updates** again.
- On startup, the Windows app checks for a newer VISE Mod Studio release. An orange **Update Available for VISE Mod Studio** button appears when one is found.
- Choosing Yes downloads the release, verifies the checksum, installs it, and reopens the app. `config.json` is kept.

**Layout**

- **Profiles** and **Backups** sit above **Health**, so the top bar stays clear.
- The update button stays centered when it fits, and moves to its own row when the window is narrower.
- Narrower windows keep the header, search, and bottom controls reachable.

**Install**

Download **`VISE-Mod-Studio-v1.0.5-win64.zip`**, extract the entire folder, and run **`VISE Mod Studio.exe`**. Keep the **`_internal`** folder next to `VISE Mod Studio.exe` (do not move the `.exe` out on its own).
