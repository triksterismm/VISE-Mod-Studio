"""VISE Mod Studio — lightweight standalone GUI to install, enable, disable,
uninstall, restore, snapshot, migrate, inspect keybinds, and run health checks
for Larp More Better (LMB), VODKA, and other VISE-based runners.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"

CORE_PLUGINS = {"vise-luau.asi", "vise-textures.asi", "vise-vfs.asi"}
PROTECTED_ROOT_DLLS = {"xinput1_4.dll", "vise_core.dll", "vicehook.dll"}
KEROSENE_EXTRA_KEYS = [
    "clean_key",
    "ghost_key",
    "noclip_key",
    "first_person_key",
    "waypoint_key",
    "undo_teleport_key",
    "auto_drive_key",
    "vehicle_jump_key",
    "restore_character_key",
    "spooner_key",
]

# Palette matching TrueKeys / LMB dark theme
BG = "#12151c"
PANEL = "#1a1e28"
CARD = "#212633"
CAP = "#262c39"
EDGE = "#343c4d"
FG = "#e8ebf2"
MUTED = "#9aa2b4"
ACCENT = "#7d9cff"
GREEN = "#4cc287"
AMBER = "#f0a840"
RED = "#f06a62"
CYAN = "#3fc3d1"


def load_config() -> dict:
    if CONFIG_FILE.is_file():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_config(cfg: dict) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def path_size(p: Path) -> int:
    if not p.exists():
        return 0
    if p.is_file():
        try:
            return p.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def get_mod_root(base_dir: Path) -> Path:
    """Return the folder containing plugins/, mods/, scripts/ (supports LMB bin/ and flat VISE layouts)."""
    if (base_dir / "bin" / "plugins").is_dir() or (base_dir / "bin" / "vise_core.dll").is_file():
        return base_dir / "bin"
    return base_dir


def read_lmb_version(lmb_dir: Path) -> str:
    """Read installed LMB version from bin/version.json (fallback: lmb.toml)."""
    vjson = get_mod_root(lmb_dir) / "version.json"
    if vjson.is_file():
        try:
            data = json.loads(vjson.read_text(encoding="utf-8", errors="replace"))
            ver = str(data.get("version") or data.get("compat_version") or "").strip()
            if ver:
                return ver
        except Exception:
            pass
    toml_path = lmb_dir / "lmb.toml"
    if toml_path.is_file():
        try:
            txt = toml_path.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*last_version\s*=\s*['\"]([^'\"]+)['\"]", txt, re.MULTILINE)
            if m:
                return m.group(1).strip()
        except Exception:
            pass
    return ""


def read_vise_version(lmb_dir: Path) -> str:
    """Read installed VISE version from bin/vise-bundle.json."""
    vjson = get_mod_root(lmb_dir) / "vise-bundle.json"
    if vjson.is_file():
        try:
            data = json.loads(vjson.read_text(encoding="utf-8", errors="replace"))
            return str(data.get("version") or "").strip()
        except Exception:
            pass
    return ""


def read_game_dir_from_toml(lmb_dir: Path) -> Path | None:
    toml_path = lmb_dir / "lmb.toml"
    if toml_path.is_file():
        try:
            text = toml_path.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*game_dir\s*=\s*['\"]([^'\"]+)['\"]", text, re.MULTILINE)
            if m:
                p = Path(m.group(1))
                if p.is_dir():
                    return p
        except OSError:
            pass
    # Fallback to user-selected game_dir stored in config.json (for VODKA / non-LMB setups)
    saved = load_config().get("game_dir")
    if saved:
        p = Path(saved)
        if p.is_dir():
            return p
    return None


def find_companions(main_file: Path, base_dir: Path) -> list[Path]:
    """Find companion folders/files sharing the same stem (case-insensitive)."""
    companions: list[Path] = []
    stem = main_file.stem.lower()
    stems = {stem, stem.replace("_", "-"), stem.replace("-", "_")}

    try:
        entries = list(base_dir.iterdir())
    except OSError:
        return companions

    for entry in entries:
        if entry == main_file or entry.name.startswith("."):
            continue
        lname = entry.name.lower()
        estem = entry.stem.lower()
        if entry.is_dir():
            if lname in stems:
                companions.append(entry)
        else:
            if entry.suffix.lower() in {".asi", ".dll", ".luau"}:
                continue
            matched = (
                estem in stems
                or any(lname.startswith(s + ".") for s in stems)
                or any(lname.startswith(s + "_") for s in stems)
                or any(lname.startswith(s + "-") for s in stems)
            )
            if matched:
                companions.append(entry)
    return sorted(companions, key=lambda p: p.name.lower())


def find_configs_for_mod(mod: dict) -> list[Path]:
    """Locate .ini / .toml / .json config files belonging to a mod."""
    exts = {".ini", ".toml"}
    configs: list[Path] = []
    for c in mod.get("companions", []):
        if c.is_file() and c.suffix.lower() in exts:
            configs.append(c)
        elif c.is_dir():
            for child in sorted(c.iterdir(), key=lambda x: x.name.lower()):
                if child.is_file() and child.suffix.lower() in exts:
                    configs.append(child)
    # Sort preferred config names first
    pref = {"settings.ini": 0, "native-bindings.ini": 1, "native-input.ini": 2, "bindings.ini": 3}
    configs.sort(key=lambda p: (pref.get(p.name.lower(), 10), p.name.lower()))
    return configs


def scan_mods(lmb_dir: Path) -> list[dict]:
    bin_dir = get_mod_root(lmb_dir)
    mods: list[dict] = []

    def add_group(folder: Path, ext: str, kind: str, disabled_folder: Path, skip_core: set[str] | None = None):
        if folder.is_dir():
            for f in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
                if f.is_file() and f.suffix.lower() == ext:
                    comps = find_companions(f, folder)
                    total = path_size(f) + sum(path_size(c) for c in comps)
                    mods.append({
                        "name": f.name,
                        "stem": f.stem,
                        "kind": kind,
                        "status": "Enabled",
                        "core": bool(skip_core and f.name.lower() in skip_core),
                        "main": f,
                        "companions": comps,
                        "base_dir": folder,
                        "disabled_dir": disabled_folder,
                        "size": total,
                    })
        if disabled_folder.is_dir():
            for f in sorted(disabled_folder.iterdir(), key=lambda x: x.name.lower()):
                if f.is_file() and f.suffix.lower() == ext:
                    comps = find_companions(f, disabled_folder) + find_companions(f, folder)
                    total = path_size(f) + sum(path_size(c) for c in comps)
                    mods.append({
                        "name": f.name,
                        "stem": f.stem,
                        "kind": kind,
                        "status": "Disabled",
                        "core": bool(skip_core and f.name.lower() in skip_core),
                        "main": f,
                        "companions": comps,
                        "base_dir": folder,
                        "disabled_dir": disabled_folder,
                        "size": total,
                    })

    add_group(bin_dir / "plugins", ".asi", "Plugin (.asi)", bin_dir / "plugins" / ".disabled", CORE_PLUGINS)
    add_group(bin_dir / "mods", ".dll", "Native (.dll)", bin_dir / "mods" / ".disabled")
    add_group(bin_dir / "scripts", ".luau", "Script (.luau)", bin_dir / "scripts" / ".disabled")
    return mods


def scan_misplaced_files(lmb_dir: Path) -> list[tuple[Path, Path]]:
    """Find .asi / .dll / .luau files placed in the wrong LMB mod folder."""
    bin_dir = get_mod_root(lmb_dir)
    expected_map = {
        ".asi": bin_dir / "plugins",
        ".dll": bin_dir / "mods",
        ".luau": bin_dir / "scripts",
    }
    folders = [bin_dir / "plugins", bin_dir / "mods", bin_dir / "scripts"]
    misplaced: list[tuple[Path, Path]] = []

    for folder in folders:
        if not folder.is_dir():
            continue
        for f in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
            if not f.is_file():
                continue
            target = expected_map.get(f.suffix.lower())
            if target and target != folder:
                misplaced.append((f, target))
        disabled = folder / ".disabled"
        if disabled.is_dir():
            for f in sorted(disabled.iterdir(), key=lambda x: x.name.lower()):
                if not f.is_file():
                    continue
                target = expected_map.get(f.suffix.lower())
                if target and target != folder:
                    misplaced.append((f, target / ".disabled"))

    return misplaced


def run_health_checks(lmb_dir: Path) -> list[dict]:
    """Run conflict & health checks modeled after vise-manage doctor."""
    bin_dir = get_mod_root(lmb_dir)
    results: list[dict] = []

    # 1. Core VISE files
    for fname in ("xinput1_4.dll", "vise_core.dll", "ViceHook.dll"):
        p = bin_dir / fname
        if p.is_file():
            results.append({"level": "OK", "msg": f"Core VISE file present: bin\\{fname}"})
        else:
            results.append({"level": "ERR", "msg": f"Missing core VISE file: bin\\{fname}"})

    # 2. Core VISE plugins
    for cname in sorted(CORE_PLUGINS):
        if (bin_dir / "plugins" / cname).is_file():
            results.append({"level": "OK", "msg": f"Core plugin active: {cname}"})
        else:
            results.append({"level": "WARN", "msg": f"Core plugin not active in bin\\plugins\\: {cname}"})

    # 3. native_input.dll vs vise-mnk.asi conflict
    native_input_on = (bin_dir / "mods" / "native_input.dll").is_file()
    vise_mnk_on = (bin_dir / "plugins" / "vise-mnk.asi").is_file()
    phone_only = False
    ni_ini = bin_dir / "mods" / "native-input" / "native-input.ini"
    if ni_ini.is_file():
        txt = ni_ini.read_text(encoding="utf-8", errors="replace")
        phone_only = bool(re.search(r"^\s*PhoneOnly\s*=\s*1\b", txt, re.MULTILINE | re.IGNORECASE))

    if native_input_on and vise_mnk_on:
        results.append({
            "level": "ERR",
            "msg": "Conflict: vise-mnk.asi is enabled alongside native_input.dll — move vise-mnk.asi to .disabled\\",
        })
    elif native_input_on:
        mode = "PhoneOnly = 1" if phone_only else "Full mode (PhoneOnly = 0)"
        results.append({"level": "OK", "msg": f"native_input.dll active ({mode}); vise-mnk.asi is disabled"})

    # 4. native_input.dll (full mode) vs truekeys.ini
    game_dir = read_game_dir_from_toml(lmb_dir)
    if game_dir:
        tk_active = (game_dir / "truekeys.ini").is_file()
        if tk_active and native_input_on and not phone_only:
            results.append({
                "level": "ERR",
                "msg": f"Conflict: truekeys.ini is active in {game_dir} while native_input.dll is in full mode (PhoneOnly = 0)",
            })
        elif tk_active:
            results.append({"level": "OK", "msg": f"truekeys.ini active in {game_dir}"})
        else:
            results.append({"level": "OK", "msg": "truekeys.ini is disabled (no conflict)"})

    # 5. Kerosene extra hotkeys
    k_ini = bin_dir / "plugins" / "Kerosene" / "settings.ini"
    if (bin_dir / "plugins" / "Kerosene.asi").is_file() and k_ini.is_file():
        ktxt = k_ini.read_text(encoding="utf-8", errors="replace")
        auto_keys = []
        for k in KEROSENE_EXTRA_KEYS:
            if re.search(rf"^\s*{k}\s*=\s*auto\s*$", ktxt, re.MULTILINE | re.IGNORECASE):
                auto_keys.append(k)
        if auto_keys:
            results.append({
                "level": "WARN",
                "msg": f"Kerosene extra hotkeys on 'auto' (may conflict with F9/F10/F2): {', '.join(auto_keys)}",
            })
        else:
            results.append({"level": "OK", "msg": "Kerosene extra hotkeys are set to safe values (none)"})

    # 6. Misplaced files
    misplaced = scan_misplaced_files(lmb_dir)
    if misplaced:
        for src, dst_dir in misplaced:
            results.append({
                "level": "WARN",
                "msg": f"Misplaced: {src.relative_to(lmb_dir)} -> should be in {dst_dir.relative_to(lmb_dir)}\\",
            })
    else:
        results.append({"level": "OK", "msg": "No misplaced .asi / .dll / .luau files found"})

    return results


def plan_zip_install(zip_path: Path, lmb_dir: Path) -> list[tuple[str, Path]]:
    """Compute (archive_member_name, destination_path) pairs for installing a mod zip."""
    bin_dir = get_mod_root(lmb_dir)
    plan: list[tuple[str, Path]] = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [zi for zi in zf.infolist() if not zi.is_dir()]
        if not infos:
            return plan

        # Split paths safely
        entries = []
        for zi in infos:
            norm = zi.filename.replace("\\", "/").lstrip("/")
            parts = [p for p in norm.split("/") if p and p != "."]
            if not parts or any(p == ".." for p in parts):
                continue
            entries.append((zi.filename, parts))

        if not entries:
            return plan

        # Strip single top-level wrapper folder unless it IS plugins/mods/scripts
        first_dirs = {parts[0].lower() for _, parts in entries if len(parts) > 1}
        all_under_one = len(first_dirs) == 1 and all(len(parts) > 1 for _, parts in entries)
        if all_under_one and next(iter(first_dirs)) not in {"plugins", "mods", "scripts", "bin"}:
            entries = [(raw, parts[1:]) for raw, parts in entries]

        # If archive starts with bin/
        if all(parts[0].lower() == "bin" and len(parts) > 1 for _, parts in entries):
            entries = [(raw, parts[1:]) for raw, parts in entries]

        # Detect dominant single binary type for loose companion files
        top_exts = {Path(parts[-1]).suffix.lower() for _, parts in entries if len(parts) == 1}
        default_dir = bin_dir / "plugins"
        if ".dll" in top_exts and ".asi" not in top_exts:
            default_dir = bin_dir / "mods"
        elif ".luau" in top_exts and ".asi" not in top_exts and ".dll" not in top_exts:
            default_dir = bin_dir / "scripts"

        for raw, parts in entries:
            p0 = parts[0].lower()
            fname = parts[-1]
            ext = Path(fname).suffix.lower()

            if p0 in {"plugins", "mods", "scripts"} and len(parts) >= 2:
                dst = bin_dir.joinpath(*parts)
            elif len(parts) == 1 and ext == ".asi":
                dst = bin_dir / "plugins" / fname
            elif len(parts) == 1 and ext == ".dll":
                dst = bin_dir / "mods" / fname
            elif len(parts) == 1 and ext == ".luau":
                dst = bin_dir / "scripts" / fname
            else:
                dst = default_dir.joinpath(*parts)

            plan.append((raw, dst))

    return plan


def auto_detect_runner_dir() -> Path:
    """Best-effort auto-detection of an LMB or VISE runner folder without hard-coded user paths."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        APP_DIR,
        APP_DIR.parent,
        Path(local_app) / "AmericasLauncher" / "sources" / "vodka" / "target" / "release" if local_app else None,
    ]
    for c in candidates:
        if c and c.is_dir():
            if (c / "larp-launcher.exe").is_file() or (c / "bin" / "vise_core.dll").is_file() or (c / "vise_core.dll").is_file():
                return c
    return Path.home()


def open_in_editor(path: Path) -> None:
    try:
        subprocess.Popen(["notepad.exe", str(path)])
    except Exception:
        os.startfile(str(path))  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# 3-layer binding file discovery + unified parser registry
# ---------------------------------------------------------------------------

BINDING_KEYWORDS = ("bind", "key", "control", "input", "hotkey", "settings")
BINDING_SKIP_DIRS = {".disabled", "locales", "pricedown", "xmas", "themes", "examples", "lib", "media", "stream"}
BINDING_CONTENT_RE = re.compile(
    r"(?:INPUT_[A-Z0-9_]+|Mouse[1-5]|WheelUp|WheelDown|menu_key\s*=|reload_key\s*=|MoveUp\s*=|keybind\.)",
    re.IGNORECASE,
)


def _sniff_has_bindings(path: Path) -> bool:
    try:
        if path.stat().st_size > 512_000:
            return False
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(BINDING_CONTENT_RE.search(text))


def discover_binding_files(lmb_dir: Path) -> list[dict]:
    """Discover binding/hotkey files using:
    1) Known standard locations (runner + game folder)
    2) Shallow keyword + content-sniff fallback scan
    """
    mod_root = get_mod_root(lmb_dir)
    game_dir = read_game_dir_from_toml(lmb_dir)

    known: list[tuple[str, str, Path]] = [
        ("jf-pc-native-controls", "native_input", mod_root / "mods" / "native-input" / "native-bindings.ini"),
        ("native-input settings", "generic_ini", mod_root / "mods" / "native-input" / "native-input.ini"),
        ("Built-in K&M (runner)", "bindings_ini", lmb_dir / "bindings.ini"),
        ("VISE M&K plugin", "generic_ini", mod_root / "plugins" / "vise-mnk.ini"),
        ("Kerosene hotkeys", "kerosene", mod_root / "plugins" / "Kerosene" / "settings.ini"),
        ("ViceHook reload key", "vicehook", mod_root / "ViceHook.ini"),
        ("LMB launcher config", "lmb_toml", lmb_dir / "lmb.toml"),
    ]
    if game_dir:
        known.insert(1, ("truekeys", "truekeys", game_dir / "truekeys.ini"))
        known.insert(2, ("Built-in K&M (game)", "bindings_ini", game_dir / "bindings.ini"))

    seen: set[Path] = set()
    found: list[dict] = []

    # Layer 1: Known paths
    for label, kind, path in known:
        if path.is_file():
            rp = path.resolve()
            if rp not in seen:
                seen.add(rp)
                found.append({"label": label, "kind": kind, "path": path, "layer": "known"})

    # Layer 2: Shallow keyword + content-sniff fallback scan
    scan_roots = [mod_root / "plugins", mod_root / "mods", mod_root / "scripts"]
    if game_dir:
        scan_roots.append(game_dir)

    for sroot in scan_roots:
        if not sroot.is_dir():
            continue
        for root_str, dirs, files in os.walk(sroot):
            depth = len(Path(root_str).relative_to(sroot).parts)
            dirs[:] = [d for d in dirs if d.lower() not in BINDING_SKIP_DIRS]
            if depth >= 2:
                dirs[:] = []
            for fname in sorted(files, key=str.lower):
                fpath = Path(root_str) / fname
                if fpath.suffix.lower() not in {".ini", ".toml", ".json"}:
                    continue
                if not any(kw in fname.lower() for kw in BINDING_KEYWORDS):
                    continue
                rp = fpath.resolve()
                if rp in seen:
                    continue
                if _sniff_has_bindings(fpath):
                    seen.add(rp)
                    found.append({
                        "label": f"Discovered: {fname}",
                        "kind": "generic_ini",
                        "path": fpath,
                        "layer": "scan",
                    })

    return found


def parse_binding_file(path: Path, kind: str) -> list[dict]:
    """Parse any supported binding file into unified {source, state, key, action} rows."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    rows: list[dict] = []
    section = "general"

    if kind == "lmb_toml":
        in_bindings = False
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_bindings = line.lower() == "[controls.bindings]"
                continue
            if in_bindings and "=" in line:
                k, v = line.split("=", 1)
                val = v.strip().strip('"').strip("'")
                if val:
                    rows.append({"source": "lmb.toml", "state": "controls.bindings", "key": val, "action": k.strip()})
        return rows

    if kind == "kerosene":
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].split(";", 1)[0].strip()
            if not line or "=" not in line:
                continue
            k, v = line.split("=", 1)
            kl = k.strip().lower()
            val = v.strip()
            if (kl.endswith("_key") or kl.startswith("keybind.")) and val:
                rows.append({"source": "Kerosene", "state": "hotkeys", "key": val, "action": k.strip()})
        return rows

    # INI-style parsers: native_input, truekeys, bindings_ini, vicehook, generic_ini
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        # Strip inline comments
        for cmark in (" #", " ;"):
            if cmark in line:
                line = line.split(cmark, 1)[0].strip()
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        left, right = left.strip(), right.strip()
        if not right:
            continue

        if kind == "truekeys":
            rows.append({"source": "truekeys", "state": section, "key": left, "action": right})
        elif kind == "native_input":
            if left.lower().startswith("mousepointing"):
                continue
            # Clean leading "none, " for readability
            cleaned = re.sub(r"^none\s*,\s*", "", right, flags=re.IGNORECASE).strip() or "(unbound)"
            rows.append({"source": "native-input", "state": section, "key": cleaned, "action": left})
        elif kind == "bindings_ini":
            if left.lower() in {"enabled", "sensitivity", "aimsensitivity", "inverty", "nativeaim", "menumouse", "prompts", "keyboarddriving", "vehicleautocenter", "nativeactions", "wheelweaponswitch", "sprintmode"}:
                continue
            rows.append({"source": "bindings.ini", "state": section, "key": right, "action": left})
        elif kind == "vicehook":
            if "key" in left.lower():
                rows.append({"source": "ViceHook", "state": section, "key": right, "action": left})
        else:
            if any(tok in (left + " " + right).lower() for tok in ("key", "mouse", "space", "shift", "ctrl", "alt", "input_", "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12")):
                rows.append({"source": path.name, "state": section, "key": right, "action": left})

    return rows


class ControlsMapDialog(tk.Toplevel):
    def __init__(self, parent: "ModManagerApp"):
        super().__init__(parent)
        self.parent = parent
        self.title("Keybinds")
        self.geometry("880x560")
        self.configure(bg=BG)
        self.transient(parent)

        self.sources: list[dict] = discover_binding_files(parent.lmb_dir)
        self.all_rows: list[dict] = []
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.apply_filter())

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=16, pady=(12, 8))

        tk.Label(top, text="Source:", bg=BG, fg=MUTED, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self.source_var = tk.StringVar()
        self.source_combo = ttk.Combobox(top, textvariable=self.source_var, state="readonly", width=40)
        self.source_combo.pack(side="left", padx=(0, 8))
        self.source_combo.bind("<<ComboboxSelected>>", lambda *_: self.load_selected())

        tk.Button(
            top, text="Pick File…", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=4, cursor="hand2", command=self.pick_file
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            top, text="Edit File", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=4, cursor="hand2", command=self.edit_selected
        ).pack(side="left")

        search_wrap = tk.Frame(top, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        search_wrap.pack(side="right")
        tk.Label(search_wrap, text="Filter:", bg=PANEL, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(8, 4))
        tk.Entry(
            search_wrap, textvariable=self.search_var, width=18,
            bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Segoe UI", 9)
        ).pack(side="left", padx=(0, 8), ipady=3)

        self.info_label = tk.Label(self, text="", bg=BG, fg=MUTED, font=("Consolas", 8), anchor="w")
        self.info_label.pack(fill="x", padx=16, pady=(0, 6))

        frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        frame.pack(fill="both", expand=True, padx=16, pady=4)

        self.tree = ttk.Treeview(frame, columns=("key", "action", "state", "source"), show="headings", selectmode="browse")
        self.tree.heading("key", text="Key / Input")
        self.tree.heading("action", text="Action")
        self.tree.heading("state", text="Section / State")
        self.tree.heading("source", text="Source")
        self.tree.column("key", width=180, anchor="w")
        self.tree.column("action", width=330, anchor="w")
        self.tree.column("state", width=170, anchor="w")
        self.tree.column("source", width=140, anchor="w")

        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=16, pady=(8, 12))

        self.count_lbl = tk.Label(btns, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.count_lbl.pack(side="left")

        tk.Button(
            btns, text="Close", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=12, pady=6, cursor="hand2", command=self.destroy
        ).pack(side="right")

        self._refresh_combo()
        if self.sources:
            self.source_combo.current(0)
            self.load_selected()

    def _refresh_combo(self):
        vals = [f"{s['label']}  [{s['layer']}]" for s in self.sources]
        self.source_combo.configure(values=vals)

    def _current_source(self) -> dict | None:
        idx = self.source_combo.current()
        if 0 <= idx < len(self.sources):
            return self.sources[idx]
        return None

    def load_selected(self):
        src = self._current_source()
        if not src:
            self.all_rows = []
            self.info_label.configure(text="No binding files found. Use 'Pick File…' to choose one manually.")
            self.apply_filter()
            return
        self.info_label.configure(text=str(src["path"]))
        self.all_rows = parse_binding_file(src["path"], src["kind"])
        self.apply_filter()

    def apply_filter(self):
        q = self.search_var.get().strip().lower()
        self.tree.delete(*self.tree.get_children())
        shown = 0
        for r in self.all_rows:
            if q and q not in r["key"].lower() and q not in r["action"].lower() and q not in r["state"].lower():
                continue
            self.tree.insert("", "end", values=(r["key"], r["action"], r["state"], r["source"]))
            shown += 1
        self.count_lbl.configure(text=f"{shown} binding(s) shown  •  {len(self.sources)} file(s) discovered")

    def pick_file(self):
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Select a bindings file",
            filetypes=[("Config files", "*.ini *.toml *.json"), ("All files", "*.*")],
        )
        if not chosen:
            return
        p = Path(chosen)
        name_l = p.name.lower()
        if name_l == "truekeys.ini":
            kind = "truekeys"
        elif "native-bindings" in name_l:
            kind = "native_input"
        elif name_l == "bindings.ini":
            kind = "bindings_ini"
        elif name_l == "settings.ini":
            kind = "kerosene"
        elif name_l == "lmb.toml":
            kind = "lmb_toml"
        else:
            kind = "generic_ini"
        self.sources.insert(0, {"label": f"Manual: {p.name}", "kind": kind, "path": p, "layer": "manual"})
        self._refresh_combo()
        self.source_combo.current(0)
        self.load_selected()

    def edit_selected(self):
        src = self._current_source()
        if src and src["path"].is_file():
            open_in_editor(src["path"])


class HealthDialog(tk.Toplevel):
    def __init__(self, parent: "ModManagerApp"):
        super().__init__(parent)
        self.parent = parent
        self.title("VISE Health Check")
        self.geometry("860x520")
        self.minsize(720, 420)
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()

        tk.Label(
            self, text="Health & Conflict Check", bg=BG, fg=FG,
            font=("Segoe UI", 12, "bold"), anchor="w"
        ).pack(fill="x", padx=16, pady=(12, 6))

        frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        frame.pack(fill="both", expand=True, padx=16, pady=6)

        self.tree = ttk.Treeview(frame, columns=("level", "msg"), show="headings", selectmode="browse")
        self.tree.heading("level", text="Status")
        self.tree.heading("msg", text="Details")
        self.tree.column("level", width=85, anchor="center")
        self.tree.column("msg", width=720, anchor="w")
        self.tree.tag_configure("OK", foreground=GREEN)
        self.tree.tag_configure("WARN", foreground=AMBER)
        self.tree.tag_configure("ERR", foreground=RED)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=16, pady=(6, 12))

        tk.Button(
            btns, text="Re-check", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", font=("Segoe UI", 9, "bold"), padx=16, pady=8, cursor="hand2",
            command=self.populate
        ).pack(side="left")

        tk.Button(
            btns, text="Close", bg=ACCENT, fg="#0b1020", activebackground=ACCENT,
            relief="flat", font=("Segoe UI", 9, "bold"), padx=18, pady=8, cursor="hand2",
            command=self.destroy
        ).pack(side="right")

        self.populate()

    def populate(self):
        self.tree.delete(*self.tree.get_children())
        for item in run_health_checks(self.parent.lmb_dir):
            self.tree.insert("", "end", tags=(item["level"],), values=(item["level"], item["msg"]))


class TrashDialog(tk.Toplevel):
    def __init__(self, parent: "ModManagerApp"):
        super().__init__(parent)
        self.parent = parent
        self.title("Removed Mods (Backup Trash)")
        self.geometry("620x360")
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()

        tk.Label(
            self, text="Backup Trash — restore removed mods or empty permanently",
            bg=BG, fg=FG, font=("Segoe UI", 10, "bold"), anchor="w"
        ).pack(fill="x", padx=14, pady=(12, 6))

        frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        frame.pack(fill="both", expand=True, padx=14, pady=6)

        self.tree = ttk.Treeview(frame, columns=("date", "name", "items"), show="headings", selectmode="browse")
        self.tree.heading("date", text="Removed At")
        self.tree.heading("name", text="Mod")
        self.tree.heading("items", text="Files")
        self.tree.column("date", width=155, anchor="w")
        self.tree.column("name", width=260, anchor="w")
        self.tree.column("items", width=140, anchor="center")
        self.tree.pack(fill="both", expand=True)

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=14, pady=(6, 12))

        tk.Button(
            btns, text="Restore Selected", bg=GREEN, fg="#0b1410",
            activebackground="#5ed49a", font=("Segoe UI", 9, "bold"),
            relief="flat", padx=12, pady=6, cursor="hand2", command=self.restore_selected
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btns, text="Delete Permanently", bg=RED, fg="#ffffff",
            activebackground="#ff7d75", font=("Segoe UI", 9, "bold"),
            relief="flat", padx=12, pady=6, cursor="hand2", command=self.delete_selected
        ).pack(side="left")

        tk.Button(
            btns, text="Close", bg=CAP, fg=FG,
            activebackground=EDGE, font=("Segoe UI", 9),
            relief="flat", padx=12, pady=6, cursor="hand2", command=self.destroy
        ).pack(side="right")

        self.load_trash()

    def load_trash(self):
        self.tree.delete(*self.tree.get_children())
        self.entries = []
        trash_dir = self.parent.lmb_dir / ".mod-trash"
        if not trash_dir.is_dir():
            return
        for entry in sorted(trash_dir.iterdir(), key=lambda x: x.name, reverse=True):
            meta_file = entry / "_meta.json"
            if not entry.is_dir() or not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            self.entries.append((entry, meta))
            self.tree.insert("", "end", iid=str(len(self.entries) - 1), values=(
                meta.get("removed_at", ""),
                meta.get("name", entry.name),
                f"{len(meta.get('items', []))} item(s)"
            ))

    def _selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("No selection", "Pick a removed mod first.", parent=self)
            return None
        return self.entries[int(sel[0])]

    def restore_selected(self):
        picked = self._selected()
        if not picked:
            return
        entry, meta = picked
        restored = 0
        for rec in meta.get("items", []):
            src = entry / rec["stored"]
            dst = Path(rec["original"])
            if not src.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                if not messagebox.askyesno("Overwrite?", f"{dst} already exists.\nOverwrite it?", parent=self):
                    continue
                if dst.is_dir():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()
            shutil.move(str(src), str(dst))
            restored += 1
        shutil.rmtree(entry, ignore_errors=True)
        messagebox.showinfo("Restored", f"Restored {restored} item(s) for {meta.get('name', 'mod')}.", parent=self)
        self.load_trash()
        self.parent.refresh(check_misplaced=False)

    def delete_selected(self):
        picked = self._selected()
        if not picked:
            return
        entry, meta = picked
        if not messagebox.askyesno(
            "Delete permanently?",
            f"Permanently delete backup for '{meta.get('name', entry.name)}'?\nThis cannot be undone.",
            parent=self,
        ):
            return
        shutil.rmtree(entry, ignore_errors=True)
        self.load_trash()


class SnapshotsDialog(tk.Toplevel):
    def __init__(self, parent: "ModManagerApp"):
        super().__init__(parent)
        self.parent = parent
        self.title("Snapshots & Rollback")
        self.geometry("900x540")
        self.minsize(760, 440)
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()
        self.full_bin_var = tk.BooleanVar(value=False)

        tk.Label(
            self, text="Save & restore your mods + configs before testing changes",
            bg=BG, fg=FG, font=("Segoe UI", 10, "bold"), anchor="w"
        ).pack(fill="x", padx=14, pady=(12, 4))

        tk.Checkbutton(
            self,
            text="Full bin\\ backup (exact copy including larp.exe / DLSS / FSR — larger & slower; off = Mods + Configs only)",
            variable=self.full_bin_var, bg=BG, fg=MUTED, selectcolor=PANEL,
            activebackground=BG, activeforeground=FG, font=("Segoe UI", 9),
        ).pack(anchor="w", padx=14, pady=(0, 6))

        frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        frame.pack(fill="both", expand=True, padx=14, pady=4)

        self.tree = ttk.Treeview(frame, columns=("date", "label", "mode", "size"), show="headings", selectmode="browse")
        self.tree.heading("date", text="Saved At")
        self.tree.heading("label", text="Label")
        self.tree.heading("mode", text="Type")
        self.tree.heading("size", text="Size")
        self.tree.column("date", width=165, anchor="w")
        self.tree.column("label", width=440, anchor="w")
        self.tree.column("mode", width=140, anchor="center")
        self.tree.column("size", width=105, anchor="e")
        self.tree.pack(fill="both", expand=True)

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=14, pady=(8, 12))

        tk.Button(
            btns, text="Save Snapshot…", bg=ACCENT, fg="#0b1020",
            activebackground=ACCENT, relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 9, "bold"), padx=16, pady=8, cursor="hand2",
            command=self.save_snapshot
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btns, text="Restore Selected", bg=GREEN, fg="#0b1410",
            activebackground="#5ed49a", relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 9, "bold"), padx=16, pady=8, cursor="hand2",
            command=self.restore_selected
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btns, text="Delete Snapshot", bg=RED, fg="#ffffff",
            activebackground="#ff7d75", relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 9, "bold"), padx=16, pady=8, cursor="hand2",
            command=self.delete_selected
        ).pack(side="left")

        tk.Button(
            btns, text="Close", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=16, pady=8, cursor="hand2", command=self.destroy
        ).pack(side="right")

        self.load_snapshots()

    def _snap_root(self) -> Path:
        return self.parent.lmb_dir / ".config-snapshots"

    def load_snapshots(self):
        self.tree.delete(*self.tree.get_children())
        self.entries = []
        sroot = self._snap_root()
        if not sroot.is_dir():
            return
        for entry in sorted(sroot.iterdir(), key=lambda x: x.name, reverse=True):
            meta_file = entry / "_meta.json"
            if not entry.is_dir() or not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            self.entries.append((entry, meta))
            mode = meta.get("mode", "Configs")
            size_txt = format_size(meta.get("size_bytes", path_size(entry)))
            self.tree.insert("", "end", iid=str(len(self.entries) - 1), values=(
                meta.get("saved_at", ""),
                meta.get("label", entry.name),
                mode,
                size_txt,
            ))

    def save_snapshot(self):
        label = simpledialog.askstring("Snapshot Label", "Name this snapshot (e.g. 'Before testing mod'):", parent=self)
        if not label or not label.strip():
            return
        label = label.strip()
        full_bin = self.full_bin_var.get()
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", label)[:40] or "snapshot"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        bucket = self._snap_root() / f"{stamp}_{safe}"
        bucket.mkdir(parents=True, exist_ok=True)

        lmb = self.parent.lmb_dir
        bin_dir = get_mod_root(lmb)
        items = []

        def copy_item(src: Path, stored: str):
            if not src.exists():
                return
            dst = bucket / stored
            if src.is_dir():
                shutil.copytree(str(src), str(dst), dirs_exist_ok=True)
                items.append({"stored": stored, "original": str(src), "is_dir": True})
            else:
                shutil.copy2(str(src), str(dst))
                items.append({"stored": stored, "original": str(src), "is_dir": False})

        try:
            if full_bin:
                copy_item(bin_dir, "bin")
                copy_item(lmb / "lmb.toml", "lmb.toml")
                mode = "Full bin\\"
            else:
                copy_item(bin_dir / "plugins", "plugins")
                copy_item(bin_dir / "mods", "mods")
                copy_item(bin_dir / "scripts", "scripts")
                copy_item(bin_dir / "vise.ini", "vise.ini")
                copy_item(bin_dir / "ViceHook.ini", "ViceHook.ini")
                copy_item(lmb / "lmb.toml", "lmb.toml")
                mode = "Mods + Configs"
        except Exception as exc:
            shutil.rmtree(bucket, ignore_errors=True)
            messagebox.showerror("Snapshot Failed", f"Could not create snapshot:\n{exc}", parent=self)
            return

        total_bytes = path_size(bucket)
        (bucket / "_meta.json").write_text(json.dumps({
            "label": label,
            "mode": mode,
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "size_bytes": total_bytes,
            "items": items,
        }, indent=2), encoding="utf-8")
        messagebox.showinfo(
            "Snapshot Saved",
            f"Saved '{label}' ({mode}, {format_size(total_bytes)}).",
            parent=self,
        )
        self.load_snapshots()

    def _selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("No selection", "Select a snapshot first.", parent=self)
            return None
        return self.entries[int(sel[0])]

    def restore_selected(self):
        picked = self._selected()
        if not picked:
            return
        entry, meta = picked
        mode = meta.get("mode", "Configs")
        extra_warn = "\n\nWARNING: Full bin\\ restore overwrites larp.exe / DLSS / FSR / Streamline!" if "Full" in mode else ""
        if not messagebox.askyesno(
            "Restore Snapshot?",
            f"Restore '{meta.get('label', entry.name)}' ({mode})?\n"
            f"Current files in those folders will be replaced.{extra_warn}\n\n"
            "Make sure the game is closed.",
            parent=self,
        ):
            return
        restored = 0
        try:
            for rec in meta.get("items", []):
                src = entry / rec["stored"]
                dst = Path(rec["original"])
                if not src.exists():
                    continue
                if rec.get("is_dir") or src.is_dir():
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(str(src), str(dst))
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(src), str(dst))
                restored += 1
        except Exception as exc:
            messagebox.showerror("Restore Failed", f"Could not restore snapshot:\n{exc}\n\nMake sure the game is closed.", parent=self)
            return
        messagebox.showinfo("Restored", f"Restored {restored} item(s) from '{meta.get('label', entry.name)}'.", parent=self)
        self.parent.refresh(check_misplaced=False)

    def delete_selected(self):
        picked = self._selected()
        if not picked:
            return
        entry, meta = picked
        if not messagebox.askyesno("Delete Snapshot?", f"Delete '{meta.get('label', entry.name)}'?", parent=self):
            return
        shutil.rmtree(entry, ignore_errors=True)
        self.load_snapshots()


def plan_migration(
    src_folder: Path,
    dst_folder: Path,
    skip_conflicting: bool = True,
    skip_newer: bool = True,
) -> list[tuple[Path, Path, str]]:
    """Plan safe file copies between VODKA and LMB runner folders.
    Returns list of (src_path, dst_path, category).
    """
    src_root = get_mod_root(src_folder)
    dst_root = get_mod_root(dst_folder)
    plan: list[tuple[Path, Path, str]] = []
    skip_asset_dirs = {"locales", "pricedown", "themes", "xmas", ".disabled", "examples", "lib", "media", "stream"}
    user_data_exts = {".ini", ".toml"}
    user_data_names = {"loadouts.txt", "vehicles_saved.ini", "outfits.ini", "bodyshape.ini", "wear_look.ini", "restore_point.ini", "state.ini", "training.ini"}

    def maybe_add(s: Path, d: Path, cat: str):
        if skip_conflicting and s.name.lower() == "vise-mnk.asi":
            return
        if s.name.lower() in PROTECTED_ROOT_DLLS or s.name.lower() in CORE_PLUGINS:
            return
        if skip_newer and d.is_file():
            try:
                if d.stat().st_mtime >= s.stat().st_mtime:
                    return
            except OSError:
                pass
        plan.append((s, d, cat))

    # Plugins (.asi) + mod user configs inside plugins/<Mod>/
    sp = src_root / "plugins"
    if sp.is_dir():
        for item in sorted(sp.iterdir(), key=lambda x: x.name.lower()):
            if item.is_file() and item.suffix.lower() in {".asi", ".toml", ".ini"}:
                maybe_add(item, dst_root / "plugins" / item.name, "Plugin")
            elif item.is_dir() and item.name.lower() not in skip_asset_dirs:
                for child in sorted(item.iterdir(), key=lambda x: x.name.lower()):
                    if child.is_file() and (
                        child.suffix.lower() in user_data_exts or child.name.lower() in user_data_names
                    ):
                        maybe_add(child, dst_root / "plugins" / item.name / child.name, f"{item.name} data")

    # Native mods (.dll) + user configs
    sm = src_root / "mods"
    if sm.is_dir():
        for item in sorted(sm.iterdir(), key=lambda x: x.name.lower()):
            if item.is_file() and item.suffix.lower() in {".dll", ".ini", ".toml"}:
                maybe_add(item, dst_root / "mods" / item.name, "Native mod")
            elif item.is_dir() and item.name.lower() not in skip_asset_dirs:
                for child in sorted(item.iterdir(), key=lambda x: x.name.lower()):
                    if child.is_file() and child.suffix.lower() in user_data_exts:
                        maybe_add(child, dst_root / "mods" / item.name / child.name, f"{item.name} cfg")

    # User Luau scripts (.luau)
    ss = src_root / "scripts"
    if ss.is_dir():
        for item in sorted(ss.iterdir(), key=lambda x: x.name.lower()):
            if item.is_file() and item.suffix.lower() == ".luau":
                maybe_add(item, dst_root / "scripts" / item.name, "Script")

    return plan


class MigrateDialog(tk.Toplevel):
    def __init__(self, parent: "ModManagerApp"):
        super().__init__(parent)
        self.parent = parent
        self.title("Migrate Mods (VODKA ↔ LMB)")
        self.geometry("780x500")
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()

        local_app = os.environ.get("LOCALAPPDATA", "")
        vodka_guess = Path(local_app) / "AmericasLauncher" / "sources" / "vodka" / "target" / "release"
        saved_vodka = parent.cfg.get("vodka_dir", "")
        initial_src = saved_vodka if saved_vodka and Path(saved_vodka).is_dir() else (str(vodka_guess) if vodka_guess.is_dir() else "")
        self.src_var = tk.StringVar(value=initial_src)
        self.dst_var = tk.StringVar(value=str(parent.lmb_dir))
        self.skip_conflict_var = tk.BooleanVar(value=True)
        self.skip_newer_var = tk.BooleanVar(value=True)
        self.safe_kerosene_var = tk.BooleanVar(value=True)
        self.plan: list[tuple[Path, Path, str]] = []

        form = tk.Frame(self, bg=BG)
        form.pack(fill="x", padx=16, pady=(12, 8))

        for row_i, (lbl, var, cb) in enumerate((
            ("Source:", self.src_var, self._pick_src),
            ("Destination:", self.dst_var, self._pick_dst),
        )):
            tk.Label(form, text=lbl, bg=BG, fg=MUTED, font=("Segoe UI", 9, "bold"), width=11, anchor="w").grid(row=row_i, column=0, pady=3)
            tk.Entry(form, textvariable=var, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Consolas", 9)).grid(row=row_i, column=1, sticky="ew", padx=6, ipady=4)
            tk.Button(form, text="Browse…", bg=CAP, fg=FG, activebackground=EDGE, relief="flat", bd=0, highlightthickness=0, padx=10, pady=4, cursor="hand2", command=cb).grid(row=row_i, column=2)
        tk.Button(
            form, text="⇄ Swap", bg=CARD, fg=ACCENT, activebackground=CAP,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=10, pady=4, cursor="hand2", command=self._swap_dirs
        ).grid(row=0, column=3, rowspan=2, padx=(8, 0), sticky="ns")
        form.columnconfigure(1, weight=1)

        opts = tk.Frame(self, bg=BG)
        opts.pack(fill="x", padx=16, pady=(0, 8))
        for txt, v in (
            ("Skip conflicting vise-mnk.asi", self.skip_conflict_var),
            ("Skip files newer at destination", self.skip_newer_var),
            ("Set Kerosene extra hotkeys to 'none'", self.safe_kerosene_var),
        ):
            tk.Checkbutton(
                opts, text=txt, variable=v, bg=BG, fg=MUTED, selectcolor=PANEL,
                activebackground=BG, activeforeground=FG, font=("Segoe UI", 9),
                command=self.refresh_plan
            ).pack(side="left", padx=(0, 12))

        frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        frame.pack(fill="both", expand=True, padx=16, pady=4)

        self.tree = ttk.Treeview(frame, columns=("cat", "file", "dest"), show="headings", selectmode="browse")
        self.tree.heading("cat", text="Category")
        self.tree.heading("file", text="File")
        self.tree.heading("dest", text="Destination")
        self.tree.column("cat", width=130, anchor="w")
        self.tree.column("file", width=200, anchor="w")
        self.tree.column("dest", width=400, anchor="w")
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=16, pady=(8, 12))

        tk.Button(
            btns, text="Preview / Refresh", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=12, pady=6, cursor="hand2", command=self.refresh_plan
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btns, text="Migrate Files", bg=GREEN, fg="#0b1410", activebackground="#5ed49a",
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=14, pady=6, cursor="hand2", command=self.run_migration
        ).pack(side="left")

        self.status_lbl = tk.Label(btns, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.status_lbl.pack(side="left", padx=(12, 0))

        tk.Button(
            btns, text="Close", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=12, pady=6, cursor="hand2", command=self.destroy
        ).pack(side="right")

        self.refresh_plan()

    def _swap_dirs(self):
        s, d = self.src_var.get(), self.dst_var.get()
        self.src_var.set(d)
        self.dst_var.set(s)
        self.refresh_plan()

    def _pick_src(self):
        p = filedialog.askdirectory(initialdir=self.src_var.get() or str(self.parent.lmb_dir), title="Select source runner folder")
        if p:
            self.src_var.set(p)
            self.refresh_plan()

    def _pick_dst(self):
        p = filedialog.askdirectory(initialdir=self.dst_var.get() or str(self.parent.lmb_dir), title="Select destination runner folder")
        if p:
            self.dst_var.set(p)
            self.refresh_plan()

    def refresh_plan(self):
        self.tree.delete(*self.tree.get_children())
        src = Path(self.src_var.get().strip())
        dst = Path(self.dst_var.get().strip())
        if not src.is_dir() or not dst.is_dir():
            self.plan = []
            self.status_lbl.configure(text="Pick valid source and destination folders.")
            return
        self.plan = plan_migration(src, dst, self.skip_conflict_var.get(), self.skip_newer_var.get())
        for s, d, cat in self.plan:
            try:
                rel_d = str(d.relative_to(dst))
            except ValueError:
                rel_d = str(d)
            self.tree.insert("", "end", values=(cat, s.name, rel_d))
        self.status_lbl.configure(text=f"{len(self.plan)} file(s) ready to copy")

    def run_migration(self):
        if not self.plan:
            messagebox.showinfo("Nothing to migrate", "No eligible files to copy with current options.", parent=self)
            return
        if not messagebox.askyesno(
            "Confirm Migration",
            f"Copy {len(self.plan)} file(s) into:\n{self.dst_var.get()}\n\nContinue?",
            parent=self,
        ):
            return
        copied, errors = 0, []
        for s, d, _ in self.plan:
            try:
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(s), str(d))
                copied += 1
            except Exception as exc:
                errors.append(f"{s.name}: {exc}")

        if self.safe_kerosene_var.get():
            k_ini = get_mod_root(Path(self.dst_var.get())) / "plugins" / "Kerosene" / "settings.ini"
            if k_ini.is_file():
                try:
                    ktxt = k_ini.read_text(encoding="utf-8", errors="replace")
                    for k in KEROSENE_EXTRA_KEYS:
                        ktxt = re.sub(rf"(?im)^(\s*{k}\s*=\s*)auto\s*$", r"\1none", ktxt)
                    k_ini.write_text(ktxt, encoding="utf-8")
                except Exception as exc:
                    errors.append(f"Kerosene hotkey sanitize: {exc}")

        msg = f"Copied {copied} file(s)."
        if errors:
            msg += "\n\nErrors:\n" + "\n".join(f"  • {e}" for e in errors)
        messagebox.showinfo("Migration Complete", msg, parent=self)
        self.parent.refresh()
        self.refresh_plan()


class SetupDialog(tk.Toplevel):
    """First-launch folder setup wizard for new users."""

    def __init__(self, parent: "ModManagerApp"):
        super().__init__(parent)
        self.parent = parent
        self.title("Welcome to VISE Mod Studio — First-Time Setup")
        self.geometry("680x310")
        self.minsize(600, 290)
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()

        local_app = os.environ.get("LOCALAPPDATA", "")
        vodka_guess = Path(local_app) / "AmericasLauncher" / "sources" / "vodka" / "target" / "release"
        detected_runner = auto_detect_runner_dir()
        runner_default = str(parent.lmb_dir) if (parent.lmb_dir != Path.home()) else (
            str(detected_runner) if detected_runner != Path.home() else ""
        )
        vodka_default = parent.cfg.get("vodka_dir") or (str(vodka_guess) if vodka_guess.is_dir() else "")
        game_default = parent.cfg.get("game_dir") or ""

        self.runner_var = tk.StringVar(value=runner_default)
        self.vodka_var = tk.StringVar(value=vodka_default)
        self.game_var = tk.StringVar(value=game_default)

        tk.Label(
            self, text="Set up your folders", bg=BG, fg=FG,
            font=("Segoe UI Semibold", 13), anchor="w"
        ).pack(fill="x", padx=18, pady=(14, 2))

        tk.Label(
            self,
            text="Pick your active runner folder (LMB, VODKA, or another VISE runner). "
                 "The other two are optional — you can change them anytime.",
            bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", wraplength=640, justify="left"
        ).pack(fill="x", padx=18, pady=(0, 12))

        form = tk.Frame(self, bg=BG)
        form.pack(fill="x", padx=18)

        rows = [
            ("Runner Folder *", self.runner_var, "Select active LMB / VODKA / VISE folder"),
            ("VODKA Folder", self.vodka_var, "Select VODKA folder (optional, for migration)"),
            ("Game Folder", self.game_var, "Select game folder (optional; auto-read from lmb.toml)"),
        ]
        for i, (lbl, var, title) in enumerate(rows):
            tk.Label(form, text=lbl, bg=BG, fg=FG if i == 0 else MUTED, font=("Segoe UI", 9, "bold"), width=15, anchor="w").grid(row=i, column=0, pady=6)
            tk.Entry(form, textvariable=var, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Consolas", 9)).grid(row=i, column=1, sticky="ew", padx=8, ipady=5)
            tk.Button(
                form, text="Browse…", bg=CAP, fg=FG, activebackground=EDGE,
                relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
                padx=12, pady=5, cursor="hand2",
                command=lambda v=var, t=title: self._browse(v, t)
            ).grid(row=i, column=2)
        form.columnconfigure(1, weight=1)

        tk.Label(
            self, text="Tip: LMB already stores your game folder in lmb.toml, so Game Folder is only needed for non-LMB setups.",
            bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w"
        ).pack(fill="x", padx=18, pady=(8, 12))

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=18, pady=(0, 14))

        tk.Button(
            btns, text="Skip for now", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=14, pady=7, cursor="hand2", command=self._skip
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btns, text="Auto-Detect", bg=CAP, fg=ACCENT, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=14, pady=7, cursor="hand2", command=self._auto_detect
        ).pack(side="left")

        tk.Button(
            btns, text="Save & Continue", bg=GREEN, fg="#0b1410", activebackground="#5ed49a",
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=16, pady=7, cursor="hand2", command=self._save
        ).pack(side="right")

    def _auto_detect(self):
        found_any = []
        runner = auto_detect_runner_dir()
        if runner != Path.home():
            self.runner_var.set(str(runner))
            found_any.append("Runner")
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            vg = Path(local_app) / "AmericasLauncher" / "sources" / "vodka" / "target" / "release"
            if vg.is_dir():
                self.vodka_var.set(str(vg))
                found_any.append("VODKA")
        cur_runner = self.runner_var.get().strip()
        if cur_runner and Path(cur_runner).is_dir():
            gd = read_game_dir_from_toml(Path(cur_runner))
            if gd:
                self.game_var.set(str(gd))
                found_any.append("Game")
        if found_any:
            messagebox.showinfo("Auto-Detect", f"Detected: {', '.join(found_any)} folder(s).", parent=self)
        else:
            messagebox.showinfo("Auto-Detect", "Could not auto-detect folders. Please use Browse… to select them.", parent=self)

    def _browse(self, var: tk.StringVar, title: str):
        p = filedialog.askdirectory(initialdir=var.get() or str(Path.home()), title=title, parent=self)
        if p:
            var.set(p)

    def _skip(self):
        self.parent.cfg["setup_done"] = True
        save_config(self.parent.cfg)
        self.destroy()

    def _save(self):
        runner = self.runner_var.get().strip()
        if not runner or not Path(runner).is_dir():
            messagebox.showwarning("Runner Folder Required", "Please pick a valid LMB, VODKA, or VISE runner folder.", parent=self)
            return
        self.parent.lmb_dir = Path(runner)
        self.parent.cfg["lmb_dir"] = runner
        self.parent.cfg["vodka_dir"] = self.vodka_var.get().strip()
        self.parent.cfg["game_dir"] = self.game_var.get().strip()
        self.parent.cfg["setup_done"] = True
        save_config(self.parent.cfg)
        self.parent.path_label.configure(text=runner)
        self.parent.refresh()
        self.destroy()


class ModManagerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        saved_dir = self.cfg.get("lmb_dir")
        self.lmb_dir = Path(saved_dir) if saved_dir and Path(saved_dir).is_dir() else auto_detect_runner_dir()
        self.title("VISE Mod Studio")
        self.geometry(self.cfg.get("geometry", "980x620"))
        self.minsize(820, 500)
        self.configure(bg=BG)
        ico_base = Path(getattr(sys, "_MEIPASS", APP_DIR))
        ico_path = ico_base / "vise_mod_studio.ico"
        if ico_path.is_file():
            try:
                self.iconbitmap(default=str(ico_path))
            except Exception:
                pass

        self.all_mods: list[dict] = []
        self.visible_mods: list[dict] = []
        self.misplaced: list[tuple[Path, Path]] = []
        self.filter_var = tk.StringVar(value="All")
        self.search_var = tk.StringVar()
        self.use_trash_var = tk.BooleanVar(value=bool(self.cfg.get("use_trash", True)))
        self.sort_col: str | None = None
        self.sort_asc: bool = True
        self.search_var.trace_add("write", lambda *_: self.apply_filter())

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._style_ttk()
        self._build_ui()
        self.refresh()
        self.state("zoomed")
        if not self.cfg.get("setup_done"):
            self.after(200, lambda: SetupDialog(self))

    def _on_close(self):
        self.cfg["lmb_dir"] = str(self.lmb_dir)
        self.cfg["geometry"] = self.geometry()
        self.cfg["use_trash"] = bool(self.use_trash_var.get())
        save_config(self.cfg)
        self.destroy()

    def _style_ttk(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "Treeview",
            background=PANEL,
            foreground=FG,
            fieldbackground=PANEL,
            borderwidth=0,
            rowheight=28,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Treeview.Heading",
            background=CARD,
            foreground=MUTED,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padding=(8, 6),
        )
        style.map(
            "Treeview",
            background=[("selected", "#2d3a58")],
            foreground=[("selected", "#ffffff")],
        )
        style.map("Treeview.Heading", background=[("active", CAP)])

    def _build_ui(self):
        # Header
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=18, pady=(14, 8))

        title_col = tk.Frame(top, bg=BG)
        title_col.pack(side="left", fill="x", expand=True)

        title_row = tk.Frame(title_col, bg=BG)
        title_row.pack(anchor="w")

        tk.Label(
            title_row, text="VISE Mod Studio", bg=BG, fg=FG,
            font=("Segoe UI Semibold", 17), anchor="w"
        ).pack(side="left")

        self.version_label = tk.Button(
            title_row, text="", bg=CARD, fg=CYAN, activebackground=CAP, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            font=("Consolas", 9, "bold"), padx=7, pady=2,
            command=lambda: webbrowser.open("https://github.com/larp-more-better/larp-more-better/releases")
        )
        self.version_label.pack(side="left", padx=(10, 0), pady=(3, 0))

        self.vise_version_btn = tk.Button(
            title_row, text="", bg=CARD, fg="#a585f5", activebackground=CAP, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            font=("Consolas", 9, "bold"), padx=7, pady=2,
            command=lambda: webbrowser.open("https://github.com/letilav0/VISE/releases")
        )
        self.vise_version_btn.pack(side="left", padx=(6, 0), pady=(3, 0))

        path_row = tk.Frame(title_col, bg=BG)
        path_row.pack(anchor="w")

        self.path_label = tk.Label(
            path_row, text=str(self.lmb_dir), bg=BG, fg=MUTED,
            font=("Consolas", 9), anchor="w"
        )
        self.path_label.pack(side="left")

        tk.Button(
            path_row, text="Setup / Folders…", bg=CARD, fg=ACCENT, activebackground=CAP,
            activeforeground=FG, relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 8, "bold"), padx=7, pady=2, cursor="hand2",
            command=lambda: SetupDialog(self)
        ).pack(side="left", padx=(8, 0))

        btn_row = tk.Frame(top, bg=BG)
        btn_row.pack(side="right", anchor="center")

        tk.Button(
            btn_row, text="Install Mod…", bg=ACCENT, fg="#0b1020", activebackground=ACCENT,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=12, pady=6, cursor="hand2", command=self.install_mod
        ).pack(side="right", fill="y", padx=(8, 0))

        launch_btn = tk.Menubutton(
            btn_row, text="Launch ▾", bg=GREEN, fg="#0b1410", activebackground="#5ed49a", activeforeground="#0b1410",
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=12, pady=6, cursor="hand2"
        )
        launch_menu = tk.Menu(launch_btn, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020")
        launch_menu.add_command(label="Launch Game (--play)", command=lambda: self.launch_lmb(play=True))
        launch_menu.add_command(label="Open Launcher", command=lambda: self.launch_lmb(play=False))
        launch_btn.configure(menu=launch_menu)
        launch_btn.pack(side="right", fill="y", padx=(8, 0))

        tk.Button(
            btn_row, text="Keybinds", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=6, cursor="hand2", command=lambda: ControlsMapDialog(self)
        ).pack(side="right", fill="y", padx=(8, 0))

        backups_btn = tk.Menubutton(
            btn_row, text="Backups ▾", bg=CAP, fg=FG, activebackground=EDGE, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=6, cursor="hand2"
        )
        backups_menu = tk.Menu(backups_btn, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020")
        backups_menu.add_command(label="Snapshots & Rollback", command=lambda: SnapshotsDialog(self))
        backups_menu.add_command(label="Backup Trash (Restore Removed)", command=lambda: TrashDialog(self))
        backups_btn.configure(menu=backups_menu)
        backups_btn.pack(side="right", fill="y", padx=(8, 0))

        tk.Button(
            btn_row, text="Migrate Mods…", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=6, cursor="hand2", command=lambda: MigrateDialog(self)
        ).pack(side="right", fill="y")

        # Filter + Search bar
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=18, pady=(2, 10))

        self.filter_btns: dict[str, tk.Button] = {}
        for label in ("All", "Plugins (.asi)", "Native (.dll)", "Scripts (.luau)", "Misplaced", "Disabled"):
            btn = tk.Button(
                bar, text=label, relief="flat", font=("Segoe UI", 9, "bold"),
                padx=10, pady=4, cursor="hand2",
                command=lambda v=label: self.set_filter(v)
            )
            btn.pack(side="left", padx=(0, 6))
            self.filter_btns[label] = btn

        tk.Button(
            bar, text="Refresh", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=4, cursor="hand2", command=self.refresh
        ).pack(side="right", padx=(8, 0))

        search_wrap = tk.Frame(bar, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        search_wrap.pack(side="right")
        tk.Label(search_wrap, text="Search:", bg=PANEL, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(8, 4))
        tk.Entry(
            search_wrap, textvariable=self.search_var, width=20,
            bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Segoe UI", 9)
        ).pack(side="left", padx=(0, 8), ipady=4)

        # Mod list (extended multi-select)
        list_frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        list_frame.pack(fill="both", expand=True, padx=18, pady=(0, 10))

        cols = ("status", "name", "kind", "size", "extras")
        self.tree = ttk.Treeview(list_frame, columns=cols, show="headings", selectmode="extended")
        self.tree.heading("status", text="Status", command=lambda: self.toggle_sort("status"))
        self.tree.heading("name", text="Mod File", command=lambda: self.toggle_sort("name"))
        self.tree.heading("kind", text="Type", command=lambda: self.toggle_sort("kind"))
        self.tree.heading("size", text="Size")
        self.tree.heading("extras", text="Companion Files / Hint")
        self.tree.column("status", width=96, anchor="center")
        self.tree.column("name", width=250, anchor="w")
        self.tree.column("kind", width=120, anchor="center")
        self.tree.column("size", width=92, anchor="e")
        self.tree.column("extras", width=340, anchor="w")

        self.tree.tag_configure("enabled", foreground=FG)
        self.tree.tag_configure("disabled", foreground=AMBER)
        self.tree.tag_configure("core", foreground=CYAN)
        self.tree.tag_configure("misplaced", foreground=RED, background="#2c1a1d")

        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.tree.bind("<<TreeviewSelect>>", lambda *_: self.update_detail())
        self.tree.bind("<Double-1>", lambda *_: self.open_config())
        self.tree.bind("<Button-3>", self._show_context_menu)

        # Detail line
        self.detail_label = tk.Label(
            self, text="Select one or more mods (Ctrl/Shift). Double-click a mod to open its config.",
            bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", justify="left"
        )
        self.detail_label.pack(fill="x", padx=18, pady=(0, 8))

        # Action bar
        actions = tk.Frame(self, bg=BG)
        actions.pack(fill="x", padx=18, pady=(0, 14))

        self.toggle_btn = tk.Button(
            actions, text="Disable Selected", bg=AMBER, fg="#1a1200",
            activebackground="#ffbc59", relief="flat", font=("Segoe UI", 9, "bold"),
            padx=14, pady=7, cursor="hand2", command=self.toggle_selected
        )
        self.toggle_btn.pack(side="left", padx=(0, 8))

        tk.Button(
            actions, text="Uninstall / Remove", bg=RED, fg="#ffffff",
            activebackground="#ff7d75", relief="flat", font=("Segoe UI", 9, "bold"),
            padx=14, pady=7, cursor="hand2", command=self.uninstall_selected
        ).pack(side="left", padx=(0, 8))

        self.config_btn = tk.Button(
            actions, text="Open Config", bg=CAP, fg=FG,
            activebackground=EDGE, relief="flat", font=("Segoe UI", 9),
            padx=12, pady=7, cursor="hand2", command=self.open_config
        )
        self.config_btn.pack(side="left", padx=(0, 8))

        tk.Button(
            actions, text="Open Folder", bg=CAP, fg=FG,
            activebackground=EDGE, relief="flat", font=("Segoe UI", 9),
            padx=12, pady=7, cursor="hand2", command=self.open_folder
        ).pack(side="left", padx=(0, 12))

        tk.Checkbutton(
            actions, text="Backup Trash (reversible)",
            variable=self.use_trash_var, bg=BG, fg=MUTED, selectcolor=PANEL,
            activebackground=BG, activeforeground=FG, font=("Segoe UI", 9)
        ).pack(side="left")

        status_col = tk.Frame(actions, bg=BG)
        status_col.pack(side="right")

        self.health_btn = tk.Button(
            status_col, text="Health Check", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 8, "bold"),
            padx=9, pady=2, cursor="hand2", command=lambda: HealthDialog(self)
        )
        self.health_btn.pack(anchor="e", pady=(0, 3))

        self.count_label = tk.Label(status_col, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.count_label.pack(anchor="e")

        self._refresh_version_badge()
        self._refresh_filter_styles()

    def _refresh_version_badge(self):
        ver = read_lmb_version(self.lmb_dir)
        if ver:
            self.version_label.configure(text=ver)
            self.version_label.pack(side="left", padx=(10, 0), pady=(3, 0))
        else:
            self.version_label.pack_forget()
        vver = read_vise_version(self.lmb_dir)
        if vver:
            self.vise_version_btn.configure(text=f"VISE {vver}")
            self.vise_version_btn.pack(side="left", padx=(6, 0), pady=(3, 0))
        else:
            self.vise_version_btn.pack_forget()

    def _refresh_health_badge(self):
        checks = run_health_checks(self.lmb_dir)
        errs = sum(1 for c in checks if c["level"] == "ERR")
        warns = sum(1 for c in checks if c["level"] == "WARN")
        if errs:
            self.health_btn.configure(text=f"Health ({errs} err)", bg="#3d1e22", fg=RED)
        elif warns:
            self.health_btn.configure(text=f"Health ({warns} warn)", bg="#382c18", fg=AMBER)
        else:
            self.health_btn.configure(text="Health OK", bg="#1b3026", fg=GREEN)

    def _refresh_filter_styles(self):
        cur = self.filter_var.get()
        mis_count = len(self.misplaced)
        for label, btn in self.filter_btns.items():
            if label == cur:
                if label == "Misplaced":
                    btn.configure(bg=RED, fg="#ffffff", activebackground="#ff7d75")
                else:
                    btn.configure(bg=ACCENT, fg="#0b1020", activebackground=ACCENT)
            elif label == "Misplaced" and mis_count:
                btn.configure(bg="#2c1a1d", fg=RED, activebackground="#3d2226")
            else:
                btn.configure(bg=PANEL, fg=FG, activebackground=CAP)
            if label == "Misplaced":
                btn.configure(text=f"Misplaced ({mis_count})" if mis_count else "Misplaced")

    def set_filter(self, val: str):
        self.filter_var.set(val)
        self._refresh_version_badge()
        self._refresh_filter_styles()
        self.apply_filter()

    def launch_lmb(self, play: bool = True):
        lmb_exe = self.lmb_dir / "larp-launcher.exe"
        vodka_exe = self.lmb_dir / "vodka.exe"
        if lmb_exe.is_file():
            cmd = [str(lmb_exe), "--play"] if play else [str(lmb_exe)]
        elif vodka_exe.is_file():
            cmd = [str(vodka_exe)]
        else:
            messagebox.showerror(
                "Not found",
                f"Could not find larp-launcher.exe or vodka.exe in:\n{self.lmb_dir}",
            )
            return
        try:
            subprocess.Popen(cmd, cwd=str(self.lmb_dir))
        except Exception as exc:
            messagebox.showerror("Launch failed", f"Could not start {' '.join(cmd)}:\n{exc}")

    def install_mod(self):
        paths = filedialog.askopenfilenames(
            title="Select mod archive or file(s) to install",
            filetypes=[
                ("Mod files & archives", "*.zip *.asi *.dll *.luau"),
                ("ZIP archives", "*.zip"),
                ("VISE plugins", "*.asi"),
                ("Native mods", "*.dll"),
                ("Luau scripts", "*.luau"),
                ("All files", "*.*"),
            ],
        )
        if not paths:
            return
        self.install_mod_paths(list(paths))

    def install_mod_paths(self, paths: list[str]):
        bin_dir = get_mod_root(self.lmb_dir)
        installed = []
        skipped = []

        for raw_path in paths:
            src = Path(raw_path)
            ext = src.suffix.lower()
            if ext == ".zip":
                try:
                    plan = plan_zip_install(src, self.lmb_dir)
                except Exception as exc:
                    skipped.append(f"{src.name}: {exc}")
                    continue
                if not plan:
                    skipped.append(f"{src.name}: empty archive")
                    continue
                preview = "\n".join(
                    f"  • {name}  →  {dst.relative_to(self.lmb_dir)}"
                    for name, dst in plan[:18]
                )
                if len(plan) > 18:
                    preview += f"\n  … and {len(plan) - 18} more file(s)"
                if not messagebox.askyesno(
                    f"Install {src.name}?",
                    f"Extract {len(plan)} file(s) to:\n\n{preview}\n\nContinue?",
                ):
                    continue
                with zipfile.ZipFile(src, "r") as zf:
                    for name, dst in plan:
                        if dst.name.lower() in PROTECTED_ROOT_DLLS and dst.exists():
                            skipped.append(f"{dst.name} (protected core file kept)")
                            continue
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(name) as zin, open(dst, "wb") as zout:
                            shutil.copyfileobj(zin, zout)
                        installed.append(str(dst.relative_to(self.lmb_dir)))
            elif ext in {".asi", ".dll", ".luau"}:
                folder_map = {".asi": bin_dir / "plugins", ".dll": bin_dir / "mods", ".luau": bin_dir / "scripts"}
                dst_dir = folder_map[ext]
                dst_dir.mkdir(parents=True, exist_ok=True)
                dst = dst_dir / src.name
                shutil.copy2(str(src), str(dst))
                installed.append(str(dst.relative_to(self.lmb_dir)))
            else:
                skipped.append(f"{src.name}: unsupported extension")

        if installed or skipped:
            msg = f"Installed {len(installed)} file(s)."
            if skipped:
                msg += "\n\nSkipped:\n" + "\n".join(f"  • {s}" for s in skipped)
            messagebox.showinfo("Install Complete", msg)
            self.refresh()

    def refresh(self, check_misplaced: bool = True):
        self.all_mods = scan_mods(self.lmb_dir)
        self.misplaced = scan_misplaced_files(self.lmb_dir)
        kind_map = {".asi": "Plugin (.asi)", ".dll": "Native (.dll)", ".luau": "Script (.luau)"}
        for src, dst_dir in self.misplaced:
            rel_dst = dst_dir.relative_to(self.lmb_dir)
            self.all_mods.append({
                "name": src.name,
                "stem": src.stem,
                "kind": kind_map.get(src.suffix.lower(), src.suffix),
                "status": "Misplaced",
                "core": False,
                "misplaced": True,
                "target_dir": dst_dir,
                "target_hint": f"Move to {rel_dst}\\",
                "main": src,
                "companions": [],
                "base_dir": src.parent,
                "disabled_dir": src.parent / ".disabled",
                "size": path_size(src),
            })
        self._refresh_version_badge()
        self._refresh_filter_styles()
        self._refresh_health_badge()
        self.apply_filter()
        if check_misplaced and self.misplaced:
            self.after(150, self.warn_misplaced_files)

    def warn_misplaced_files(self):
        if not self.misplaced:
            return
        lines = [
            f"  • {src.relative_to(self.lmb_dir)}  →  should be in {dst_dir.relative_to(self.lmb_dir)}\\"
            for src, dst_dir in self.misplaced
        ]
        if not messagebox.askyesno(
            "Misplaced Mod Files Detected",
            f"Found {len(self.misplaced)} file(s) in the wrong folder:\n\n" + "\n".join(lines)
            + "\n\nMove them to the correct folder(s) now?",
            icon="warning",
            parent=self,
        ):
            return
        moved, errors = 0, []
        for src, dst_dir in self.misplaced:
            try:
                dst_dir.mkdir(parents=True, exist_ok=True)
                dst = dst_dir / src.name
                if dst.exists():
                    errors.append(f"{src.name}: target already exists")
                    continue
                shutil.move(str(src), str(dst))
                moved += 1
            except Exception as exc:
                errors.append(f"{src.name}: {exc}")
        msg = f"Moved {moved} file(s) to the correct folder(s)."
        if errors:
            msg += "\n\nSkipped:\n" + "\n".join(f"  • {e}" for e in errors)
        messagebox.showinfo("Move Complete", msg, parent=self)
        self.refresh(check_misplaced=False)

    def apply_filter(self):
        f = self.filter_var.get()
        q = self.search_var.get().strip().lower()
        items = []
        for m in self.all_mods:
            is_mis = bool(m.get("misplaced"))
            if f == "Misplaced" and not is_mis:
                continue
            if f == "Disabled" and m["status"] != "Disabled":
                continue
            if f == "Plugins (.asi)" and (is_mis or m["kind"] != "Plugin (.asi)"):
                continue
            if f == "Native (.dll)" and (is_mis or m["kind"] != "Native (.dll)"):
                continue
            if f == "Scripts (.luau)" and (is_mis or m["kind"] != "Script (.luau)"):
                continue
            if q and q not in m["name"].lower() and not any(q in c.name.lower() for c in m["companions"]):
                continue
            items.append(m)

        if self.sort_col == "name":
            items.sort(key=lambda m: m["name"].lower(), reverse=not self.sort_asc)
        elif self.sort_col == "status":
            rank = {"Misplaced": 0, "Enabled": 1, "Disabled": 2}
            items.sort(
                key=lambda m: (rank.get(m["status"], 9), not m["core"], m["name"].lower()),
                reverse=not self.sort_asc,
            )
        elif self.sort_col == "kind":
            items.sort(
                key=lambda m: (m["kind"].lower(), m["name"].lower()),
                reverse=not self.sort_asc,
            )
        self.visible_mods = items
        self.tree.delete(*self.tree.get_children())
        for idx, m in enumerate(items):
            if m.get("misplaced"):
                status_text, extras, tag = "Misplaced", m.get("target_hint", "Wrong folder"), "misplaced"
            else:
                status_text = m["status"] + (" (Core)" if m["core"] else "")
                extras = ", ".join(c.name + ("/" if c.is_dir() else "") for c in m["companions"]) or "—"
                tag = "core" if m["core"] else ("enabled" if m["status"] == "Enabled" else "disabled")
            self.tree.insert("", "end", iid=str(idx), tags=(tag,), values=(
                status_text, m["name"], m["kind"], format_size(m["size"]), extras
            ))

        enabled_count = sum(1 for m in self.all_mods if m["status"] == "Enabled")
        disabled_count = sum(1 for m in self.all_mods if m["status"] == "Disabled")
        mis_count = len(self.misplaced)
        if mis_count:
            self.count_label.configure(
                text=f"{enabled_count} enabled  •  {disabled_count} disabled  •  {mis_count} misplaced",
                fg=RED,
            )
        else:
            self.count_label.configure(text=f"{enabled_count} enabled  •  {disabled_count} disabled", fg=MUTED)
        self.update_detail()

    def _selected_mods(self) -> list[dict]:
        return [
            self.visible_mods[int(iid)]
            for iid in self.tree.selection()
            if 0 <= int(iid) < len(self.visible_mods)
        ]

    def update_detail(self):
        selected = self._selected_mods()
        if not selected:
            self.detail_label.configure(text="Select one or more mods (Ctrl/Shift). Double-click a mod to open its config.")
            self.toggle_btn.configure(text="Disable Selected", bg=AMBER, fg="#1a1200")
            self.config_btn.configure(state="disabled")
            return
        if len(selected) > 1:
            self.detail_label.configure(text=f"{len(selected)} mods selected — actions apply to all selected.")
            self.toggle_btn.configure(text=f"Toggle {len(selected)} Selected", bg=ACCENT, fg="#0b1020")
            self.config_btn.configure(state="disabled")
            return
        m = selected[0]
        cfgs = find_configs_for_mod(m)
        self.config_btn.configure(state="normal" if cfgs else "disabled")
        if m.get("misplaced"):
            self.detail_label.configure(text=f"MISPLACED: {m['main']}  →  {m['target_hint']}")
            self.toggle_btn.configure(text="Move to Right Folder", bg=GREEN, fg="#0b1410")
            return
        comp_txt = f" + {len(m['companions'])} companion item(s)" if m["companions"] else ""
        core_txt = "  [Core VISE plugin]" if m["core"] else ""
        self.detail_label.configure(text=f"{m['main']}{comp_txt}{core_txt}")
        if m["status"] == "Enabled":
            self.toggle_btn.configure(text="Disable Selected", bg=AMBER, fg="#1a1200")
        else:
            self.toggle_btn.configure(text="Enable Selected", bg=GREEN, fg="#0b1410")

    def toggle_selected(self):
        selected = self._selected_mods()
        if not selected:
            messagebox.showinfo("No selection", "Select one or more mods first.")
            return
        core_enabled = [m for m in selected if m["core"] and m["status"] == "Enabled"]
        if core_enabled:
            names = ", ".join(m["name"] for m in core_enabled)
            if not messagebox.askyesno(
                "Core VISE plugin",
                f"You selected core VISE plugin(s): {names}\nDisabling them may break other mods.\n\nContinue?",
            ):
                return
        errors = []
        for m in selected:
            try:
                if m.get("misplaced"):
                    dst_dir = m["target_dir"]
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    dst = dst_dir / m["main"].name
                    if dst.exists():
                        errors.append(f"{m['name']}: target already exists")
                        continue
                elif m["status"] == "Enabled":
                    m["disabled_dir"].mkdir(parents=True, exist_ok=True)
                    dst = m["disabled_dir"] / m["main"].name
                else:
                    m["base_dir"].mkdir(parents=True, exist_ok=True)
                    dst = m["base_dir"] / m["main"].name
                shutil.move(str(m["main"]), str(dst))
            except Exception as exc:
                errors.append(f"{m['name']}: {exc}")
        if errors:
            messagebox.showerror("Some moves failed", "\n".join(errors) + "\n\nMake sure the game is closed.")
        self.refresh(check_misplaced=False)

    def uninstall_selected(self):
        selected = self._selected_mods()
        if not selected:
            messagebox.showinfo("No selection", "Select one or more mods first.")
            return
        targets: list[Path] = []
        for m in selected:
            targets.append(m["main"])
            targets.extend(m["companions"])
        # Deduplicate preserving order
        seen = set()
        uniq = []
        for t in targets:
            if t not in seen:
                seen.add(t)
                uniq.append(t)
        listing = "\n".join(f"  • {p}" for p in uniq[:20])
        if len(uniq) > 20:
            listing += f"\n  … and {len(uniq) - 20} more item(s)"
        mode_txt = "Move to Backup Trash" if self.use_trash_var.get() else "PERMANENTLY DELETE"
        has_core = any(m["core"] for m in selected)
        warn = "\n\nWARNING: Includes core VISE plugin(s)!" if has_core else ""
        if not messagebox.askyesno(
            f"{mode_txt} ({len(selected)} mod(s))",
            f"{mode_txt} these {len(uniq)} item(s)?\n\n{listing}{warn}\n\nMake sure the game is closed.",
        ):
            return

        if self.use_trash_var.get():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            for m in selected:
                m_targets = [m["main"]] + m["companions"]
                bucket = self.lmb_dir / ".mod-trash" / f"{stamp}_{m['stem']}"
                bucket.mkdir(parents=True, exist_ok=True)
                records = []
                try:
                    for i, p in enumerate(m_targets):
                        if not p.exists():
                            continue
                        stored_name = f"{i}_{p.name}"
                        shutil.move(str(p), str(bucket / stored_name))
                        records.append({"stored": stored_name, "original": str(p)})
                    (bucket / "_meta.json").write_text(json.dumps({
                        "name": m["name"],
                        "kind": m["kind"],
                        "removed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "items": records,
                    }, indent=2), encoding="utf-8")
                except Exception as exc:
                    messagebox.showerror("Error", f"Uninstall failed for {m['name']}:\n{exc}\n\nMake sure the game is closed.")
        else:
            for p in uniq:
                try:
                    if p.is_dir():
                        shutil.rmtree(p)
                    elif p.exists():
                        p.unlink()
                except Exception as exc:
                    messagebox.showerror("Error", f"Delete failed for {p.name}:\n{exc}")
        self.refresh(check_misplaced=False)

    def open_config(self):
        selected = self._selected_mods()
        if len(selected) != 1:
            return
        cfgs = find_configs_for_mod(selected[0])
        if not cfgs:
            return
        if len(cfgs) == 1:
            open_in_editor(cfgs[0])
            return
        menu = tk.Menu(self, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020")
        for c in cfgs:
            menu.add_command(label=c.name, command=lambda p=c: open_in_editor(p))
        try:
            menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())
        finally:
            menu.grab_release()

    def _copy_to_clipboard(self, text: str):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.detail_label.configure(text=f"Copied: {text}")

    def _show_context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():
            self.tree.selection_set(row)
        selected = self._selected_mods()
        if not selected:
            return

        menu = tk.Menu(
            self, tearoff=0, bg=PANEL, fg=FG,
            activebackground=ACCENT, activeforeground="#0b1020",
            disabledforeground=MUTED,
        )

        if len(selected) == 1:
            m = selected[0]
            if m.get("misplaced"):
                menu.add_command(label="Move to Right Folder", command=self.toggle_selected)
            elif m["status"] == "Enabled":
                menu.add_command(label="Disable Mod", command=self.toggle_selected)
            else:
                menu.add_command(label="Enable Mod", command=self.toggle_selected)

            cfgs = find_configs_for_mod(m)
            if len(cfgs) == 1:
                menu.add_command(label=f"Open Config ({cfgs[0].name})", command=lambda p=cfgs[0]: open_in_editor(p))
            elif len(cfgs) > 1:
                sub = tk.Menu(menu, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020")
                for c in cfgs:
                    sub.add_command(label=c.name, command=lambda p=c: open_in_editor(p))
                menu.add_cascade(label="Open Config", menu=sub)
            else:
                menu.add_command(label="Open Config (none)", state="disabled")

            menu.add_command(label="Open File Location", command=self.open_folder)
            menu.add_separator()
            menu.add_command(label="Copy File Path", command=lambda p=str(m["main"]): self._copy_to_clipboard(p))
            menu.add_separator()
            del_lbl = "Uninstall / Move to Trash" if self.use_trash_var.get() else "Delete Permanently"
            menu.add_command(label=del_lbl, command=self.uninstall_selected)
        else:
            menu.add_command(label=f"Toggle {len(selected)} Selected", command=self.toggle_selected)
            menu.add_separator()
            paths = "\n".join(str(m["main"]) for m in selected)
            menu.add_command(label="Copy All Paths", command=lambda t=paths: self._copy_to_clipboard(t))
            menu.add_separator()
            del_lbl = f"Uninstall {len(selected)} Selected (Trash)" if self.use_trash_var.get() else f"Delete {len(selected)} Permanently"
            menu.add_command(label=del_lbl, command=self.uninstall_selected)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def toggle_sort(self, col: str):
        if self.sort_col == col:
            self.sort_asc = not self.sort_asc
        else:
            self.sort_col = col
            self.sort_asc = True
        titles = {"status": "Status", "name": "Mod File", "kind": "Type"}
        arrow = "▲" if self.sort_asc else "▼"
        for k, label in titles.items():
            text = f"{label} {arrow}" if k == col else label
            self.tree.heading(k, text=text, command=lambda c=k: self.toggle_sort(c))
        self.apply_filter()

    def open_folder(self):
        selected = self._selected_mods()
        if selected and selected[0]["main"].exists():
            subprocess.Popen(["explorer", "/select,", str(selected[0]["main"])])
        else:
            target = get_mod_root(self.lmb_dir)
            if target.exists():
                subprocess.Popen(["explorer", str(target)])


if __name__ == "__main__":
    app = ModManagerApp()
    app.mainloop()
