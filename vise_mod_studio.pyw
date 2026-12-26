"""VISE Mod Studio — lightweight standalone GUI to install, enable, disable,
uninstall, restore, snapshot, migrate, inspect keybinds, and run health checks
for Larp More Better (LMB), VODKA, and other VISE-based runners.
"""

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.error
import urllib.request
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

APP_VERSION = "1.05"
DETAIL_HINT = "Select one or more mods (Ctrl/Shift). Double-click a mod to edit its info. Drag mod files onto the window to install."
GAME_POLL_MS = 4000

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"
VERSIONS_FILE_NAME = ".mod-versions.json"
PROFILES_FILE_NAME = ".mod-profiles.json"
MANIFEST_DIR_NAME = ".mod-manifests"

CORE_PLUGINS = {"vise-luau.asi", "vise-textures.asi", "vise-vfs.asi"}
PROTECTED_ROOT_DLLS = {"xinput1_4.dll", "vise_core.dll", "vicehook.dll"}
MOD_EXTS = {".asi", ".dll", ".luau"}
MOD_FOLDER_NAMES = {"plugins", "mods", "scripts", ".disabled"}
RUNNER_STATE_DIRS = {".config-snapshots", ".mod-trash", MANIFEST_DIR_NAME}
ARCHIVE_DOC_EXTS = {"", ".txt", ".md", ".rtf", ".html", ".pdf"}
ARCHIVE_DOC_RE = re.compile(
    r"^(?:readme|license|licence|copying|notice|third[-_]?party|changelog|changes|credits|authors|sha256sums|checksums)(?:[._-].*)?$|\.md$",
    re.IGNORECASE,
)
ARCHIVE_DOC_STEM_RE = re.compile(
    r"^(?:readme.*|readmefirst|pleaseread.*|license.*|licence.*|.*license|.*licence|"
    r"copying|notice|thirdparty.*|changelog|changes|credits|authors|"
    r"sha256sums|checksums|instructions?|howtoinstall|installnotes?|ofl)$",
    re.IGNORECASE,
)
ARCHIVE_JUNK_DIRS = {"installer", "installers", "source", "src", "docs", "doc", "about", "licenses", "licence", ".git", ".github", "__pycache__"}
ARCHIVE_INSTALLER_EXTS = {".bat", ".cmd", ".ps1", ".sh"}
ARCHIVE_INSTALLER_EXE_RE = re.compile(r"(?:setup|install|uninstall)", re.IGNORECASE)
ARCHIVE_SETUP_EXE_RE = re.compile(r"(?:setup|install)", re.IGNORECASE)


class SetupExeRequiredError(ValueError):
    """Raised when a package must be installed by its own setup .exe.

    Such packages (e.g. a ``files/`` payload plus ``*Setup.exe`` with no
    standard ``plugins/``/``mods/``/``scripts/`` layout and no loose top-level
    ``.asi``/``.dll``/``.luau``) must not be dumped into ``plugins/``.
    """

    def __init__(self, setup_rel: str):
        self.setup_rel = setup_rel
        super().__init__(f"run the included setup program ({setup_rel}) instead")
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


def _bind_tooltip(widget, text: str) -> None:
    tip: dict[str, tk.Toplevel | None] = {"win": None}

    def show(_event=None):
        if tip["win"] is not None:
            return
        win = tk.Toplevel(widget)
        win.wm_overrideredirect(True)
        win.configure(bg=EDGE)
        tk.Label(
            win, text=text, bg=CARD, fg=FG, font=("Segoe UI", 8),
            padx=8, pady=4, justify="left", wraplength=280
        ).pack(padx=1, pady=1)
        x = widget.winfo_rootx()
        y = widget.winfo_rooty() + widget.winfo_height() + 6
        win.geometry(f"+{x}+{y}")
        tip["win"] = win

    def hide(_event=None):
        win = tip["win"]
        tip["win"] = None
        if win is not None:
            win.destroy()

    widget.bind("<Enter>", show)
    widget.bind("<Leave>", hide)


def load_config() -> dict:
    if CONFIG_FILE.is_file():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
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


def detect_runner_label(folder: str, fallback: str) -> str:
    """Short switcher label: LMB / VODKA when recognized, otherwise the folder name."""
    if not folder:
        return fallback
    p = Path(folder)
    if not p.is_dir():
        return fallback
    if (p / "larp-launcher.exe").is_file() or (p / "lmb.toml").is_file():
        return "LMB"
    if (p / "vodka-launcher.exe").is_file() or (p / "vodka.exe").is_file():
        return "VODKA"
    name = p.name
    if name.lower() in {"release", "bin", "target"} and p.parent.name:
        name = p.parent.name
    return name if len(name) <= 14 else name[:13] + "…"


def read_lmb_version(lmb_dir: Path) -> str:
    """Read installed runner version from version.json, lmb.toml, launcher PE metadata, or folder name."""
    vjson = get_mod_root(lmb_dir) / "version.json"
    if vjson.is_file():
        try:
            data = json.loads(vjson.read_text(encoding="utf-8-sig", errors="replace"))
            ver = str(data.get("version") or data.get("compat_version") or "").strip()
            if ver:
                return ver
        except Exception:
            pass
    toml_path = lmb_dir / "lmb.toml"
    if toml_path.is_file():
        try:
            txt = toml_path.read_text(encoding="utf-8-sig", errors="replace")
            m = re.search(r"^\s*last_version\s*=\s*['\"]([^'\"]+)['\"]", txt, re.MULTILINE)
            if m:
                return m.group(1).strip()
        except Exception:
            pass
    for exe_name in ("vodka-launcher.exe", "larp-launcher.exe", "vodka.exe", "larp.exe"):
        exe_path = lmb_dir / exe_name
        if exe_path.is_file():
            pe_ver = read_pe_version(exe_path)
            if pe_ver:
                return pe_ver
    return extract_version_from_name(lmb_dir.name)


def read_vise_version(lmb_dir: Path) -> str:
    """Read installed VISE version from bin/vise-bundle.json."""
    vjson = get_mod_root(lmb_dir) / "vise-bundle.json"
    if vjson.is_file():
        try:
            data = json.loads(vjson.read_text(encoding="utf-8-sig", errors="replace"))
            return str(data.get("version") or "").strip()
        except Exception:
            pass
    return ""


# ---------------------------------------------------------------------------
# Mod version detection (PE VS_VERSIONINFO + companion metadata + logs + cache)
# ---------------------------------------------------------------------------

_SEMVER_RE = re.compile(
    r"(?:^|[\s_\-\(\[])[vV]?(\d+\.\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z][0-9A-Za-z.-]*)?)(?:$|[\s_\-\)\]\.])"
)
_STRICT_LOG_VER_RE = re.compile(
    r'(?:version\s*[=:]\s*["\']?|\bv)(\d+\.\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z][0-9A-Za-z.-]*)?)',
    re.IGNORECASE,
)


def normalize_version(raw: str) -> str:
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        return ""
    # Replace comma-separated Windows PE versions like "1, 2, 3, 0" -> "1.2.3.0"
    if re.fullmatch(r"\d+\s*,\s*\d+(?:\s*,\s*\d+){1,2}", s):
        s = ".".join(p.strip() for p in s.split(","))
    if s[0].isdigit():
        return f"v{s}"
    if s[0] in ("v", "V") and len(s) > 1 and s[1].isdigit():
        return f"v{s[1:]}"
    return s


_BUILD_TAG_RE = re.compile(
    r"[-+.](?:win(?:dows)?(?:32|64)?|x64|x86|amd64|arm64|64bit|32bit|release|final|portable|full|lite|stable|build)$",
    re.IGNORECASE,
)


def extract_version_from_name(filename: str) -> str:
    """Best-effort version extraction from a zip or mod filename like MyMod-v1.2.3.zip."""
    stem = Path(filename).stem
    # Prefer explicit v-prefixed token first (e.g. -v1.2, -v2)
    m = re.search(r"(?:^|[\s_\-\(\[])[vV](\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z.-]+)?)(?:$|[\s_\-\)\]])", stem)
    if not m:
        # Fallback: require at least major.minor (avoid matching years like 2026)
        m = re.search(r"(?:^|[\s_\-\(\[])(\d+\.\d+(?:\.\d+){0,2}(?:[-+][0-9A-Za-z.-]+)?)(?:$|[\s_\-\)\]])", stem)
    if not m:
        return ""
    ver = m.group(1)
    # Packaging tags like "-win64" or "-release" aren't part of the version
    prev = None
    while prev != ver:
        prev = ver
        ver = _BUILD_TAG_RE.sub("", ver)
    return normalize_version(ver)


def extract_mod_name_from_source(source_name: str) -> str:
    """Derive a clean display name from an archive, folder, or mod filename."""
    stem = Path(source_name).stem if Path(source_name).suffix.lower() in {".zip", ".asi", ".dll", ".luau"} else source_name
    # Strip trailing version / build tags
    cleaned = re.sub(
        r"[\s_\-\(\[]*[vV]?\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z.-]+)?[\)\]]*$",
        "",
        stem,
    )
    prev = None
    while prev != cleaned:
        prev = cleaned
        cleaned = _BUILD_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"[_\-]+", " ", cleaned).strip(" ._-")
    return cleaned or stem


_BUNDLE_META_NAMES = {
    "manifest.json", "mod.json", "package.json", "version.json",
    "version.txt", "readme.md", "readme.txt", "changelog.md",
}


_URL_RE = re.compile(r"https?://[^\s<>\"')\]`]+", re.IGNORECASE)
_URL_SKIP_RE = re.compile(
    r"(?:raw\.githubusercontent\.com|opensource\.org|gnu\.org|creativecommons\.org|"
    r"choosealicense\.com|spdx\.org|signpath\.(?:io|org)|img\.shields\.io|"
    r"github\.com/letilav0/vise(?:/|$)|\.(?:png|jpe?g|gif|webp|svg|ico)(?:\?|$))",
    re.IGNORECASE,
)


def _extract_mod_url_from_text(txt: str) -> str:
    """Pick the best mod page / repository URL from README or metadata text."""
    candidates: list[str] = []
    for m in _URL_RE.finditer(txt):
        u = m.group(0).rstrip(".,;:!)")
        if _URL_SKIP_RE.search(u):
            continue
        if u not in candidates:
            candidates.append(u)
    if not candidates:
        return ""
    # Prefer dedicated mod sites, then GitHub repos, then first clean link
    for pat in (
        r"gta6-mods\.|nexusmods\.com|gta5-mods\.com|moddb\.com|lcpdfr\.com",
        r"github\.com/[^/]+/[^/]+",
    ):
        for u in candidates:
            if re.search(pat, u, re.IGNORECASE):
                return u
    return candidates[0]


def extract_bundle_metadata(named_texts: list[tuple[str, str]]) -> tuple[str, str, str]:
    """Extract (mod_name, version, url) from metadata/readme files inside a ZIP or dropped folder."""
    found_name = ""
    found_ver = ""
    found_url = ""
    # Prefer structured JSON/version files over README/CHANGELOG
    ordered = sorted(
        named_texts,
        key=lambda kv: (0 if kv[0].lower().endswith(".json") else (1 if "version" in kv[0].lower() or kv[0].lower().endswith("_update.txt") else 2), kv[0].lower()),
    )
    for fname, txt in ordered:
        nl = fname.lower()
        if not txt.strip():
            continue
        if nl.endswith(".json"):
            try:
                data = json.loads(txt)
                if isinstance(data, dict):
                    if not found_ver:
                        v = str(data.get("version") or data.get("mod_version") or "").strip()
                        if v:
                            found_ver = normalize_version(v)
                    if not found_name:
                        n = str(data.get("display_name") or data.get("name") or data.get("title") or "").strip()
                        if n and len(n) <= 80:
                            found_name = n
                    if not found_url:
                        raw_u = data.get("url") or data.get("homepage") or data.get("mod_page") or data.get("repository") or ""
                        if isinstance(raw_u, dict):
                            raw_u = raw_u.get("url") or ""
                        u = str(raw_u).strip()
                        if u.startswith(("http://", "https://")) and not _URL_SKIP_RE.search(u):
                            found_url = u
            except Exception:
                pass
        elif nl.endswith("_update.txt"):
            if not found_ver:
                m = re.search(r"^\s*(?:installed|version)\s*=\s*([^\r\n#;]+)", txt, re.MULTILINE | re.IGNORECASE)
                if m:
                    found_ver = normalize_version(m.group(1))
        elif nl == "version.txt":
            if not found_ver:
                first = txt.strip().splitlines()[0].strip()
                if first and re.match(r"^[vV]?\d+\.\d+", first):
                    found_ver = normalize_version(first)
        else:
            # README / CHANGELOG: check first 25 lines for heading & version, full text for mod URL
            lines = txt.splitlines()[:25]
            if not found_name:
                for line in lines[:5]:
                    mh = re.match(r"^\s*#\s+(.+?)\s*$", line)
                    if mh:
                        title = re.sub(r"\s*[vV]?\d+\.\d+(?:\.\d+)*.*$", "", mh.group(1)).strip(" -—:")
                        if title and title.lower() not in {"changelog", "readme", "release notes"} and len(title) <= 80:
                            found_name = title
                            break
            if not found_ver:
                for line in lines:
                    mv = _STRICT_LOG_VER_RE.search(line)
                    if mv:
                        found_ver = normalize_version(mv.group(1))
                        break
            if not found_url:
                found_url = _extract_mod_url_from_text(txt)
        if found_name and found_ver and found_url:
            break
    return found_name, found_ver, found_url


def _pe_rva_to_offset(sections: list[tuple[int, int, int, int]], rva: int) -> int | None:
    for vaddr, vsize, raw_off, raw_size in sections:
        span = max(vsize, raw_size)
        if vaddr <= rva < vaddr + span:
            off = raw_off + (rva - vaddr)
            if off >= 0:
                return off
    return None


def _read_pe_string_table_version(blob: bytes) -> str:
    """Extract ProductVersion or FileVersion from a raw VS_VERSIONINFO resource blob."""
    if len(blob) < 6:
        return ""
    # Search UTF-16LE keys inside StringFileInfo (cleanly null-terminated)
    for key in ("ProductVersion", "FileVersion"):
        marker = (key + "\x00").encode("utf-16-le")
        idx = blob.find(marker)
        if idx == -1:
            continue
        pos = idx + len(marker)
        # Align to 4-byte DWORD boundary inside VS_VERSIONINFO String struct
        rem = pos % 4
        if rem:
            pos += 4 - rem
        if pos >= len(blob):
            continue
        end = pos
        while end + 1 < len(blob):
            ch = struct.unpack_from("<H", blob, end)[0]
            if ch == 0:
                break
            end += 2
        if end > pos:
            val = blob[pos:end].decode("utf-16-le", errors="ignore").strip()
            if val and not re.fullmatch(r"0(?:\.0)*", val):
                return val
    # Fallback: VS_FIXEDFILEINFO (signature 0xFEEF04BD)
    sig_pos = blob.find(struct.pack("<I", 0xFEEF04BD))
    if sig_pos != -1 and sig_pos + 24 <= len(blob):
        f_ms, f_ls, p_ms, p_ls = struct.unpack_from("<IIII", blob, sig_pos + 8)
        ms, ls = (p_ms, p_ls) if (p_ms or p_ls) else (f_ms, f_ls)
        if ms or ls:
            parts = [ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF]
            while len(parts) > 2 and parts[-1] == 0:
                parts.pop()
            return ".".join(str(p) for p in parts)
    return ""


def read_pe_version_bytes(data: bytes) -> str:
    """Pure-Python PE VS_VERSIONINFO reader working on raw DLL/ASI bytes."""
    try:
        if len(data) < 0x40 or data[:2] != b"MZ":
            return ""
        pe_off = struct.unpack_from("<I", data, 0x3C)[0]
        if pe_off + 24 > len(data) or data[pe_off:pe_off + 4] != b"PE\x00\x00":
            return ""
        num_sections = struct.unpack_from("<H", data, pe_off + 6)[0]
        opt_size = struct.unpack_from("<H", data, pe_off + 20)[0]
        opt_off = pe_off + 24
        if opt_off + opt_size > len(data):
            return ""
        magic = struct.unpack_from("<H", data, opt_off)[0]
        if magic == 0x20B:  # PE32+
            dd_off = opt_off + 112
        elif magic == 0x10B:  # PE32
            dd_off = opt_off + 96
        else:
            return ""
        if dd_off + 24 > opt_off + opt_size:
            return ""
        rsrc_rva, rsrc_size = struct.unpack_from("<II", data, dd_off + 16)  # DataDirectory[2]
        if not rsrc_rva or not rsrc_size:
            return ""

        sec_off = opt_off + opt_size
        sections: list[tuple[int, int, int, int]] = []
        for i in range(num_sections):
            soff = sec_off + i * 40
            if soff + 40 > len(data):
                break
            vsize, vaddr, raw_size, raw_off = struct.unpack_from("<IIII", data, soff + 8)
            sections.append((vaddr, vsize, raw_off, raw_size))

        rsrc_base = _pe_rva_to_offset(sections, rsrc_rva)
        if rsrc_base is None or rsrc_base + 16 > len(data):
            return ""

        def iter_dir(dir_off: int):
            if dir_off + 16 > len(data):
                return
            n_named, n_id = struct.unpack_from("<HH", data, dir_off + 12)
            for j in range(n_named + n_id):
                eoff = dir_off + 16 + j * 8
                if eoff + 8 > len(data):
                    break
                name_or_id, data_or_subdir = struct.unpack_from("<II", data, eoff)
                yield name_or_id, data_or_subdir

        # Level 1: RT_VERSION (16)
        for type_id, sub1 in iter_dir(rsrc_base):
            if type_id != 16 or not (sub1 & 0x80000000):
                continue
            off1 = rsrc_base + (sub1 & 0x7FFFFFFF)
            # Level 2: version resource name/id
            for _, sub2 in iter_dir(off1):
                if not (sub2 & 0x80000000):
                    continue
                off2 = rsrc_base + (sub2 & 0x7FFFFFFF)
                # Level 3: language
                for _, entry_ptr in iter_dir(off2):
                    if entry_ptr & 0x80000000:
                        continue
                    ent_off = rsrc_base + entry_ptr
                    if ent_off + 8 > len(data):
                        continue
                    blob_rva, blob_size = struct.unpack_from("<II", data, ent_off)
                    blob_off = _pe_rva_to_offset(sections, blob_rva)
                    if blob_off is not None and blob_off + blob_size <= len(data):
                        ver = _read_pe_string_table_version(data[blob_off:blob_off + blob_size])
                        if ver:
                            return ver
    except Exception:
        return ""
    return ""


_FILE_CACHE: dict[tuple[str, str], tuple[tuple[int, int], str]] = {}


def _cached_file_value(path: Path, kind: str, compute) -> str:
    """Memoize an expensive per-file value, invalidated when size or mtime changes."""
    try:
        st = path.stat()
    except OSError:
        return ""
    sig = (st.st_size, st.st_mtime_ns)
    key = (kind, os.path.normcase(str(path)))
    hit = _FILE_CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    value = compute(path, st.st_size)
    _FILE_CACHE[key] = (sig, value)
    return value


def _compute_pe_version(path: Path, size: int) -> str:
    if size <= 0 or size > 64 * 1024 * 1024:
        return ""
    try:
        return read_pe_version_bytes(path.read_bytes())
    except OSError:
        return ""


def read_pe_version(path: Path) -> str:
    """Read PE FileVersion/ProductVersion from a .asi or .dll file on disk."""
    return _cached_file_value(path, "pe", _compute_pe_version)


_GITHUB_REPO_RE = re.compile(r"https?://(?:www\.)?github\.com/([^/]+)/([^/#?]+)", re.IGNORECASE)
_GITEA_REPO_RE = re.compile(r"https?://git\.gtahub\.st/([^/]+)/([^/#?]+)", re.IGNORECASE)


def mod_version_key(ver: str) -> tuple[int, ...] | None:
    """Return a comparable version key, or None when the value is not a normal version."""
    text = (ver or "").strip().lstrip("vV").strip(".")
    if not text or "/" in text:
        return None
    text = text.replace("-", ".")
    parts = [p for p in text.split(".") if p != ""]
    nums: list[int] = []
    for part in parts:
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits:
            return None
        nums.append(int(digits))
    if not nums:
        return None
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:4])


def _http_json(url: str, timeout: float = 10.0) -> tuple[dict | None, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"VISE-Mod-Studio/{APP_VERSION}",
            "Accept": "application/vnd.github+json, application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            return None, "rate limited"
        return None, "Could not reach the mod page"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return None, "Could not reach the mod page"
    return (data if isinstance(data, dict) else None), ""


def fetch_latest_mod_release(page_url: str) -> dict:
    """Look up the latest published version for a saved mod page URL."""
    url = (page_url or "").strip()
    if not url:
        return {"ok": False, "reason": "No mod page saved"}
    gh = _GITHUB_REPO_RE.search(url)
    if gh:
        owner, repo = gh.group(1), gh.group(2).removesuffix(".git")
        api = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        data, err = _http_json(api)
        if not data:
            return {"ok": False, "reason": err or "Could not reach the mod page", "page_url": url, "rate_limited": err == "rate limited"}
        version = str(data.get("tag_name") or data.get("name") or "").strip()
        page = str(data.get("html_url") or url).strip()
        if not version:
            return {"ok": False, "reason": "Page has no readable version", "page_url": page}
        return {"ok": True, "version": version, "page_url": page, "source": "github"}
    gitea = _GITEA_REPO_RE.search(url)
    if gitea:
        owner, repo = gitea.group(1), gitea.group(2).removesuffix(".git")
        api = f"https://git.gtahub.st/api/v1/repos/{owner}/{repo}/releases/latest"
        data, err = _http_json(api)
        if not data:
            return {"ok": False, "reason": err or "Could not reach the mod page", "page_url": url, "rate_limited": err == "rate limited"}
        version = str(data.get("tag_name") or data.get("name") or "").strip()
        page = str(data.get("html_url") or url).strip()
        if not version:
            return {"ok": False, "reason": "Page has no readable version", "page_url": page}
        return {"ok": True, "version": version, "page_url": page, "source": "gitea"}
    return {"ok": False, "reason": "Page has no readable version", "page_url": url}


def check_installed_mod_updates(mods: list[dict]) -> dict:
    """Check unique installed mods for newer releases. One request per mod page."""
    groups: dict[str, dict] = {}
    for mod in mods:
        name = str(mod.get("display_name") or mod.get("name") or "").strip()
        url = str(mod.get("url") or "").strip()
        version = str(mod.get("version") or "").strip()
        key = url.lower() if url else f"name:{name.lower()}"
        group = groups.get(key)
        if group is None:
            groups[key] = {"name": name, "url": url, "version": version, "files": [mod.get("name", "")]}
        else:
            group["files"].append(mod.get("name", ""))
            current_key = mod_version_key(group["version"])
            incoming_key = mod_version_key(version)
            if incoming_key and (current_key is None or incoming_key > current_key):
                group["version"] = version
            elif version and not group["version"]:
                group["version"] = version
            if name and not group["name"]:
                group["name"] = name

    updates: list[dict] = []
    unchecked: list[dict] = []
    current = 0
    github_limited = False
    gitea_limited = False
    for group in groups.values():
        if not group["url"]:
            unchecked.append({**group, "reason": "No mod page saved"})
            continue
        is_github = bool(_GITHUB_REPO_RE.search(group["url"]))
        is_gitea = bool(_GITEA_REPO_RE.search(group["url"]))
        if (is_github and github_limited) or (is_gitea and gitea_limited):
            unchecked.append({**group, "reason": "Could not reach the mod page", "page_url": group["url"]})
            continue
        latest = fetch_latest_mod_release(group["url"])
        if latest.get("rate_limited"):
            if is_github:
                github_limited = True
            elif is_gitea:
                gitea_limited = True
        if not latest.get("ok"):
            reason = latest.get("reason") or "Could not reach the mod page"
            if reason == "rate limited":
                reason = "Could not reach the mod page"
            unchecked.append({**group, "reason": reason, "page_url": latest.get("page_url") or group["url"]})
            continue
        remote = str(latest.get("version") or "")
        installed_key = mod_version_key(group["version"])
        remote_key = mod_version_key(remote)
        page = latest.get("page_url") or group["url"]
        if installed_key and remote_key and remote_key > installed_key:
            updates.append({
                "name": group["name"],
                "installed": group["version"],
                "latest": remote,
                "page_url": page,
                "url": group["url"],
                "files": list(group["files"]),
            })
        elif not installed_key and remote_key:
            unchecked.append({
                **group,
                "reason": f"Latest is {normalize_version(remote)}, installed version is unknown",
                "page_url": page,
            })
        else:
            current += 1
    updates.sort(key=lambda item: item["name"].lower())
    unchecked.sort(key=lambda item: item["name"].lower())
    return {
        "updates": updates,
        "unchecked": unchecked,
        "current": current,
        "checked": len(groups),
        "rate_limited": github_limited or gitea_limited,
    }


STUDIO_REPO = "triksterismm/VISE-Mod-Studio"
STUDIO_RELEASE_API = f"https://api.github.com/repos/{STUDIO_REPO}/releases/latest"
_STUDIO_DOWNLOAD_RE = re.compile(
    rf"^https://github\.com/{re.escape(STUDIO_REPO)}/releases/download/[^/]+/[^/?#]+$",
    re.IGNORECASE,
)
_STUDIO_DOWNLOAD_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}


def studio_version_key(ver: str) -> tuple[int, ...] | None:
    """Compare studio versions. The app stores 1.05 for v1.0.5 and 1.10 for v1.1.0."""
    text = (ver or "").strip().lstrip("vV").strip()
    short = re.fullmatch(r"(\d+)\.(\d)(\d)", text)
    if short:
        return (int(short.group(1)), int(short.group(2)), int(short.group(3)))
    return mod_version_key(text)


def _studio_download_url_ok(url: str) -> bool:
    return bool(_STUDIO_DOWNLOAD_RE.match((url or "").strip()))


def fetch_latest_studio_release() -> dict:
    """Look up the latest VISE Mod Studio GitHub release."""
    data, err = _http_json(STUDIO_RELEASE_API)
    if not data:
        return {
            "ok": False,
            "reason": "GitHub is limiting update checks for now" if err == "rate limited" else "Could not check for a VISE Mod Studio update",
            "rate_limited": err == "rate limited",
        }
    version = str(data.get("tag_name") or data.get("name") or "").strip()
    page = str(data.get("html_url") or f"https://github.com/{STUDIO_REPO}/releases/latest").strip()
    zip_name = ""
    zip_url = ""
    sums_url = ""
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "").strip()
        if not _studio_download_url_ok(url):
            continue
        if name == "SHA256SUMS.txt":
            sums_url = url
        elif name.lower().startswith("vise-mod-studio-") and name.lower().endswith("-win64.zip"):
            zip_name = name
            zip_url = url
    if not version:
        return {"ok": False, "reason": "The latest release has no readable version", "page_url": page}
    local_key = studio_version_key(APP_VERSION)
    remote_key = studio_version_key(version)
    newer = bool(local_key and remote_key and remote_key > local_key)
    return {
        "ok": True,
        "version": version,
        "page_url": page,
        "newer": newer,
        "zip_name": zip_name,
        "zip_url": zip_url,
        "sums_url": sums_url,
    }


def _sha256_for_download(sums_text: str, filename: str) -> str:
    for line in (sums_text or "").splitlines():
        if filename not in line:
            continue
        match = re.search(r"\b([A-Fa-f0-9]{64})\b", line)
        if match:
            return match.group(1).lower()
    return ""


def _download_studio_file(url: str, dest: Path, progress=None) -> None:
    if not _studio_download_url_ok(url):
        raise ValueError("The update download link is not from the VISE Mod Studio release.")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"VISE-Mod-Studio/{APP_VERSION}",
            "Accept": "application/octet-stream",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        final_host = urllib.parse.urlparse(resp.geturl()).hostname or ""
        if final_host.lower() not in _STUDIO_DOWNLOAD_HOSTS and not final_host.lower().endswith(".githubusercontent.com"):
            raise ValueError("The update download was redirected to an unexpected site.")
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with dest.open("wb") as out:
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)


def _safe_extract_zip(zip_path: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            target = (dest / info.filename).resolve()
            if target != dest and dest not in target.parents:
                raise ValueError("The update package contains an unsafe path.")
        zf.extractall(dest)


def stage_studio_update(release: dict, progress=None) -> Path:
    """Download, verify, and unpack the win64 release. Returns the folder with the new exe."""
    zip_url = str(release.get("zip_url") or "")
    zip_name = str(release.get("zip_name") or "")
    sums_url = str(release.get("sums_url") or "")
    if not zip_url or not zip_name or not sums_url:
        raise ValueError("The latest release is missing the Windows download or its checksum.")
    work = Path(tempfile.mkdtemp(prefix="vise-studio-update-"))
    zip_path = work / zip_name
    sums_path = work / "SHA256SUMS.txt"
    try:
        _download_studio_file(sums_url, sums_path)
        expected = _sha256_for_download(sums_path.read_text(encoding="utf-8", errors="replace"), zip_name)
        if not expected:
            raise ValueError("The release checksum file does not list the Windows download.")
        _download_studio_file(zip_url, zip_path, progress=progress)
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        if digest != expected:
            raise ValueError("The downloaded update did not match the published checksum.")
        unpacked = work / "unpacked"
        unpacked.mkdir()
        _safe_extract_zip(zip_path, unpacked)
        exe_name = "VISE Mod Studio.exe"
        if (unpacked / exe_name).is_file() and (unpacked / "_internal").is_dir():
            return unpacked
        for child in unpacked.iterdir():
            if child.is_dir() and (child / exe_name).is_file() and (child / "_internal").is_dir():
                return child
        raise ValueError("The update package is missing VISE Mod Studio.exe or the _internal folder.")
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


def launch_studio_update_helper(staged_dir: Path) -> None:
    """Replace this app after it exits, then start the new version. config.json is left in place."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("The automatic update can install only the packaged Windows app.")
    dest = APP_DIR
    probe = dest / ".vise-update-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise RuntimeError("This folder cannot be updated. Move VISE Mod Studio to a folder you can write to.") from exc
    helper = Path(tempfile.gettempdir()) / f"vise-studio-update-{os.getpid()}.ps1"
    helper.write_text(
        "\n".join([
            "param([int]$AppPid, [string]$Source, [string]$Dest, [string]$ExeName)",
            "$ErrorActionPreference = 'Stop'",
            "$deadline = (Get-Date).AddSeconds(90)",
            "while ((Get-Process -Id $AppPid -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $deadline)) {",
            "  Start-Sleep -Milliseconds 250",
            "}",
            "Start-Sleep -Milliseconds 800",
            "$internal = Join-Path $Dest '_internal'",
            "$backup = Join-Path $Dest '_internal.update-old'",
            "$newInternal = Join-Path $Source '_internal'",
            "$newExe = Join-Path $Source $ExeName",
            "$destExe = Join-Path $Dest $ExeName",
            "try {",
            "  if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force }",
            "  if (Test-Path -LiteralPath $internal) { Rename-Item -LiteralPath $internal -NewName '_internal.update-old' }",
            "  Copy-Item -LiteralPath $newInternal -Destination $internal -Recurse -Force",
            "  Copy-Item -LiteralPath $newExe -Destination $destExe -Force",
            "  if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force }",
            "} catch {",
            "  if ((Test-Path -LiteralPath $backup) -and -not (Test-Path -LiteralPath $internal)) {",
            "    Rename-Item -LiteralPath $backup -NewName '_internal'",
            "  }",
            "  exit 1",
            "}",
            "$root = $Source",
            "while ($root -and -not ([IO.Path]::GetFileName($root).StartsWith('vise-studio-update-'))) {",
            "  $parent = Split-Path -Parent $root",
            "  if (-not $parent -or $parent -eq $root) { break }",
            "  $root = $parent",
            "}",
            "if ($root -and ([IO.Path]::GetFileName($root).StartsWith('vise-studio-update-'))) {",
            "  Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue",
            "}",
            "Start-Process -FilePath $destExe -WorkingDirectory $Dest",
            "",
        ]),
        encoding="utf-8",
    )
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
            "-File", str(helper),
            "-AppPid", str(os.getpid()),
            "-Source", str(staged_dir),
            "-Dest", str(dest),
            "-ExeName", "VISE Mod Studio.exe",
        ],
        close_fds=True,
        creationflags=flags,
    )


def version_sort_key(ver: str) -> tuple:
    """Natural sort key so v1.10.0 sorts after v1.9.0 and pre-releases sort before releases."""
    s = (ver or "").strip().lstrip("vV")
    core, _, pre = s.partition("-")
    nums = []
    for part in re.split(r"[.+]", core):
        nums.append(int(part) if part.isdigit() else -1)
    return (tuple(nums), 0 if pre else 1, pre.lower())


def read_luau_header_version(text: str) -> str:
    """Check the start of a .luau script for a version comment or VERSION value."""
    lines = text.splitlines()[:40]
    comment_lines = 0
    for raw in lines:
        line = raw.strip()
        if line.startswith("--"):
            comment_lines += 1
            m = re.search(r"@?version\s*[:=]\s*['\"]?v?(\d+\.\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?)", line, re.IGNORECASE)
            if m:
                return normalize_version(m.group(1))
            # Title comments such as "-- Nosee Ink 0.3.3: ..."
            if comment_lines <= 3:
                m = re.search(r"\b(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\b", line)
                if m:
                    return normalize_version(m.group(1))
            continue
        m = re.search(r"\bVERSION\s*=\s*['\"]v?(\d+\.\d+(?:\.\d+)*)['\"]", line)
        if m:
            return normalize_version(m.group(1))
    return ""


def _camel_words(stem: str) -> str:
    text = re.sub(r"^\d+[-_]", "", stem or "")
    text = text.replace("_", " ").replace("-", " ")
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.sub(r"\s+", " ", text).strip()


def read_embedded_mod_version(path: Path) -> str:
    """Read a version written next to the mod name inside an .asi or .dll."""
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    if size <= 0 or size > 16 * 1024 * 1024:
        return ""
    words = _camel_words(path.stem)
    parts = [re.escape(part) for part in words.split() if part]
    if not parts or len(words) < 4:
        return ""
    try:
        text = path.read_bytes().decode("latin1", errors="ignore")
    except OSError:
        return ""
    name_re = r"[\s_\-]*".join(parts)
    pattern = re.compile(
        name_re + r"(?:[\s\x00:_\-]*(?:version)?)[\s\x00:_\-vV]*(\d+\.\d+(?:\.\d+){0,2})",
        re.IGNORECASE,
    )
    found: list[str] = []
    for match in pattern.finditer(text):
        version = match.group(1)
        if version not in found:
            found.append(version)
    if len(found) == 1:
        return normalize_version(found[0])
    return ""


def _mod_file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def cache_entry_is_stale(entry: dict | None, path: Path, cache_mtime_ns: int = 0) -> bool:
    """True when a saved version belongs to a previous copy of this mod file."""
    if not isinstance(entry, dict):
        return False
    stamp = _mod_file_stamp(path)
    if stamp is None:
        return False
    size, mtime_ns = stamp
    if "file_size" in entry and "file_mtime_ns" in entry:
        try:
            return int(entry["file_size"]) != size or int(entry["file_mtime_ns"]) != mtime_ns
        except (TypeError, ValueError):
            return True
    return bool(cache_mtime_ns and mtime_ns > cache_mtime_ns)


def stamp_cache_entry(entry: dict, path: Path) -> None:
    stamp = _mod_file_stamp(path)
    if stamp is None:
        return
    entry["file_size"], entry["file_mtime_ns"] = stamp


def versions_cache_mtime_ns(runner_dir: Path) -> int:
    path = runner_dir / VERSIONS_FILE_NAME
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def find_installed_mod_path(runner_dir: Path, mod_name: str) -> Path | None:
    root = get_mod_root(runner_dir)
    folders = (
        root / "plugins",
        root / "mods",
        root / "scripts",
        root / "plugins" / ".disabled",
        root / "mods" / ".disabled",
        root / "scripts" / ".disabled",
    )
    for folder in folders:
        candidate = folder / mod_name
        if candidate.is_file():
            return candidate
    return None


def load_mod_versions_cache(runner_dir: Path) -> dict:
    path = runner_dir / VERSIONS_FILE_NAME
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_mod_versions_cache(runner_dir: Path, cache: dict) -> None:
    path = runner_dir / VERSIONS_FILE_NAME
    try:
        if cache:
            path.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
        elif path.is_file():
            path.unlink()
    except OSError:
        pass


def detect_mod_version(
    mod: dict,
    vise_ver: str = "",
    versions_cache: dict | None = None,
    cache_mtime_ns: int = 0,
) -> tuple[str, str]:
    """Return (version, source) for an installed mod using tiered detection."""
    key = mod["name"].lower()
    cache_entry = (versions_cache or {}).get(key)
    main_path: Path = mod["main"]
    stale_cache = cache_entry_is_stale(cache_entry if isinstance(cache_entry, dict) else None, main_path, cache_mtime_ns)
    if (
        not stale_cache
        and isinstance(cache_entry, dict)
        and cache_entry.get("source") == "manual"
        and cache_entry.get("version")
    ):
        return normalize_version(str(cache_entry["version"])), "manual"

    if mod.get("core") and vise_ver:
        return normalize_version(vise_ver), "vise-bundle.json"

    ext = main_path.suffix.lower()

    # 1. PE header for .asi / .dll
    if ext in {".asi", ".dll"}:
        pe_ver = read_pe_version(main_path)
        if pe_ver:
            return normalize_version(pe_ver), "PE header"

    # 2. Companion update/version metadata files
    companions: list[Path] = mod.get("companions", [])
    meta_files: list[Path] = []
    log_files: list[Path] = []
    for c in companions:
        if c.is_file():
            nl = c.name.lower()
            if nl.endswith("_update.txt") or nl in {"version.txt", "version.json", "manifest.json"}:
                meta_files.append(c)
            elif nl.endswith(".log"):
                log_files.append(c)
        elif c.is_dir():
            for child_name in ("version.json", "manifest.json", "version.txt"):
                cp = c / child_name
                if cp.is_file():
                    meta_files.append(cp)
            try:
                for child in sorted(c.iterdir(), key=lambda x: x.name.lower()):
                    if child.is_file() and child.suffix.lower() == ".log":
                        log_files.append(child)
            except OSError:
                pass

    for mf in meta_files:
        try:
            txt = mf.read_text(encoding="utf-8-sig", errors="replace")
            if mf.suffix.lower() == ".json":
                data = json.loads(txt)
                v = str(data.get("version") or data.get("mod_version") or "").strip()
                if v:
                    return normalize_version(v), mf.name
            elif mf.name.lower().endswith("_update.txt"):
                m = re.search(r"^\s*installed\s*=\s*([^\r\n#;]+)", txt, re.MULTILINE | re.IGNORECASE)
                if m:
                    return normalize_version(m.group(1)), mf.name
            else:
                first = txt.strip().splitlines()[0].strip() if txt.strip() else ""
                if first and re.match(r"^[vV]?\d+\.\d+", first):
                    return normalize_version(first), mf.name
        except Exception:
            pass

    # 3. Companion log startup lines
    stem_tokens = {mod["stem"].lower(), mod["stem"].lower().replace("_", "-"), mod["stem"].lower().replace("-", "_")}
    for lf in log_files:
        try:
            with open(lf, "r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(8192)
            for raw in head.splitlines()[:25]:
                low = raw.lower()
                # Skip game build / update-download lines
                if "code of build" in low or "game image" in low or "downloaded" in low:
                    continue
                if "version=" in low or "version:" in low or any(t in low for t in stem_tokens):
                    # Strip Windows/POSIX file paths so folder names like "Larp More Better v0.7.0" don't false-match
                    cleaned = re.sub(r"[A-Za-z]:\\[^\s\"']*", " ", raw)
                    cleaned = re.sub(r"\bloaded from\b.*$", " ", cleaned, flags=re.IGNORECASE)
                    m = _STRICT_LOG_VER_RE.search(cleaned)
                    if m:
                        return normalize_version(m.group(1)), lf.name
        except OSError:
            pass

    # 4. Luau script header comments
    if ext == ".luau":
        try:
            with open(main_path, "r", encoding="utf-8-sig", errors="replace") as fh:
                ver = read_luau_header_version(fh.read(4096))
            if ver:
                return ver, main_path.name
        except OSError:
            pass

    # 5. Version text stored beside the mod name inside the plugin
    if ext in {".asi", ".dll"}:
        embedded = read_embedded_mod_version(main_path)
        if embedded:
            return embedded, "mod file"

    # 6. Cached version from zip filename / install manifest, unless the file changed
    if not stale_cache and isinstance(cache_entry, dict) and cache_entry.get("version"):
        return normalize_version(str(cache_entry["version"])), str(cache_entry.get("source") or "cache")

    return "", ""


# ---------------------------------------------------------------------------
# Install manifests (tracks cross-folder files for clean uninstalls)
# ---------------------------------------------------------------------------

def _manifest_path(runner_dir: Path, mod_name: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", mod_name.lower())
    return runner_dir / MANIFEST_DIR_NAME / f"{safe}.json"


def save_install_manifest(
    runner_dir: Path,
    mod_name: str,
    rel_files: list[str],
    source_archive: str = "",
    version: str = "",
) -> None:
    mdir = runner_dir / MANIFEST_DIR_NAME
    try:
        mdir.mkdir(parents=True, exist_ok=True)
        uniq = sorted(dict.fromkeys(f.replace("\\", "/") for f in rel_files if f))
        data = {
            "name": mod_name,
            "installed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source_archive": source_archive,
            "version": version,
            "files": uniq,
        }
        _manifest_path(runner_dir, mod_name).write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def load_install_manifest(runner_dir: Path, mod_name: str) -> dict | None:
    mp = _manifest_path(runner_dir, mod_name)
    if not mp.is_file():
        return None
    try:
        data = json.loads(mp.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def delete_install_manifest(runner_dir: Path, mod_name: str) -> None:
    mp = _manifest_path(runner_dir, mod_name)
    try:
        if mp.is_file():
            mp.unlink()
    except OSError:
        pass


def get_other_manifest_files(runner_dir: Path, exclude_mod_name: str) -> set[Path]:
    """Return resolved file paths claimed by manifests other than exclude_mod_name."""
    claimed: set[Path] = set()
    mdir = runner_dir / MANIFEST_DIR_NAME
    if not mdir.is_dir():
        return claimed
    ex_file = _manifest_path(runner_dir, exclude_mod_name).name.lower()
    for mf in mdir.glob("*.json"):
        if mf.name.lower() == ex_file:
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8-sig"))
            for rel in data.get("files", []):
                claimed.add((runner_dir / rel).resolve())
        except Exception:
            pass
    return claimed


def resolve_manifest_extras(runner_dir: Path, mod_name: str, known_paths: set[Path]) -> list[Path]:
    """Return existing extra paths tracked in a mod's manifest (safely scoped inside runner_dir)."""
    data = load_install_manifest(runner_dir, mod_name)
    if not data:
        return []
    root_resolved = runner_dir.resolve()
    extras: list[Path] = []
    for rel in data.get("files", []):
        p = (runner_dir / rel)
        try:
            rp = p.resolve()
            rp.relative_to(root_resolved)
        except (OSError, ValueError):
            continue
        if rp in known_paths or not p.exists():
            continue
        if p.name.lower() in PROTECTED_ROOT_DLLS or p.name.lower() in CORE_PLUGINS:
            continue
        # Sibling mod binaries from the same archive are listed as their own mods
        if p.suffix.lower() in MOD_EXTS and p.parent.name.lower() in MOD_FOLDER_NAMES:
            continue
        extras.append(p)
        known_paths.add(rp)
    return extras


def create_mods_snapshot(lmb_dir: Path, label: str, full_bin: bool = False) -> tuple[Path, str, int]:
    """Create a Mods + Configs (or Full bin\\) snapshot and return (bucket, mode, total_bytes)."""
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", label)[:40] or "snapshot"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bucket = lmb_dir / ".config-snapshots" / f"{stamp}_{safe}"
    bucket.mkdir(parents=True, exist_ok=True)

    bin_dir = get_mod_root(lmb_dir)
    items = []
    skip_state = shutil.ignore_patterns(".config-snapshots", ".mod-trash")

    def copy_item(src: Path, stored: str):
        if not src.exists():
            return
        dst = bucket / stored
        if src.is_dir():
            shutil.copytree(str(src), str(dst), dirs_exist_ok=True, ignore=skip_state)
            items.append({"stored": stored, "original": str(src), "is_dir": True})
        else:
            shutil.copy2(str(src), str(dst))
            items.append({"stored": stored, "original": str(src), "is_dir": False})

    try:
        if full_bin:
            copy_item(bin_dir, "bin" if bin_dir != lmb_dir else "root")
            copy_item(lmb_dir / "lmb.toml", "lmb.toml")
            mode = "Full bin\\" if bin_dir != lmb_dir else "Full runner"
        else:
            copy_item(bin_dir / "plugins", "plugins")
            copy_item(bin_dir / "mods", "mods")
            copy_item(bin_dir / "scripts", "scripts")
            copy_item(bin_dir / "vise.ini", "vise.ini")
            copy_item(bin_dir / "ViceHook.ini", "ViceHook.ini")
            copy_item(lmb_dir / "lmb.toml", "lmb.toml")
            copy_item(lmb_dir / MANIFEST_DIR_NAME, MANIFEST_DIR_NAME)
            copy_item(lmb_dir / VERSIONS_FILE_NAME, VERSIONS_FILE_NAME)
            copy_item(lmb_dir / PROFILES_FILE_NAME, PROFILES_FILE_NAME)
            mode = "Mods + Configs"
    except Exception:
        shutil.rmtree(bucket, ignore_errors=True)
        raise

    total_bytes = path_size(bucket)
    (bucket / "_meta.json").write_text(json.dumps({
        "label": label,
        "mode": mode,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "size_bytes": total_bytes,
        "items": items,
    }, indent=2), encoding="utf-8")
    return bucket, mode, total_bytes


def backup_usage(runner_dir: Path) -> dict:
    """Count and size of saved snapshots and Backup Trash entries for a runner."""
    usage = {"snap_count": 0, "snap_bytes": 0, "trash_count": 0, "trash_bytes": 0}
    for folder, prefix in ((runner_dir / ".config-snapshots", "snap"), (runner_dir / ".mod-trash", "trash")):
        if not folder.is_dir():
            continue
        try:
            entries = [e for e in folder.iterdir() if e.is_dir() and (e / "_meta.json").is_file()]
        except OSError:
            continue
        for entry in entries:
            size = None
            if prefix == "snap":
                try:
                    size = json.loads((entry / "_meta.json").read_text(encoding="utf-8-sig")).get("size_bytes")
                except Exception:
                    size = None
            usage[f"{prefix}_count"] += 1
            usage[f"{prefix}_bytes"] += size if isinstance(size, int) else path_size(entry)
    return usage


def read_game_dir_from_toml(lmb_dir: Path) -> Path | None:
    toml_path = lmb_dir / "lmb.toml"
    if toml_path.is_file():
        try:
            text = toml_path.read_text(encoding="utf-8-sig", errors="replace")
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

    def prefixes(name: str, candidates: set[str]) -> bool:
        return any(name.startswith(s + sep) for s in candidates for sep in (".", "_", "-"))

    # Longer sibling mod names win, so home.asi does not claim home-makeup.ini
    longer_siblings: set[str] = set()
    for entry in entries:
        if entry.suffix.lower() in MOD_EXTS and entry != main_file:
            sib = entry.stem.lower()
            if sib not in stems and prefixes(sib, stems):
                longer_siblings |= {sib, sib.replace("_", "-"), sib.replace("-", "_")}

    for entry in entries:
        if entry == main_file or entry.name.startswith("."):
            continue
        lname = entry.name.lower()
        estem = entry.stem.lower()
        if entry.is_dir():
            if lname in stems:
                companions.append(entry)
        else:
            if entry.suffix.lower() in MOD_EXTS:
                continue
            matched = estem in stems or prefixes(lname, stems)
            if matched and longer_siblings and (estem in longer_siblings or prefixes(lname, longer_siblings)):
                continue
            if matched:
                companions.append(entry)
    return sorted(companions, key=lambda p: p.name.lower())


def find_configs_for_mod(mod: dict) -> list[Path]:
    """Locate editable .ini / .toml / .json config files belonging to a mod."""
    exts = {".ini", ".toml", ".json"}
    skip_suffixes = ("_state.json", "-state.json", "state.json")
    configs: list[Path] = []
    for c in mod.get("companions", []):
        if c.is_file() and c.suffix.lower() in exts:
            if not c.name.lower().endswith(skip_suffixes):
                configs.append(c)
        elif c.is_dir():
            try:
                children = sorted(c.iterdir(), key=lambda x: x.name.lower())
            except OSError:
                continue
            for child in children:
                if child.is_file() and child.suffix.lower() in exts:
                    if not child.name.lower().endswith(skip_suffixes):
                        configs.append(child)
    # Sort preferred config names first
    pref = {"settings.ini": 0, "native-bindings.ini": 1, "native-input.ini": 2, "bindings.ini": 3}
    configs.sort(key=lambda p: (pref.get(p.name.lower(), 10), p.name.lower()))
    return configs


def scan_mods(lmb_dir: Path) -> list[dict]:
    bin_dir = get_mod_root(lmb_dir)
    vise_ver = read_vise_version(lmb_dir)
    versions_cache = load_mod_versions_cache(lmb_dir)
    cache_mtime_ns = versions_cache_mtime_ns(lmb_dir)
    mods: list[dict] = []

    def add_group(folder: Path, ext: str, kind: str, disabled_folder: Path, skip_core: set[str] | None = None):
        if folder.is_dir():
            for f in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
                if f.is_file() and f.suffix.lower() == ext:
                    comps = find_companions(f, folder)
                    known = {f.resolve()} | {c.resolve() for c in comps}
                    manifest_extras = resolve_manifest_extras(lmb_dir, f.name, known)
                    total = path_size(f) + sum(path_size(c) for c in comps) + sum(path_size(e) for e in manifest_extras)
                    m = {
                        "name": f.name,
                        "stem": f.stem,
                        "kind": kind,
                        "status": "Enabled",
                        "core": bool(skip_core and f.name.lower() in skip_core),
                        "main": f,
                        "companions": comps,
                        "manifest_extras": manifest_extras,
                        "base_dir": folder,
                        "disabled_dir": disabled_folder,
                        "size": total,
                    }
                    ver, ver_src = detect_mod_version(m, vise_ver, versions_cache, cache_mtime_ns)
                    m["version"] = ver
                    m["version_source"] = ver_src
                    ce = versions_cache.get(f.name.lower())
                    m["display_name"] = str(ce.get("display_name") or "").strip() if isinstance(ce, dict) else ""
                    m["url"] = str(ce.get("url") or "").strip() if isinstance(ce, dict) else ""
                    try:
                        ts = f.stat().st_mtime
                    except OSError:
                        ts = 0.0
                    m["installed_ts"] = ts
                    m["installed_date"] = datetime.fromtimestamp(ts).strftime("%m-%d-%Y") if ts else "—"
                    mods.append(m)
        if disabled_folder.is_dir():
            for f in sorted(disabled_folder.iterdir(), key=lambda x: x.name.lower()):
                if f.is_file() and f.suffix.lower() == ext:
                    comps = find_companions(f, disabled_folder)
                    # Shared config folders belong to the enabled copy when one exists
                    if not (folder / f.name).is_file():
                        comps += find_companions(f, folder)
                    known = {f.resolve()} | {c.resolve() for c in comps}
                    manifest_extras = resolve_manifest_extras(lmb_dir, f.name, known)
                    total = path_size(f) + sum(path_size(c) for c in comps) + sum(path_size(e) for e in manifest_extras)
                    m = {
                        "name": f.name,
                        "stem": f.stem,
                        "kind": kind,
                        "status": "Disabled",
                        "core": bool(skip_core and f.name.lower() in skip_core),
                        "main": f,
                        "companions": comps,
                        "manifest_extras": manifest_extras,
                        "base_dir": folder,
                        "disabled_dir": disabled_folder,
                        "size": total,
                    }
                    ver, ver_src = detect_mod_version(m, vise_ver, versions_cache, cache_mtime_ns)
                    m["version"] = ver
                    m["version_source"] = ver_src
                    ce = versions_cache.get(f.name.lower())
                    m["display_name"] = str(ce.get("display_name") or "").strip() if isinstance(ce, dict) else ""
                    m["url"] = str(ce.get("url") or "").strip() if isinstance(ce, dict) else ""
                    try:
                        ts = f.stat().st_mtime
                    except OSError:
                        ts = 0.0
                    m["installed_ts"] = ts
                    m["installed_date"] = datetime.fromtimestamp(ts).strftime("%m-%d-%Y") if ts else "—"
                    mods.append(m)

    add_group(bin_dir / "plugins", ".asi", "Plugin (.asi)", bin_dir / "plugins" / ".disabled", CORE_PLUGINS)
    add_group(bin_dir / "mods", ".dll", "Native (.dll)", bin_dir / "mods" / ".disabled")
    add_group(bin_dir / "scripts", ".luau", "Script (.luau)", bin_dir / "scripts" / ".disabled")
    reconcile_mod_version_cache(lmb_dir, mods, versions_cache, cache_mtime_ns)
    return mods


def _highest_version(versions: list[str]) -> str:
    best = ""
    best_key = None
    for version in versions:
        key = mod_version_key(version)
        if key is None:
            continue
        if best_key is None or key > best_key:
            best_key = key
            best = version
    return best


def reconcile_mod_version_cache(
    runner_dir: Path,
    mods: list[dict],
    versions_cache: dict,
    cache_mtime_ns: int,
) -> None:
    """Refresh saved versions after a mod file changes, and keep shared mod pages in sync."""
    dirty = False
    for mod in mods:
        key = str(mod.get("name") or "").lower()
        if not key:
            continue
        entry = dict(versions_cache.get(key)) if isinstance(versions_cache.get(key), dict) else {}
        path = mod.get("main")
        if not isinstance(path, Path):
            continue
        stale = cache_entry_is_stale(entry or None, path, cache_mtime_ns)
        detected = str(mod.get("version") or "").strip()
        source = str(mod.get("version_source") or "").strip()
        if stale:
            if detected:
                entry["version"] = normalize_version(detected)
                entry["source"] = source or "mod file"
            else:
                entry.pop("version", None)
                entry.pop("source", None)
            stamp_cache_entry(entry, path)
            if entry:
                versions_cache[key] = entry
            elif key in versions_cache:
                versions_cache.pop(key, None)
            dirty = True
        elif entry and ("file_size" not in entry or "file_mtime_ns" not in entry):
            stamp_cache_entry(entry, path)
            versions_cache[key] = entry
            dirty = True

    groups: dict[str, list[dict]] = {}
    for mod in mods:
        url = str(mod.get("url") or "").strip().lower()
        if url:
            groups.setdefault(url, []).append(mod)
    for group in groups.values():
        best = _highest_version([str(mod.get("version") or "") for mod in group])
        best_key = mod_version_key(best)
        if not best or best_key is None:
            continue
        for mod in group:
            current_key = mod_version_key(str(mod.get("version") or ""))
            if current_key is not None and current_key >= best_key:
                continue
            if current_key is None and mod.get("version"):
                continue
            source = str(mod.get("version_source") or "")
            if source in {"PE header", "mod file"} or source.endswith((".luau", ".log", ".txt", ".json")):
                continue
            mod["version"] = normalize_version(best)
            mod["version_source"] = "mod page"
            key = str(mod.get("name") or "").lower()
            entry = dict(versions_cache.get(key)) if isinstance(versions_cache.get(key), dict) else {}
            entry["version"] = mod["version"]
            if entry.get("source") != "manual":
                entry["source"] = "mod page"
            path = mod.get("main")
            if isinstance(path, Path):
                stamp_cache_entry(entry, path)
            versions_cache[key] = entry
            dirty = True

    if dirty:
        save_mod_versions_cache(runner_dir, versions_cache)


def canonical_mod_key(filename: str) -> tuple[str, str]:
    """Normalize a mod filename to (ext, base_stem) so versioned copies match.

    Examples:
      home-makeup.asi        -> ('.asi', 'home-makeup')
      home-makeup-1.3.0.asi  -> ('.asi', 'home-makeup')
      My_Mod_v2.1-beta.asi   -> ('.asi', 'my-mod')
      Foo (1).asi            -> ('.asi', 'foo')
    """
    p = Path(filename)
    ext = p.suffix.lower()
    stem = p.stem.lower().strip()
    # Strip trailing browser/OS copy markers like " (1)" or " - copy"
    stem = re.sub(r"(?:\s*-\s*copy|\s*\(\d+\))+\s*$", "", stem, flags=re.IGNORECASE)
    # Strip trailing version tokens like "-1.3.0", "_v1.2.3-rc.1", " v2", "-0.14.0-alpha"
    prev = None
    while prev != stem:
        prev = stem
        stem = re.sub(
            r"[\s_\-]+v\d+(?:\.\d+){0,3}(?:[-+][0-9a-z][0-9a-z.-]*)?$",
            "",
            stem,
            flags=re.IGNORECASE,
        )
        stem = re.sub(
            r"[\s_\-]+\d+\.\d+(?:\.\d+){0,2}(?:[-+][0-9a-z][0-9a-z.-]*)?$",
            "",
            stem,
            flags=re.IGNORECASE,
        )
    # Strip separators so MyMod, My_Mod, and My-Mod all match
    stem = re.sub(r"[\s_\-]+", "", stem)
    return ext, stem or p.stem.lower()


def _quick_sha256(path: Path) -> str:
    return _cached_file_value(path, "sha256", _compute_sha256)


def _compute_sha256(path: Path, size: int) -> str:
    try:
        if size > 64 * 1024 * 1024:
            return ""
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _order_keep_first(items: list[dict]) -> list[dict]:
    """Put the copy to keep first: highest version when every copy has one, else newest file."""
    def mtime(m: dict) -> float:
        try:
            return m["main"].stat().st_mtime
        except OSError:
            return 0

    vers = {id(m): m.get("version") or extract_version_from_name(m["name"]) for m in items}
    if all(vers.values()):
        return sorted(items, key=lambda m: (version_sort_key(vers[id(m)]), mtime(m)), reverse=True)
    return sorted(items, key=mtime, reverse=True)


def scan_duplicate_mods(mods: list[dict]) -> list[dict]:
    """Detect enabled mods that share the same normalized name or identical SHA-256 hash."""
    enabled = [m for m in mods if m.get("status") == "Enabled" and not m.get("misplaced")]
    groups: list[dict] = []
    seen_pairs: set[frozenset[Path]] = set()

    # 1. Group by canonical (ext, base_stem)
    by_key: dict[tuple[str, str], list[dict]] = {}
    for m in enabled:
        k = canonical_mod_key(m["name"])
        by_key.setdefault(k, []).append(m)

    for k, items in by_key.items():
        if len(items) >= 2:
            paths = frozenset(i["main"].resolve() for i in items)
            seen_pairs.add(paths)
            groups.append({
                "key": f"{k[1]}{k[0]}",
                "reason": "Same mod name (versioned or copy)",
                "mods": _order_keep_first(items),
            })

    # 2. Group by exact SHA-256 among enabled files (catches renamed identical copies)
    by_hash: dict[str, list[dict]] = {}
    for m in enabled:
        digest = _quick_sha256(m["main"])
        if digest:
            by_hash.setdefault(digest, []).append(m)

    for digest, items in by_hash.items():
        if len(items) >= 2:
            paths = frozenset(i["main"].resolve() for i in items)
            if paths in seen_pairs:
                continue
            groups.append({
                "key": digest[:8],
                "reason": "Identical file contents (SHA-256)",
                "mods": _order_keep_first(items),
            })

    return groups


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


def run_health_checks(
    lmb_dir: Path,
    mods: list[dict] | None = None,
    misplaced: list[tuple[Path, Path]] | None = None,
    duplicates: list[dict] | None = None,
) -> list[dict]:
    """Run conflict & health checks modeled after vise-manage doctor.

    Pass already-scanned mods / misplaced / duplicates to skip rescanning the folders.
    """
    bin_dir = get_mod_root(lmb_dir)
    results: list[dict] = []

    # 1. Core VISE files (case-insensitive check, actual relative prefix)
    root_prefix = f"{bin_dir.relative_to(lmb_dir)}\\" if bin_dir != lmb_dir else ""
    existing_lower = {}
    if bin_dir.is_dir():
        try:
            for item in bin_dir.iterdir():
                if item.is_file():
                    existing_lower[item.name.lower()] = item.name
        except OSError:
            pass
    for fname in ("xinput1_4.dll", "vise_core.dll", "ViceHook.dll"):
        actual = existing_lower.get(fname.lower())
        if actual:
            results.append({"level": "OK", "msg": f"Core VISE file present: {root_prefix}{actual}"})
        else:
            results.append({"level": "ERR", "msg": f"Missing core VISE file: {root_prefix}{fname}"})

    # 2. Core VISE plugins
    for cname in sorted(CORE_PLUGINS):
        if (bin_dir / "plugins" / cname).is_file():
            results.append({"level": "OK", "msg": f"Core plugin active: {cname}"})
        else:
            results.append({"level": "WARN", "msg": f"Core plugin not active in {root_prefix}plugins\\: {cname}"})

    # 3. native_input.dll vs vise-mnk.asi conflict
    native_input_on = (bin_dir / "mods" / "native_input.dll").is_file()
    vise_mnk_on = (bin_dir / "plugins" / "vise-mnk.asi").is_file()
    phone_only = False
    ni_ini = bin_dir / "mods" / "native-input" / "native-input.ini"
    if ni_ini.is_file():
        try:
            txt = ni_ini.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            txt = ""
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
        try:
            ktxt = k_ini.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            ktxt = ""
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
    if misplaced is None:
        misplaced = scan_misplaced_files(lmb_dir)
    if misplaced:
        for src, dst_dir in misplaced:
            results.append({
                "level": "WARN",
                "msg": f"Misplaced: {src.relative_to(lmb_dir)} -> should be in {dst_dir.relative_to(lmb_dir)}\\",
            })
    else:
        results.append({"level": "OK", "msg": "No misplaced .asi / .dll / .luau files found"})

    # 7. Duplicate enabled mods (versioned copies, browser copies, or identical binaries)
    if duplicates is None:
        duplicates = scan_duplicate_mods(mods if mods is not None else scan_mods(lmb_dir))
    dups = duplicates
    if dups:
        for g in dups:
            names = ", ".join(m["name"] for m in g["mods"])
            results.append({
                "level": "ERR",
                "msg": f"Duplicate enabled mod: {names} ({g['reason']}) — disable or remove the older copy",
            })
    else:
        results.append({"level": "OK", "msg": "No duplicate enabled mods found"})

    return results


def _archive_junk_dir(segment: str) -> bool:
    name = (segment or "").lower()
    if name in ARCHIVE_JUNK_DIRS:
        return True
    return "license" in name or "licence" in name


def _is_archive_doc(filename: str) -> bool:
    """True for readmes, licenses, and similar docs, including names like 'READ ME FIRST.txt'."""
    name = Path(filename).name
    ext = Path(name).suffix.lower()
    if ext == ".md":
        return True
    if ext not in ARCHIVE_DOC_EXTS and ext != "":
        return False
    if ARCHIVE_DOC_RE.search(name):
        return True
    key = re.sub(r"[^a-z0-9]+", "", Path(name).stem.lower())
    return bool(key and ARCHIVE_DOC_STEM_RE.match(key))


def _plan_entries_install(
    entries: list[tuple[str | Path, list[str]]],
    lmb_dir: Path,
    skipped: list[str] | None = None,
) -> list[tuple[str | Path, Path]]:
    """Shared layout planner for ZIP archives and dropped folders."""
    bin_dir = get_mod_root(lmb_dir)
    bin_resolved = bin_dir.resolve()
    plan: list[tuple[str | Path, Path]] = []
    if not entries:
        return plan

    # Strip single top-level wrapper folder unless it IS plugins/mods/scripts/bin
    first_dirs = {parts[0].lower() for _, parts in entries if len(parts) > 1}
    all_under_one = len(first_dirs) == 1 and all(len(parts) > 1 for _, parts in entries)
    if all_under_one and next(iter(first_dirs)) not in {"plugins", "mods", "scripts", "bin"}:
        entries = [(raw, parts[1:]) for raw, parts in entries]

    # If the archive/folder contains a structured bin/{plugins,mods,scripts}/ layout,
    # install ONLY the contents of bin/ and skip root-level installers/docs/extra folders.
    has_bin_layout = any(
        parts[0].lower() == "bin" and len(parts) >= 3 and parts[1].lower() in {"plugins", "mods", "scripts"}
        for _, parts in entries
    )
    if has_bin_layout:
        kept: list[tuple[str | Path, list[str]]] = []
        for raw, parts in entries:
            if parts[0].lower() == "bin" and len(parts) > 1:
                kept.append((raw, parts[1:]))
            elif skipped is not None:
                skipped.append("/".join(parts))
        entries = kept
    elif all(parts[0].lower() == "bin" and len(parts) > 1 for _, parts in entries):
        entries = [(raw, parts[1:]) for raw, parts in entries]

    has_structured_layout = any(
        parts[0].lower() in {"plugins", "mods", "scripts"} and len(parts) >= 2
        for _, parts in entries
    )

    # Packages that ship their own setup .exe and have no standard layout and
    # no loose top-level mod binary are built by that setup program (often
    # against the game files) -- refuse to dump their payload into plugins/.
    _setup_exes = [
        "/".join(parts)
        for _, parts in entries
        if Path(parts[-1]).suffix.lower() == ".exe" and ARCHIVE_SETUP_EXE_RE.search(parts[-1])
    ]
    _has_top_binary = any(
        Path(parts[-1]).suffix.lower() in MOD_EXTS for _, parts in entries if len(parts) == 1
    )
    if _setup_exes and not has_bin_layout and not has_structured_layout and not _has_top_binary:
        raise SetupExeRequiredError(_setup_exes[0])

    # Detect dominant single binary type for loose companion files
    top_exts = {Path(parts[-1]).suffix.lower() for _, parts in entries if len(parts) == 1}
    default_dir = bin_dir / "plugins"
    if ".dll" in top_exts and ".asi" not in top_exts:
        default_dir = bin_dir / "mods"
    elif ".luau" in top_exts and ".asi" not in top_exts and ".dll" not in top_exts:
        default_dir = bin_dir / "scripts"

    has_mod_payload = any(Path(parts[-1]).suffix.lower() in MOD_EXTS for _, parts in entries)

    # Same-stem companions (e.g. helper.json next to helper.dll) follow their binary's folder
    stem_dirs: dict[str, Path] = {}
    mod_stems: set[str] = set()
    for _, parts in entries:
        binary_ext = Path(parts[-1]).suffix.lower()
        if binary_ext not in MOD_EXTS:
            continue
        stem = Path(parts[-1]).stem.lower()
        mod_stems.add(stem)
        mod_stems.add(stem.replace("_", "-"))
        mod_stems.add(stem.replace("-", "_"))
        if len(parts) != 1:
            continue
        binary_dir = {".asi": bin_dir / "plugins", ".dll": bin_dir / "mods", ".luau": bin_dir / "scripts"}.get(binary_ext)
        if binary_dir is not None:
            stem_dirs.setdefault(stem, binary_dir)

    def _is_mod_companion_name(fname: str) -> bool:
        stem = Path(fname).stem.lower()
        for mod_stem in mod_stems:
            if stem == mod_stem or stem.startswith(mod_stem + "_") or stem.startswith(mod_stem + "-") or stem.startswith(mod_stem + "."):
                return True
        return False

    for raw, parts in entries:
        p0 = parts[0].lower()
        fname = parts[-1]
        ext = Path(fname).suffix.lower()
        rel_disp = "/".join(parts)

        # Skip non-mod folders (installer/, source/, docs/, about/, licenses/, etc.)
        if any(_archive_junk_dir(seg) for seg in parts[:-1]):
            if skipped is not None:
                skipped.append(rel_disp)
            continue

        # Skip installer scripts & setup executables
        if ext in ARCHIVE_INSTALLER_EXTS or (ext == ".exe" and ARCHIVE_INSTALLER_EXE_RE.search(fname)):
            if skipped is not None:
                skipped.append(rel_disp)
            continue

        # Skip license, readme, changelog, third-party, and checksum files.
        # "READ ME FIRST.txt" counts as a readme even though the words are spaced.
        if _is_archive_doc(fname):
            if skipped is not None:
                skipped.append(rel_disp)
            continue

        # Loose text notes at the archive root are docs unless they belong to a mod file.
        # Nested data files, such as files/data/*.txt, are kept.
        if (
            ext in {".txt", ".rtf", ".html", ".pdf"}
            and len(parts) == 1
            and not _is_mod_companion_name(fname)
        ):
            if skipped is not None:
                skipped.append(rel_disp)
            continue

        if p0 in {"plugins", "mods", "scripts"} and len(parts) >= 2:
            dst = bin_dir.joinpath(*parts)
        elif len(parts) == 1 and ext == ".asi":
            dst = bin_dir / "plugins" / fname
        elif len(parts) == 1 and ext == ".dll":
            dst = bin_dir / "mods" / fname
        elif len(parts) == 1 and ext == ".luau":
            dst = bin_dir / "scripts" / fname
        elif has_structured_layout:
            # Structured mod archive/folder: ignore stray files/folders outside plugins/mods/scripts
            if skipped is not None:
                skipped.append(rel_disp)
            continue
        elif len(parts) == 1 and Path(fname).stem.lower() in stem_dirs:
            dst = stem_dirs[Path(fname).stem.lower()] / fname
        elif not has_mod_payload and len(parts) == 1:
            if skipped is not None:
                skipped.append(rel_disp)
            continue
        else:
            dst = default_dir.joinpath(*parts)

        try:
            if not dst.resolve().is_relative_to(bin_resolved):
                continue
        except OSError:
            continue
        plan.append((raw, dst))

    return plan


def plan_zip_install(zip_path: Path, lmb_dir: Path, skipped: list[str] | None = None) -> list[tuple[str, Path]]:
    """Compute (archive_member_name, destination_path) pairs for installing a mod zip.

    Loose top-level docs (README, LICENSE, *.md) are left out and reported via `skipped`.
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [zi for zi in zf.infolist() if not zi.is_dir()]
        if not infos:
            return []

        entries: list[tuple[str | Path, list[str]]] = []
        for zi in infos:
            norm = zi.filename.replace("\\", "/").lstrip("/")
            parts = [p for p in norm.split("/") if p and p != "."]
            # ":" would let joinpath jump to another drive (e.g. "C:/Windows/...")
            if not parts or any(p == ".." or ":" in p for p in parts):
                continue
            entries.append((zi.filename, parts))

    return _plan_entries_install(entries, lmb_dir, skipped)  # type: ignore[return-value]


def plan_folder_install(folder_path: Path, lmb_dir: Path, skipped: list[str] | None = None) -> list[tuple[Path, Path]]:
    """Compute (source_file_path, destination_path) pairs for installing a dropped mod folder."""
    entries: list[tuple[str | Path, list[str]]] = []
    prefix = [folder_path.name] if folder_path.name.lower() in {"plugins", "mods", "scripts", "bin"} else []
    for item in sorted(folder_path.rglob("*"), key=lambda p: str(p).lower()):
        if not item.is_file():
            continue
        try:
            rel_parts = list(item.relative_to(folder_path).parts)
        except ValueError:
            continue
        if not rel_parts or any(p == ".." or ":" in p for p in rel_parts):
            continue
        entries.append((item, prefix + rel_parts))
    return _plan_entries_install(entries, lmb_dir, skipped)  # type: ignore[return-value]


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
# Running game detection + Explorer drag & drop (Win32 via ctypes, stdlib only)
# ---------------------------------------------------------------------------

_WIN32: dict = {}


def _win32():
    """Lazily bind the Win32 functions used for process listing and file drops."""
    if _WIN32 or os.name != "nt":
        return _WIN32
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    psapi.EnumProcesses.restype = wintypes.BOOL
    psapi.EnumProcesses.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))

    lresult = ctypes.c_ssize_t
    wndproc = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.CallWindowProcW.restype = lresult
    user32.CallWindowProcW.argtypes = (ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    set_long.restype = ctypes.c_void_p
    set_long.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_void_p)
    shell32.DragAcceptFiles.argtypes = (wintypes.HWND, wintypes.BOOL)
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragQueryFileW.argtypes = (wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT)
    shell32.DragFinish.argtypes = (wintypes.HANDLE,)

    _WIN32.update(ctypes=ctypes, wintypes=wintypes, k32=k32, psapi=psapi, user32=user32,
                  shell32=shell32, wndproc=wndproc, set_long=set_long)
    return _WIN32


def list_running_images() -> list[str]:
    """Full image paths of running processes this user can query (empty if unavailable)."""
    w = _win32()
    if not w:
        return []
    ctypes, wintypes = w["ctypes"], w["wintypes"]
    try:
        count = 1024
        while True:
            pids = (wintypes.DWORD * count)()
            needed = wintypes.DWORD()
            if not w["psapi"].EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
                return []
            if needed.value < ctypes.sizeof(pids):
                break
            count *= 2
        own = os.getpid()
        buf = ctypes.create_unicode_buffer(32768)
        images: list[str] = []
        for pid in pids[: needed.value // ctypes.sizeof(wintypes.DWORD)]:
            if not pid or pid == own:
                continue
            handle = w["k32"].OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                continue
            try:
                size = wintypes.DWORD(len(buf))
                if w["k32"].QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    images.append(buf.value)
            finally:
                w["k32"].CloseHandle(handle)
        return images
    except Exception:
        return []


def find_running_game_processes(runner_dir: Path) -> list[Path]:
    """Running executables located inside the runner folder or its game folder."""
    roots = [runner_dir]
    game_dir = read_game_dir_from_toml(runner_dir)
    if game_dir:
        roots.append(game_dir)
    prefixes: list[str] = []
    for r in roots:
        try:
            prefixes.append(os.path.normcase(str(r.resolve())).rstrip("\\/") + os.sep)
        except OSError:
            pass
    own_exe = os.path.normcase(sys.executable)
    hits: list[Path] = []
    for img in list_running_images():
        norm = os.path.normcase(img)
        if norm != own_exe and any(norm.startswith(p) for p in prefixes):
            hits.append(Path(img))
    return hits


def is_launcher_process(path: Path) -> bool:
    name = path.name.lower()
    return "launcher" in name or name.startswith("unins")


def enable_file_drop(widget: tk.Misc, callback) -> bool:
    """Accept files dragged from Explorer onto a Tk window; callback receives a list of paths."""
    w = _win32()
    if not w:
        return False
    ctypes = w["ctypes"]
    user32, shell32 = w["user32"], w["shell32"]
    wm_dropfiles = 0x0233
    try:
        hwnd = widget.winfo_id()
        # Allow drops from a non-elevated Explorer when the app runs as admin
        change_filter = getattr(user32, "ChangeWindowMessageFilterEx", None)
        if change_filter:
            for msg in (wm_dropfiles, 0x004A, 0x0049):
                change_filter(hwnd, msg, 1, None)

        prev_proc = None
        pending: list[list[str]] = []

        def proc(h, msg, wparam, lparam):
            if msg == wm_dropfiles:
                try:
                    paths = []
                    for i in range(shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)):
                        length = shell32.DragQueryFileW(wparam, i, None, 0)
                        buf = ctypes.create_unicode_buffer(length + 1)
                        shell32.DragQueryFileW(wparam, i, buf, length + 1)
                        paths.append(buf.value)
                finally:
                    shell32.DragFinish(wparam)
                # Calling any tkinter API here crashes the interpreter (Tcl is mid-dispatch)
                pending.append(paths)
                return 0
            return user32.CallWindowProcW(prev_proc, h, msg, wparam, lparam)

        def pump():
            while pending:
                callback(pending.pop(0))
            widget.after(150, pump)

        new_proc = w["wndproc"](proc)
        prev_proc = w["set_long"](hwnd, -4, ctypes.cast(new_proc, ctypes.c_void_p))  # GWLP_WNDPROC
        if not prev_proc:
            return False
        widget._file_drop_proc = new_proc  # keep the callback alive
        shell32.DragAcceptFiles(hwnd, True)
        widget.after(150, pump)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Mod profiles (named sets of enabled / disabled mods, stored per runner)
# ---------------------------------------------------------------------------

def mod_profile_key(m: dict) -> str:
    return f"{m['base_dir'].name}/{m['name']}".lower()


def load_profiles(runner_dir: Path) -> dict:
    path = runner_dir / PROFILES_FILE_NAME
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return {k: v for k, v in data.items() if isinstance(v, dict)}
        except Exception:
            pass
    return {}


def save_profiles(runner_dir: Path, profiles: dict) -> None:
    path = runner_dir / PROFILES_FILE_NAME
    if profiles:
        path.write_text(json.dumps(profiles, indent=2, sort_keys=True), encoding="utf-8")
    elif path.is_file():
        path.unlink()


def build_profile(mods: list[dict]) -> dict:
    states: dict[str, bool] = {}
    for m in mods:
        if m.get("misplaced"):
            continue
        key = mod_profile_key(m)
        states[key] = states.get(key, False) or m["status"] == "Enabled"
    return {"saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "mods": states}


def plan_profile_apply(mods: list[dict], profile: dict) -> tuple[list[dict], list[dict], list[str]]:
    """Return (mods_to_enable, mods_to_disable, missing_keys). Mods not in the profile are left alone."""
    by_key: dict[str, list[dict]] = {}
    for m in mods:
        if not m.get("misplaced"):
            by_key.setdefault(mod_profile_key(m), []).append(m)
    enable: list[dict] = []
    disable: list[dict] = []
    missing: list[str] = []
    for key, want_on in sorted(profile.get("mods", {}).items()):
        copies = by_key.get(key)
        if not copies:
            if want_on:
                missing.append(key)
            continue
        is_on = any(c["status"] == "Enabled" for c in copies)
        if want_on and not is_on:
            enable.append(copies[0])
        elif not want_on and is_on:
            disable.extend(c for c in copies if c["status"] == "Enabled")
    return enable, disable, missing


def move_mod_file(m: dict, enable: bool) -> str:
    """Move a mod's main file between its folder and .disabled\\; returns an error message or ''."""
    if m.get("misplaced"):
        dst_dir, where = m["target_dir"], "in the target folder"
    elif enable:
        dst_dir, where = m["base_dir"], "enabled"
    else:
        dst_dir, where = m["disabled_dir"], "disabled"
    dst = dst_dir / m["main"].name
    # shutil.move silently overwrites on Windows, which would destroy the other copy
    if dst.exists():
        return f"{m['name']}: a copy with the same name is already {where} — remove one first"
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(m["main"]), str(dst))
    except Exception as exc:
        return f"{m['name']}: {exc}"
    return ""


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
        text = path.read_text(encoding="utf-8-sig", errors="replace")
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


_GENERIC_KEYBIND_RE = re.compile(
    r"(?<![a-zA-Z0-9])(?:key|keys|hotkey|bind|binding|keybind|mouse[1-5]?|wheelup|wheeldown|"
    r"space|shift|ctrl|control|alt|input_[a-z0-9_]+|f(?:[1-9]|1[0-2]))(?![a-zA-Z0-9])",
    re.IGNORECASE,
)


def parse_binding_file(path: Path, kind: str) -> list[dict]:
    """Parse any supported binding file into unified {source, state, key, action} rows."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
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
            if _GENERIC_KEYBIND_RE.search(left + " " + right):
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

        self.tree = ttk.Treeview(frame, columns=("date", "name", "items", "size"), show="headings", selectmode="browse")
        self.tree.heading("date", text="Removed At")
        self.tree.heading("name", text="Mod")
        self.tree.heading("items", text="Files")
        self.tree.heading("size", text="Size")
        self.tree.column("date", width=145, anchor="w")
        self.tree.column("name", width=230, anchor="w")
        self.tree.column("items", width=90, anchor="center")
        self.tree.column("size", width=90, anchor="e")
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
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btns, text="Empty Trash", bg=CAP, fg=RED,
            activebackground=EDGE, font=("Segoe UI", 9, "bold"),
            relief="flat", padx=12, pady=6, cursor="hand2", command=self.empty_trash
        ).pack(side="left")

        tk.Button(
            btns, text="Close", bg=CAP, fg=FG,
            activebackground=EDGE, font=("Segoe UI", 9),
            relief="flat", padx=12, pady=6, cursor="hand2", command=self.destroy
        ).pack(side="right")

        self.total_lbl = tk.Label(btns, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.total_lbl.pack(side="right", padx=(0, 12))

        self.load_trash()

    def empty_trash(self):
        if not self.entries:
            messagebox.showinfo("Backup Trash", "Backup Trash is already empty.", parent=self)
            return
        total = sum(self.sizes)
        if not messagebox.askyesno(
            "Empty Backup Trash?",
            f"Permanently delete all {len(self.entries)} removed mod backup(s) ({format_size(total)})?\n"
            "This cannot be undone.",
            icon="warning",
            default="no",
            parent=self,
        ):
            return
        for entry, _ in self.entries:
            shutil.rmtree(entry, ignore_errors=True)
        self.load_trash()

    def load_trash(self):
        self.tree.delete(*self.tree.get_children())
        self.entries = []
        self.sizes: list[int] = []
        self.total_lbl.configure(text="")
        trash_dir = self.parent.lmb_dir / ".mod-trash"
        if not trash_dir.is_dir():
            return
        for entry in sorted(trash_dir.iterdir(), key=lambda x: x.name, reverse=True):
            meta_file = entry / "_meta.json"
            if not entry.is_dir() or not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            size = path_size(entry)
            self.entries.append((entry, meta))
            self.sizes.append(size)
            self.tree.insert("", "end", iid=str(len(self.entries) - 1), values=(
                meta.get("removed_at", ""),
                meta.get("name", entry.name),
                f"{len(meta.get('items', []))} item(s)",
                format_size(size),
            ))
        if self.entries:
            self.total_lbl.configure(text=f"{len(self.entries)} backup(s) · {format_size(sum(self.sizes))}")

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
        if not self.parent.confirm_game_closed("Restoring removed mods", parent=self):
            return
        restored = 0
        remaining: list[dict] = []
        errors: list[str] = []
        for rec in meta.get("items", []):
            src = entry / rec["stored"]
            dst = Path(rec["original"])
            if not src.exists():
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    if not messagebox.askyesno("Overwrite?", f"{dst} already exists.\nOverwrite it?", parent=self):
                        remaining.append(rec)
                        continue
                    if dst.is_dir():
                        shutil.rmtree(dst)
                    else:
                        dst.unlink()
                shutil.move(str(src), str(dst))
                restored += 1
            except OSError as exc:
                remaining.append(rec)
                errors.append(f"{dst.name}: {exc}")
        if restored and meta.get("manifest") and meta.get("name"):
            manifest_src = entry / meta["manifest"]
            if manifest_src.is_file():
                mp = _manifest_path(self.parent.lmb_dir, meta["name"])
                mp.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(manifest_src), str(mp))
                meta.pop("manifest", None)
        if remaining:
            meta["items"] = remaining
            (entry / "_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        else:
            shutil.rmtree(entry, ignore_errors=True)
        msg = f"Restored {restored} item(s) for {meta.get('name', 'mod')}."
        if remaining:
            msg += f"\n\n{len(remaining)} item(s) were kept in Backup Trash."
        if errors:
            msg += "\n\nErrors:\n" + "\n".join(f"  • {e}" for e in errors) + "\n\nMake sure the game is closed."
        messagebox.showinfo("Restored", msg, parent=self)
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

        self.total_lbl = tk.Label(btns, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.total_lbl.pack(side="right", padx=(0, 12))

        self.load_snapshots()

    def _snap_root(self) -> Path:
        return self.parent.lmb_dir / ".config-snapshots"

    def load_snapshots(self):
        self.tree.delete(*self.tree.get_children())
        self.entries = []
        self.total_lbl.configure(text="")
        total = 0
        sroot = self._snap_root()
        if not sroot.is_dir():
            return
        for entry in sorted(sroot.iterdir(), key=lambda x: x.name, reverse=True):
            meta_file = entry / "_meta.json"
            if not entry.is_dir() or not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            self.entries.append((entry, meta))
            mode = meta.get("mode", "Configs")
            size = meta.get("size_bytes")
            if not isinstance(size, int):
                size = path_size(entry)
            total += size
            self.tree.insert("", "end", iid=str(len(self.entries) - 1), values=(
                meta.get("saved_at", ""),
                meta.get("label", entry.name),
                mode,
                format_size(size),
            ))
        if self.entries:
            self.total_lbl.configure(text=f"{len(self.entries)} snapshot(s) · {format_size(total)}")

    def save_snapshot(self):
        label = simpledialog.askstring("Snapshot Label", "Name this snapshot (e.g. 'Before testing mod'):", parent=self)
        if not label or not label.strip():
            return
        label = label.strip()
        full_bin = self.full_bin_var.get()
        try:
            _, mode, total_bytes = create_mods_snapshot(self.parent.lmb_dir, label, full_bin=full_bin)
        except Exception as exc:
            messagebox.showerror("Snapshot Failed", f"Could not create snapshot:\n{exc}", parent=self)
            return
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
        if not self.parent.confirm_game_closed("Restoring a snapshot", parent=self):
            return
        restored = 0
        snap_root = self._snap_root().resolve()
        try:
            for rec in meta.get("items", []):
                src = entry / rec["stored"]
                dst = Path(rec["original"])
                if not src.exists():
                    continue
                if rec.get("is_dir") or src.is_dir():
                    if snap_root.is_relative_to(dst.resolve()):
                        # Flat runner: wiping dst would delete the snapshot being restored
                        shutil.copytree(str(src), str(dst), dirs_exist_ok=True)
                    else:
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
        if not self.parent.confirm_game_closed("Migrating mods", Path(self.dst_var.get().strip()), parent=self):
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
                    ktxt = k_ini.read_text(encoding="utf-8-sig", errors="replace")
                    for k in KEROSENE_EXTRA_KEYS:
                        ktxt = re.sub(rf"(?im)^(\s*{k}\s*=\s*)auto\s*$", r"\1none", ktxt)
                    k_ini.write_text(ktxt, encoding="utf-8")
                except Exception as exc:
                    errors.append(f"Kerosene hotkey sanitize: {exc}")

        msg = f"Copied {copied} file(s)."
        if errors:
            msg += "\n\nErrors:\n" + "\n".join(f"  • {e}" for e in errors)
        messagebox.showinfo("Migration Complete", msg, parent=self)
        self.parent.refresh(check_misplaced=False)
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
        runner_default = str(parent.saved_lmb_dir) if parent.saved_lmb_dir else (
            str(parent.lmb_dir) if parent.lmb_dir != Path.home() else (
                str(detected_runner) if detected_runner != Path.home() else ""
            )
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
            text="Pick your main runner folder (LMB, VODKA, or another VISE runner). "
                 "A second runner is optional and adds a one-click switch in the header.",
            bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", wraplength=640, justify="left"
        ).pack(fill="x", padx=18, pady=(0, 12))

        form = tk.Frame(self, bg=BG)
        form.pack(fill="x", padx=18)

        rows = [
            ("Main Runner *", self.runner_var, "Select your main LMB / VODKA / VISE runner folder"),
            ("Second Runner", self.vodka_var, "Select a second runner folder, e.g. VODKA (optional)"),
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
        vodka = self.vodka_var.get().strip()
        self.parent.saved_lmb_dir = runner
        self.parent.saved_vodka_dir = vodka
        self.parent.cfg["lmb_dir"] = runner
        self.parent.cfg["vodka_dir"] = vodka
        self.parent.cfg["game_dir"] = self.game_var.get().strip()
        self.parent.cfg["setup_done"] = True
        if self.parent.active_runner == "vodka" and vodka and Path(vodka).is_dir():
            self.parent.lmb_dir = Path(vodka)
        else:
            self.parent.active_runner = "lmb"
            self.parent.cfg["active_runner"] = "lmb"
            self.parent.lmb_dir = Path(runner)
        save_config(self.parent.cfg)
        self.parent._refresh_runner_ui()
        self.parent.refresh()
        self.destroy()


class InstallConfirmDialog(tk.Toplevel):
    """Pre-install preview dialog showing file destinations, update version diffs, and warnings."""

    def __init__(
        self,
        parent: "ModManagerApp",
        source_name: str,
        rows: list[tuple[str, str, str]],
        updates: list[str],
        warnings: list[str],
        detected_name: str = "",
        detected_version: str = "",
        detected_url: str = "",
    ):
        super().__init__(parent)
        self.result: str = "cancel"  # "cancel" | "install" | "snapshot_install"
        self.mod_name: str = detected_name
        self.mod_version: str = detected_version
        self.mod_url: str = detected_url
        self.title(f"Install {source_name}")
        self.geometry("760x530")
        self.minsize(620, 410)
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()

        has_warn = bool(updates or warnings)

        header = tk.Label(
            self,
            text=f"Install '{source_name}' — {sum(1 for r in rows if not r[0].startswith('Skip'))} file(s)",
            bg=BG, fg=FG, font=("Segoe UI Semibold", 11), anchor="w",
        )
        header.pack(fill="x", padx=16, pady=(12, 6))

        meta_bar = tk.Frame(self, bg=BG)
        meta_bar.pack(fill="x", padx=16, pady=(0, 6))
        tk.Label(meta_bar, text="Mod Name:", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._name_var = tk.StringVar(value=detected_name)
        tk.Entry(
            meta_bar, textvariable=self._name_var, width=28,
            bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
            highlightthickness=1, highlightbackground=EDGE, font=("Segoe UI", 9),
        ).pack(side="left", padx=(6, 16), ipady=3)
        tk.Label(meta_bar, text="Version:", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._ver_var = tk.StringVar(value=detected_version)
        tk.Entry(
            meta_bar, textvariable=self._ver_var, width=16,
            bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
            highlightthickness=1, highlightbackground=EDGE, font=("Consolas", 9),
        ).pack(side="left", padx=(6, 0), ipady=3)

        url_bar = tk.Frame(self, bg=BG)
        url_bar.pack(fill="x", padx=16, pady=(0, 8))
        tk.Label(url_bar, text="Mod Page / URL (optional):", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._url_var = tk.StringVar(value=detected_url)
        tk.Entry(
            url_bar, textvariable=self._url_var,
            bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
            highlightthickness=1, highlightbackground=EDGE, font=("Segoe UI", 9),
        ).pack(side="left", fill="x", expand=True, padx=(6, 0), ipady=3)
        tk.Label(
            self, text="GitHub links work best for update checks.",
            bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 6))

        btns = tk.Frame(self, bg=BG)
        btns.pack(side="bottom", fill="x", padx=16, pady=(8, 12))

        if has_warn:
            tk.Button(
                btns, text="Snapshot & Install", bg=GREEN, fg="#0b1410",
                activebackground="#5ed49a", relief="flat", bd=0, highlightthickness=0,
                font=("Segoe UI", 9, "bold"), padx=14, pady=7, cursor="hand2",
                command=lambda: self._finish("snapshot_install"),
            ).pack(side="left", padx=(0, 8))

        tk.Button(
            btns,
            text="Install Anyway" if has_warn else "Install",
            bg=AMBER if has_warn else ACCENT,
            fg="#1a1200" if has_warn else "#0b1020",
            activebackground=ACCENT, relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 9, "bold"), padx=14, pady=7, cursor="hand2",
            command=lambda: self._finish("install"),
        ).pack(side="left")

        tk.Button(
            btns, text="Cancel", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=14, pady=7, cursor="hand2", command=lambda: self._finish("cancel"),
        ).pack(side="right")

        if updates:
            shown_u = updates[:5]
            if len(updates) > 5:
                shown_u = shown_u + [f"… and {len(updates) - 5} more (see list below)"]
            upd_box = tk.Frame(self, bg="#382c18", highlightthickness=1, highlightbackground=AMBER)
            upd_box.pack(fill="x", padx=16, pady=(0, 6))
            tk.Label(
                upd_box,
                text="Update / Overwrite Detected:\n" + "\n".join(f"  • {u}" for u in shown_u),
                bg="#382c18", fg=AMBER, font=("Segoe UI", 9, "bold"),
                justify="left", anchor="w", padx=10, pady=7, wraplength=700,
            ).pack(fill="x")

        if warnings:
            shown_w = warnings[:5]
            if len(warnings) > 5:
                shown_w = shown_w + [f"… and {len(warnings) - 5} more"]
            warn_box = tk.Frame(self, bg="#3d1e22", highlightthickness=1, highlightbackground=RED)
            warn_box.pack(fill="x", padx=16, pady=(0, 6))
            tk.Label(
                warn_box,
                text="\n".join(f"  • {w}" for w in shown_w),
                bg="#3d1e22", fg=RED, font=("Segoe UI", 9),
                justify="left", anchor="w", padx=10, pady=6, wraplength=700,
            ).pack(fill="x")

        frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        frame.pack(fill="both", expand=True, padx=16, pady=4)

        tree = ttk.Treeview(frame, columns=("status", "src", "dst"), show="headings", selectmode="none")
        tree.heading("status", text="Action")
        tree.heading("src", text="Archive / File")
        tree.heading("dst", text="Destination")
        tree.column("status", width=110, anchor="center")
        tree.column("src", width=260, anchor="w")
        tree.column("dst", width=350, anchor="w")
        tree.tag_configure("new", foreground=GREEN)
        tree.tag_configure("overwrite", foreground=AMBER)
        tree.tag_configure("protected", foreground=RED)
        tree.tag_configure("skip", foreground=MUTED)
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        for status, src_txt, dst_txt in rows:
            if status.startswith("Skip"):
                tag = "skip"
            elif "Protected" in status or "Core" in status:
                tag = "protected"
            else:
                tag = "overwrite" if status in ("Overwrite", "Update", "Duplicate") else "new"
            tree.insert("", "end", tags=(tag,), values=(status, src_txt, dst_txt))

        self.protocol("WM_DELETE_WINDOW", lambda: self._finish("cancel"))
        self.wait_window(self)

    def _finish(self, res: str):
        self.mod_name = self._name_var.get().strip()
        self.mod_version = normalize_version(self._ver_var.get().strip())
        self.mod_url = self._url_var.get().strip()
        self.result = res
        self.destroy()


class ModUpdatesDialog(tk.Toplevel):
    """Show installed mods that have a newer release."""

    def __init__(self, parent: "ModManagerApp", result: dict):
        super().__init__(parent)
        self.parent = parent
        self.result = result
        self.title("Mod Updates")
        self.configure(bg=BG)
        self.transient(parent)
        self.geometry("760x460")
        self.minsize(660, 360)

        updates = result.get("updates") or []
        unchecked = result.get("unchecked") or []
        current = int(result.get("current") or 0)
        title = "Updates available" if updates else "No mod updates found"
        update_word = "update" if len(updates) == 1 else "updates"
        mod_word = "mod" if current == 1 else "mods"
        summary = (
            f"{len(updates)} {update_word} found. "
            f"{current} {mod_word} {'is' if current == 1 else 'are'} up to date. "
            f"{len(unchecked)} could not be checked."
        )
        tk.Label(
            self, text=title, bg=BG, fg=FG,
            font=("Segoe UI Semibold", 13), anchor="w"
        ).pack(fill="x", padx=18, pady=(16, 4))
        tk.Label(
            self, text=summary, bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w"
        ).pack(fill="x", padx=18, pady=(0, 4))
        tk.Label(
            self,
            text="Checks each saved GitHub mod page once. Large mod lists can take a little while.",
            bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w"
        ).pack(fill="x", padx=18, pady=(0, 10))

        btns = tk.Frame(self, bg=BG)
        btns.pack(side="bottom", fill="x", padx=16, pady=(8, 14))
        tk.Button(
            btns, text="Close", bg=CARD, fg=FG, activebackground=CAP, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=12, pady=6, cursor="hand2", command=self.destroy
        ).pack(side="right")
        tk.Button(
            btns, text="Open Mod Page", bg=ACCENT, fg="#0b1020", activebackground=ACCENT,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=12, pady=6, cursor="hand2", command=self._open_selected
        ).pack(side="right", padx=(0, 8))
        if result.get("rate_limited"):
            tk.Label(
                self,
                text="Update checks are being limited for now. Wait about an hour, then click Check Updates again. Mods already checked are listed above.",
                bg=BG, fg=AMBER, font=("Segoe UI", 8), anchor="w", wraplength=700, justify="left"
            ).pack(side="bottom", fill="x", padx=18, pady=(0, 4))

        frame = tk.Frame(self, bg=BG)
        frame.pack(fill="both", expand=True, padx=18)
        self.tree = ttk.Treeview(frame, columns=("mod", "installed", "latest", "note"), show="headings", selectmode="browse")
        self.tree.heading("mod", text="Mod")
        self.tree.heading("installed", text="Installed")
        self.tree.heading("latest", text="Latest")
        self.tree.heading("note", text="Status")
        self.tree.column("mod", width=220, anchor="w")
        self.tree.column("installed", width=90, anchor="w")
        self.tree.column("latest", width=90, anchor="w")
        self.tree.column("note", width=300, anchor="w")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self._rows: dict[str, str] = {}
        for item in updates:
            iid = self.tree.insert("", "end", values=(
                item["name"],
                item.get("installed") or "—",
                normalize_version(item.get("latest") or ""),
                "Update available",
            ))
            self._rows[iid] = item.get("page_url") or ""
        for item in unchecked:
            iid = self.tree.insert("", "end", values=(
                item["name"],
                item.get("version") or "—",
                "—",
                item.get("reason") or "Could not check",
            ))
            self._rows[iid] = item.get("page_url") or item.get("url") or ""

        self.tree.bind("<Double-1>", lambda _e: self._open_selected())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self.update_idletasks()
        px = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(px, 20)}+{max(py, 20)}")
        self.lift()

    def _open_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        url = self._rows.get(sel[0], "")
        if url:
            webbrowser.open(url)


class ModManagerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.saved_lmb_dir = str(self.cfg.get("lmb_dir") or "").strip()
        self.saved_vodka_dir = str(self.cfg.get("vodka_dir") or "").strip()
        self.active_runner = str(self.cfg.get("active_runner") or "lmb").lower()
        if self.active_runner == "vodka" and self.saved_vodka_dir and Path(self.saved_vodka_dir).is_dir():
            self.lmb_dir = Path(self.saved_vodka_dir)
        elif self.saved_lmb_dir and Path(self.saved_lmb_dir).is_dir():
            self.active_runner = "lmb"
            self.lmb_dir = Path(self.saved_lmb_dir)
        else:
            self.active_runner = "lmb"
            self.lmb_dir = auto_detect_runner_dir()
        self.title(f"VISE Mod Studio v{APP_VERSION}")
        self.geometry(self.cfg.get("geometry", "1120x660"))
        self.minsize(960, 520)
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
        self.available_updates: dict[str, dict] = {}
        self.misplaced: list[tuple[Path, Path]] = []
        self.duplicates: list[dict] = []
        self.duplicate_paths: set[Path] = set()
        self.filter_var = tk.StringVar(value="All")
        self.hide_core: bool = bool(self.cfg.get("hide_core", False))
        self.search_var = tk.StringVar()
        self.use_trash_var = tk.BooleanVar(value=bool(self.cfg.get("use_trash", True)))
        self.sort_col: str | None = "installed"
        self.sort_asc: bool = False
        self.active_profile: str = ""
        self.search_var.trace_add("write", lambda *_: self.apply_filter())

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._style_ttk()
        self._build_ui()
        self._bind_shortcuts()
        self.refresh()
        self.update_idletasks()
        enable_file_drop(self, self._on_files_dropped)
        self.after(500, self._poll_game_status)
        if self.cfg.get("zoomed", False):
            self.state("zoomed")
        if not self.cfg.get("setup_done"):
            self.after(200, lambda: SetupDialog(self))
        self.studio_release: dict | None = None
        self._studio_update_running = False
        self.after(1000, self._schedule_studio_update_check)

    def _on_close(self):
        if self.saved_lmb_dir:
            self.cfg["lmb_dir"] = self.saved_lmb_dir
        else:
            self.cfg["lmb_dir"] = str(self.lmb_dir)
        if self.saved_vodka_dir:
            self.cfg["vodka_dir"] = self.saved_vodka_dir
        self.cfg["active_runner"] = self.active_runner
        is_zoomed = self.state() == "zoomed"
        self.cfg["zoomed"] = is_zoomed
        if not is_zoomed:
            self.cfg["geometry"] = self.geometry()
        self.cfg["use_trash"] = bool(self.use_trash_var.get())
        save_config(self.cfg)
        self.destroy()

    def _bind_shortcuts(self):
        self.bind("<F5>", lambda _e: self.refresh())
        self.bind("<Control-f>", self._focus_search)
        self.bind("<Control-F>", self._focus_search)
        self.bind("<Delete>", self._on_delete_key)
        self.bind_all("<Escape>", self._on_escape_key)
        self.tree.bind("<Return>", lambda _e: self.open_config())
        for cls in ("Entry", "TEntry"):
            self.bind_class(cls, "<Button-3>", self._show_entry_context_menu)
            self.bind_class(cls, "<Control-a>", self._entry_select_all)
            self.bind_class(cls, "<Control-A>", self._entry_select_all)
            self.bind_class(cls, "<Control-c>", lambda e: (e.widget.event_generate("<<Copy>>"), "break")[1])
            self.bind_class(cls, "<Control-C>", lambda e: (e.widget.event_generate("<<Copy>>"), "break")[1])
            self.bind_class(cls, "<Control-v>", lambda e: (e.widget.event_generate("<<Paste>>"), "break")[1])
            self.bind_class(cls, "<Control-V>", lambda e: (e.widget.event_generate("<<Paste>>"), "break")[1])
            self.bind_class(cls, "<Control-x>", lambda e: (e.widget.event_generate("<<Cut>>"), "break")[1])
            self.bind_class(cls, "<Control-X>", lambda e: (e.widget.event_generate("<<Cut>>"), "break")[1])

    @staticmethod
    def _entry_select_all(event):
        w = event.widget
        try:
            w.selection_range(0, "end")
            w.icursor("end")
        except Exception:
            pass
        return "break"

    def _show_entry_context_menu(self, event):
        w = event.widget
        try:
            w.focus_set()
        except Exception:
            pass
        try:
            has_sel = bool(w.selection_present())
        except Exception:
            has_sel = False
        try:
            has_clip = bool(self.clipboard_get())
        except Exception:
            has_clip = False
        try:
            st = str(w.cget("state"))
            editable = st not in ("disabled", "readonly")
        except Exception:
            editable = True

        menu = tk.Menu(
            w, tearoff=0, bg=PANEL, fg=FG,
            activebackground=ACCENT, activeforeground="#0b1020",
            disabledforeground=MUTED,
        )
        menu.add_command(
            label="Cut",
            state="normal" if (has_sel and editable) else "disabled",
            command=lambda: w.event_generate("<<Cut>>"),
        )
        menu.add_command(
            label="Copy",
            state="normal" if has_sel else "disabled",
            command=lambda: w.event_generate("<<Copy>>"),
        )
        menu.add_command(
            label="Paste",
            state="normal" if (has_clip and editable) else "disabled",
            command=lambda: w.event_generate("<<Paste>>"),
        )
        menu.add_separator()
        menu.add_command(
            label="Select All",
            command=lambda: (w.selection_range(0, "end"), w.icursor("end")),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    # ----- Game-running guard -----

    def confirm_game_closed(self, action: str, runner_dir: Path | None = None, parent: tk.Misc | None = None) -> bool:
        """Warn before touching mod files while the game is running; launchers alone don't block."""
        running = [p for p in find_running_game_processes(runner_dir or self.lmb_dir) if not is_launcher_process(p)]
        if not running:
            return True
        names = ", ".join(sorted({p.name for p in running}, key=str.lower))
        return messagebox.askyesno(
            "Game Is Running",
            f"{names} is running.\n\n"
            f"{action} while the game is open can fail on locked files or leave mods half-installed.\n\n"
            "Close the game first (recommended), or continue anyway?",
            icon="warning",
            default="no",
            parent=parent or self,
        )

    def _poll_game_status(self):
        try:
            running = find_running_game_processes(self.lmb_dir)
        except Exception:
            running = []
        games = sorted({p.name for p in running if not is_launcher_process(p)}, key=str.lower)
        launchers = sorted({p.name for p in running if is_launcher_process(p)}, key=str.lower)
        if games:
            self.game_status_lbl.configure(text=f"●  Game running ({', '.join(games)})", fg=RED)
            self.game_status_lbl.pack(side="left", padx=(0, 10), before=self.path_label)
        elif launchers:
            self.game_status_lbl.configure(text=f"●  Launcher open ({', '.join(launchers)})", fg=AMBER)
            self.game_status_lbl.pack(side="left", padx=(0, 10), before=self.path_label)
        else:
            self.game_status_lbl.pack_forget()
        self.after(GAME_POLL_MS, self._poll_game_status)

    # ----- Drag & drop install -----

    def _on_files_dropped(self, paths: list[str]):
        if self.grab_current() is not None:
            return  # a modal dialog is open
        if paths:
            self.install_mod_paths(paths)

    # ----- Backups menu -----

    def _rebuild_backups_menu(self):
        menu = self.backups_menu
        menu.delete(0, "end")
        u = backup_usage(self.lmb_dir)
        menu.add_command(
            label=f"Snapshots & Rollback  ({u['snap_count']} · {format_size(u['snap_bytes'])})",
            command=lambda: SnapshotsDialog(self),
        )
        menu.add_command(
            label=f"Backup Trash  ({u['trash_count']} · {format_size(u['trash_bytes'])})",
            command=lambda: TrashDialog(self),
        )
        menu.add_separator()
        menu.add_command(
            label=f"Total backup storage: {format_size(u['snap_bytes'] + u['trash_bytes'])}",
            state="disabled",
        )

    # ----- Mod profiles -----

    def _rebuild_profiles_menu(self):
        menu = self.profiles_menu
        menu.delete(0, "end")
        menu.add_command(label="Save Current Setup as Profile…", command=self.save_profile)
        profiles = load_profiles(self.lmb_dir)
        if not profiles:
            menu.add_separator()
            menu.add_command(label="No profiles saved yet", state="disabled")
            return
        menu.add_separator()
        names = sorted(profiles, key=str.lower)
        for name in names:
            mark = "✓  " if name == self.active_profile else "     "
            menu.add_command(label=f"{mark}{name}", command=lambda n=name: self.apply_profile(n))
        menu.add_separator()
        update_sub = tk.Menu(menu, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020")
        delete_sub = tk.Menu(menu, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020")
        for name in names:
            update_sub.add_command(label=name, command=lambda n=name: self.save_profile(n))
            delete_sub.add_command(label=name, command=lambda n=name: self.delete_profile(n))
        menu.add_cascade(label="Update Profile from Current Setup", menu=update_sub)
        menu.add_cascade(label="Delete Profile", menu=delete_sub)

    def _detect_active_profile(self) -> str:
        for name, prof in sorted(load_profiles(self.lmb_dir).items(), key=lambda kv: kv[0].lower()):
            enable, disable, _ = plan_profile_apply(self.all_mods, prof)
            if prof.get("mods") and not enable and not disable:
                return name
        return ""

    def save_profile(self, name: str | None = None):
        profiles = load_profiles(self.lmb_dir)
        if name is None:
            name = simpledialog.askstring(
                "Save Profile",
                "Name this profile (e.g. 'Roleplay', 'Racing', 'Vanilla+'):",
                parent=self,
            )
            if not name or not name.strip():
                return
            name = name.strip()
            if name in profiles and not messagebox.askyesno(
                "Overwrite Profile?", f"A profile named '{name}' already exists.\nReplace it with the current setup?", parent=self
            ):
                return
        prof = build_profile(self.all_mods)
        profiles[name] = prof
        try:
            save_profiles(self.lmb_dir, profiles)
        except OSError as exc:
            messagebox.showerror("Save Failed", f"Could not save profile:\n{exc}", parent=self)
            return
        on = sum(1 for v in prof["mods"].values() if v)
        self.active_profile = name
        self.apply_filter()
        self.detail_label.configure(text=f"Saved profile '{name}' ({on} enabled / {len(prof['mods']) - on} disabled).")

    def apply_profile(self, name: str):
        prof = load_profiles(self.lmb_dir).get(name)
        if not prof:
            return
        enable, disable, missing = plan_profile_apply(self.all_mods, prof)
        if not enable and not disable:
            msg = f"Your current setup already matches '{name}'."
            if missing:
                msg += "\n\nNot installed anymore:\n" + "\n".join(f"  • {k}" for k in missing[:15])
            messagebox.showinfo("Profile Already Active", msg, parent=self)
            return

        def listing(items: list[dict]) -> str:
            lines = [f"  • {m['name']}" for m in items[:12]]
            if len(items) > 12:
                lines.append(f"  … and {len(items) - 12} more")
            return "\n".join(lines)

        parts = [f"Switch to profile '{name}'?"]
        if enable:
            parts.append(f"Enable {len(enable)}:\n{listing(enable)}")
        if disable:
            parts.append(f"Disable {len(disable)}:\n{listing(disable)}")
        if missing:
            parts.append(f"Skipped (not installed anymore): {len(missing)}")
        if any(m["core"] for m in disable):
            parts.append("WARNING: This disables core VISE plugin(s)!")
        if not messagebox.askyesno("Apply Profile", "\n\n".join(parts), parent=self):
            return
        if not self.confirm_game_closed("Switching profiles"):
            return
        errors = [e for m in disable if (e := move_mod_file(m, enable=False))]
        errors += [e for m in enable if (e := move_mod_file(m, enable=True))]
        self.refresh(check_misplaced=False)
        if errors:
            messagebox.showerror(
                "Profile Partly Applied",
                "Some mods could not be moved:\n\n" + "\n".join(errors) + "\n\nMake sure the game is closed.",
                parent=self,
            )
        else:
            self.detail_label.configure(text=f"Applied profile '{name}': enabled {len(enable)}, disabled {len(disable)}.")

    def delete_profile(self, name: str):
        profiles = load_profiles(self.lmb_dir)
        if name not in profiles:
            return
        if not messagebox.askyesno("Delete Profile?", f"Delete profile '{name}'?\n(Your mods are not touched.)", parent=self):
            return
        profiles.pop(name, None)
        try:
            save_profiles(self.lmb_dir, profiles)
        except OSError as exc:
            messagebox.showerror("Delete Failed", f"Could not update profiles:\n{exc}", parent=self)
            return
        if self.active_profile == name:
            self.active_profile = ""
            self.apply_filter()

    def _on_escape_key(self, event):
        try:
            top = event.widget.winfo_toplevel()
        except Exception:
            return None  # Tcl-only widgets such as an open combobox dropdown
        if top is self or not isinstance(top, tk.Toplevel):
            return None
        if isinstance(top, InstallConfirmDialog):
            top._finish("cancel")
        else:
            top.destroy()
        return "break"

    def _focus_search(self, _event=None):
        self.search_entry.focus_set()
        self.search_entry.select_range(0, "end")
        return "break"

    def _on_delete_key(self, _event=None):
        if self.focus_get() == self.search_entry:
            return
        if self.tree.selection():
            self.uninstall_selected()
            return "break"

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
        # Dark scrollbar (clam defaults to light grey)
        for _sb_style in ("Vertical.TScrollbar", "Horizontal.TScrollbar", "TScrollbar"):
            style.configure(
                _sb_style,
                background="#262c39",
                troughcolor="#0d1015",
                bordercolor="#0d1015",
                lightcolor="#262c39",
                darkcolor="#0d1015",
                arrowcolor="#7c8699",
                relief="flat",
                borderwidth=0,
            )
            style.map(
                _sb_style,
                background=[("active", "#343c4d"), ("pressed", "#404a5e")],
                arrowcolor=[("active", "#b8c0d0"), ("pressed", "#d6dbe6")],
            )

    def _build_ui(self):
        # Header
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=18, pady=(14, 8))
        self._header_bar = top

        # Packed first so narrow windows clip the folder path instead of the action buttons
        btn_row = tk.Frame(top, bg=BG)
        btn_row.pack(side="right", anchor="center")
        self._header_actions = btn_row
        top.bind("<Configure>", lambda _e: self._queue_studio_update_place())
        btn_row.bind("<Configure>", lambda _e: self._queue_studio_update_place())
        self.bind("<Configure>", self._on_main_configure, add="+")

        title_col = tk.Frame(top, bg=BG)
        title_col.pack(side="left", fill="x", expand=True)
        self._title_col = title_col

        title_row = tk.Frame(title_col, bg=BG)
        title_row.pack(anchor="w")
        self._title_row = title_row

        tk.Label(
            title_row, text="VISE Mod Studio", bg=BG, fg=FG,
            font=("Segoe UI Semibold", 17), anchor="w"
        ).pack(side="left")

        self.app_version_label = tk.Label(
            title_row, text=f"v{APP_VERSION}", bg=BG, fg=MUTED,
            font=("Consolas", 9, "bold"), padx=6, pady=2
        )
        self.app_version_label.pack(side="left", padx=(4, 0), pady=(4, 0))

        self.studio_update_label = tk.Button(
            self, text="", bg=CARD, fg=AMBER, activebackground=CAP, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            font=("Consolas", 9, "bold"), padx=7, pady=2,
            command=self.prompt_studio_update
        )
        self._studio_update_row = tk.Frame(self, bg=BG)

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

        self.runner_switch_frame = tk.Frame(path_row, bg=CARD, highlightthickness=1, highlightbackground=EDGE)
        self.runner_switch_frame.pack(side="left", padx=(0, 8))
        self.lmb_switch_btn = tk.Button(
            self.runner_switch_frame, text="LMB", relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 8, "bold"), padx=7, pady=1, cursor="hand2",
            command=lambda: self.switch_runner("lmb")
        )
        self.lmb_switch_btn.pack(side="left")
        self.vodka_switch_btn = tk.Button(
            self.runner_switch_frame, text="VODKA", relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 8, "bold"), padx=7, pady=1, cursor="hand2",
            command=lambda: self.switch_runner("vodka")
        )
        self.vodka_switch_btn.pack(side="left")

        # Before the path label so a long folder path can't push it out of view
        tk.Button(
            path_row, text="Setup / Folders…", bg=CARD, fg=ACCENT, activebackground=CAP,
            activeforeground=FG, relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 8, "bold"), padx=7, pady=2, cursor="hand2",
            command=lambda: SetupDialog(self)
        ).pack(side="left", padx=(0, 10))

        self.path_label = tk.Label(
            path_row, text=str(self.lmb_dir), bg=BG, fg=MUTED,
            font=("Consolas", 9), anchor="w"
        )
        self.path_label.pack(side="left")

        self.game_status_lbl = tk.Label(path_row, text="", bg=BG, font=("Segoe UI", 8, "bold"))

        tk.Button(
            btn_row, text="Install Mod…", bg=ACCENT, fg="#0b1020", activebackground=ACCENT,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=12, pady=6, cursor="hand2", command=self.install_mod
        ).pack(side="right", fill="y", padx=(8, 0))

        tk.Button(
            btn_row, text="Start Launcher", bg=GREEN, fg="#0b1410", activebackground="#5ed49a", activeforeground="#0b1410",
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9, "bold"),
            padx=12, pady=6, cursor="hand2", command=self.launch_runner
        ).pack(side="right", fill="y", padx=(8, 0))

        self.update_check_btn = tk.Button(
            btn_row, text="Check Updates", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=6, cursor="hand2", command=self.check_mod_updates
        )
        self.update_check_btn.pack(side="right", fill="y", padx=(8, 0))
        _bind_tooltip(
            self.update_check_btn,
            "Checks each saved GitHub mod page once. Large mod lists can take a little while.",
        )

        tk.Button(
            btn_row, text="Keybinds", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=6, cursor="hand2", command=lambda: ControlsMapDialog(self)
        ).pack(side="right", fill="y", padx=(8, 0))

        tk.Button(
            btn_row, text="Migrate Mods…", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=6, cursor="hand2", command=lambda: MigrateDialog(self)
        ).pack(side="right", fill="y")

        # Filter + Search bar
        filter_wrap = tk.Frame(self, bg=BG)
        filter_wrap.pack(fill="x", padx=18, pady=(2, 10))
        self._filter_bar = filter_wrap
        bar = tk.Frame(filter_wrap, bg=BG)
        bar.pack(fill="x")
        self._filter_chip_row = bar

        self.filter_btns: dict[str, tk.Button] = {}
        for label in ("All", "Plugins (.asi)", "Native (.dll)", "Scripts (.luau)", "Misplaced", "Disabled"):
            btn = tk.Button(
                bar, text=label, relief="flat", font=("Segoe UI", 9, "bold"),
                padx=10, pady=4, cursor="hand2",
                command=lambda v=label: self.set_filter(v)
            )
            btn.pack(side="left", padx=(0, 6))
            self.filter_btns[label] = btn

        self.hide_core_btn = tk.Button(
            bar, text="Hide Core", relief="flat", font=("Segoe UI", 9, "bold"),
            padx=10, pady=4, cursor="hand2",
            command=self.toggle_hide_core
        )
        self.hide_core_btn.pack(side="left", padx=(4, 6))

        tools = tk.Frame(filter_wrap, bg=BG)
        self._filter_tools = tools
        self._filter_tools_beside = True
        self._header_stacked = False

        export_btn = tk.Menubutton(
            tools, text="Export ▾", bg=CAP, fg=FG, activebackground=EDGE, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=4, cursor="hand2"
        )
        export_menu = tk.Menu(export_btn, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020")
        export_menu.add_command(label="Copy Markdown Table", command=lambda: self.export_mod_list("md", save=False))
        export_menu.add_command(label="Copy Plain Text List", command=lambda: self.export_mod_list("txt", save=False))
        export_menu.add_separator()
        export_menu.add_command(label="Save to File (.md / .txt / .json)…", command=lambda: self.export_mod_list("file", save=True))
        export_btn.configure(menu=export_menu)
        export_btn.pack(side="right", padx=(6, 0))

        tk.Button(
            tools, text="Refresh", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=4, cursor="hand2", command=self.refresh
        ).pack(side="right", padx=(8, 0))

        search_wrap = tk.Frame(tools, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        search_wrap.pack(side="right")
        self._search_wrap = search_wrap
        tk.Label(search_wrap, text="Search:", bg=PANEL, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(8, 4))
        self.search_entry = tk.Entry(
            search_wrap, textvariable=self.search_var, width=20,
            bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Segoe UI", 9)
        )
        self.search_entry.pack(side="left", padx=(0, 8), ipady=4)
        tools.pack(in_=bar, side="right")

        # Mod list (extended multi-select)
        list_frame = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        list_frame.pack(fill="both", expand=True, padx=18, pady=(0, 10))

        cols = ("status", "name", "kind", "version", "installed", "page")
        self.tree = ttk.Treeview(list_frame, columns=cols, show="headings", selectmode="extended")
        self.tree.heading("status", text="Status", command=lambda: self.toggle_sort("status"))
        self.tree.heading("name", text="Mod File", command=lambda: self.toggle_sort("name"))
        self.tree.heading("kind", text="Type", command=lambda: self.toggle_sort("kind"))
        self.tree.heading("version", text="Version", command=lambda: self.toggle_sort("version"))
        self.tree.heading("installed", text="Installed ▼", command=lambda: self.toggle_sort("installed"))
        self.tree.heading("page", text="Mod Page")
        self.tree.column("status", width=102, minwidth=86, anchor="center", stretch=False)
        self.tree.column("name", width=360, minwidth=220, anchor="w", stretch=True)
        self.tree.column("kind", width=116, minwidth=90, anchor="center", stretch=False)
        self.tree.column("version", width=110, minwidth=80, anchor="center", stretch=False)
        self.tree.column("installed", width=112, minwidth=104, anchor="center", stretch=False)
        self.tree.column("page", width=108, minwidth=100, anchor="center", stretch=False)

        self.tree.tag_configure("enabled", foreground=FG)
        self.tree.tag_configure("disabled", foreground=AMBER)
        self.tree.tag_configure("core", foreground=CYAN)
        self.tree.tag_configure("misplaced", foreground=RED, background="#2c1a1d")
        self.tree.tag_configure("duplicate", foreground=AMBER, background="#332614")
        self.tree.tag_configure("update", foreground=AMBER)
        self._page_btns: dict[str, tk.Button] = {}
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self._on_tree_yview)
        self.tree.configure(yscrollcommand=lambda lo, hi: (sb.set(lo, hi), self.after_idle(self._sync_page_buttons)))
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.tree.bind("<<TreeviewSelect>>", lambda *_: self.update_detail())
        self.tree.bind("<Configure>", self._on_tree_configure)
        self.tree.bind("<ButtonRelease-1>", lambda *_: self.after_idle(self._sync_page_buttons))
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Button-3>", self._show_context_menu)

        # Detail line
        self.detail_label = tk.Label(
            self, text=DETAIL_HINT,
            bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", justify="left"
        )
        self.detail_label.pack(fill="x", padx=18, pady=(0, 8))

        # Action bar
        footer = tk.Frame(self, bg=BG)
        footer.pack(fill="x", padx=18, pady=(0, 14))
        self._footer = footer
        actions = tk.Frame(footer, bg=BG)
        actions.pack(fill="x")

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

        self.trash_check = tk.Checkbutton(
            actions, text="Backup Trash (reversible)",
            variable=self.use_trash_var, bg=BG, fg=MUTED, selectcolor=PANEL,
            activebackground=BG, activeforeground=FG, font=("Segoe UI", 9)
        )
        self.trash_check.pack(side="left")

        status_col = tk.Frame(footer, bg=BG)
        status_col.pack(in_=actions, side="right")
        self._actions_bar = actions
        self._status_col = status_col
        self._status_beside = True

        library_row = tk.Frame(status_col, bg=BG)
        library_row.pack(anchor="e", pady=(0, 4))

        self.profiles_btn = tk.Menubutton(
            library_row, text="Profiles ▾", bg=CAP, fg=FG, activebackground=EDGE, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=4, cursor="hand2"
        )
        self.profiles_menu = tk.Menu(
            self.profiles_btn, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020",
            disabledforeground=MUTED, postcommand=self._rebuild_profiles_menu,
        )
        self.profiles_btn.pack(side="left", padx=(0, 6))
        self.profiles_btn.bind("<Button-1>", lambda _e: self._popup_footer_menu(self.profiles_btn, self.profiles_menu))

        self.backups_btn = tk.Menubutton(
            library_row, text="Backups ▾", bg=CAP, fg=FG, activebackground=EDGE, activeforeground=FG,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9),
            padx=10, pady=4, cursor="hand2"
        )
        self.backups_menu = tk.Menu(
            self.backups_btn, tearoff=0, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground="#0b1020",
            disabledforeground=MUTED, postcommand=self._rebuild_backups_menu,
        )
        self.backups_btn.pack(side="left")
        self.backups_btn.bind("<Button-1>", lambda _e: self._popup_footer_menu(self.backups_btn, self.backups_menu))

        self.health_btn = tk.Button(
            status_col, text="Health Check", bg=CAP, fg=FG, activebackground=EDGE,
            relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 8, "bold"),
            padx=9, pady=2, cursor="hand2", command=lambda: HealthDialog(self)
        )
        self.health_btn.pack(anchor="e", pady=(0, 3))

        self.count_label = tk.Label(status_col, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.count_label.pack(anchor="e")

        self._refresh_runner_ui()
        self._refresh_version_badge()
        self._refresh_filter_styles()
        self._relayout_main()
        self.update_idletasks()
        self._sync_minsize()

    def _on_main_configure(self, event):
        if event.widget is not self:
            self._queue_studio_update_place()
            return
        size = (event.width, event.height)
        if size != getattr(self, "_last_layout_size", None):
            self._last_layout_size = size
            self._relayout_main()
        self._queue_studio_update_place()

    def _popup_footer_menu(self, button, menu):
        if menu is self.profiles_menu:
            self._rebuild_profiles_menu()
        else:
            self._rebuild_backups_menu()
        menu.update_idletasks()
        menu_h = menu.winfo_reqheight()
        x = button.winfo_rootx()
        y = button.winfo_rooty() - menu_h
        if y < 0:
            y = button.winfo_rooty() + button.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
        return "break"

    def _relayout_main(self):
        if getattr(self, "_relayout_busy", False) or not self.winfo_exists():
            return
        if getattr(self, "_header_actions", None) is None or getattr(self, "_filter_tools", None) is None:
            return
        self._relayout_busy = True
        try:
            self.update_idletasks()
            self._layout_header()
            self._layout_filters()
            self._layout_actions()
            self.update_idletasks()
            self._sync_minsize()
        finally:
            self._relayout_busy = False

    def _sync_minsize(self):
        if not self.winfo_exists():
            return
        # Keep the footer and wrapped rows fully on screen at the smallest allowed size.
        needed = 560
        update_row = getattr(self, "_studio_update_row", None)
        update_visible = update_row is not None and bool(update_row.winfo_ismapped())
        if self._header_stacked or not self._filter_tools_beside or not self._status_beside or update_visible:
            needed = max(needed, self.winfo_reqheight())
        current = self.minsize()
        if current[1] != needed:
            self.minsize(960, needed)

    def _layout_header(self):
        header = self._header_bar
        actions = self._header_actions
        title_need = self._title_row.winfo_reqwidth()
        actions_need = actions.winfo_reqwidth()
        stack = header.winfo_width() > 1 and title_need + actions_need + 16 > header.winfo_width()
        if stack == self._header_stacked:
            return
        self._header_stacked = stack
        self._title_col.pack_forget()
        actions.pack_forget()
        if stack:
            self._title_col.pack(fill="x")
            actions.pack(anchor="e", pady=(6, 0))
        else:
            actions.pack(side="right", anchor="center")
            self._title_col.pack(side="left", fill="x", expand=True)

    def _layout_filters(self):
        wrap = self._filter_bar
        chips = self._filter_chip_row
        tools = self._filter_tools
        chip_need = 0
        for child in chips.winfo_children():
            if child is tools:
                continue
            chip_need += child.winfo_reqwidth() + 6
        beside = chip_need + tools.winfo_reqwidth() + 12 <= wrap.winfo_width()
        if beside == self._filter_tools_beside and tools.winfo_ismapped():
            return
        self._filter_tools_beside = beside
        tools.pack_forget()
        if beside:
            tools.pack(in_=chips, side="right")
            self._search_wrap.pack_forget()
            self._search_wrap.pack(side="right")
            self.search_entry.pack_configure(fill="none", expand=False)
        else:
            tools.pack(fill="x", pady=(6, 0))
            self._search_wrap.pack_forget()
            self._search_wrap.pack(side="left", fill="x", expand=True)
            self.search_entry.pack_configure(fill="x", expand=True)

    def _layout_actions(self):
        bar = self._actions_bar
        status = self._status_col
        footer = self._footer
        left_need = 0
        for child in bar.winfo_children():
            left_need += child.winfo_reqwidth() + 8
        beside = left_need + status.winfo_reqwidth() + 12 <= footer.winfo_width()
        if beside == self._status_beside and status.winfo_ismapped():
            return
        self._status_beside = beside
        status.pack_forget()
        if beside:
            status.pack(in_=bar, side="right")
        else:
            status.pack(in_=footer, anchor="e", pady=(6, 0))

    def runner_label(self, slot: str | None = None) -> str:
        """Display name for a runner slot ('lmb' or 'vodka'), based on what is in its folder."""
        slot = slot or self.active_runner
        if slot == "vodka":
            return detect_runner_label(self.saved_vodka_dir, "VODKA")
        return detect_runner_label(self.saved_lmb_dir or str(self.lmb_dir), "LMB")

    def _refresh_runner_ui(self):
        self.path_label.configure(text=str(self.lmb_dir))
        has_lmb = bool(self.saved_lmb_dir and Path(self.saved_lmb_dir).is_dir())
        has_vodka = bool(self.saved_vodka_dir and Path(self.saved_vodka_dir).is_dir())
        self.lmb_switch_btn.configure(text=self.runner_label("lmb"))
        self.vodka_switch_btn.configure(text=self.runner_label("vodka"))
        if self.active_runner == "vodka":
            self.lmb_switch_btn.configure(bg=CARD, fg=MUTED if has_lmb else EDGE, activebackground=CAP)
            self.vodka_switch_btn.configure(bg=ACCENT, fg="#0b1020", activebackground=ACCENT)
        else:
            self.lmb_switch_btn.configure(bg=ACCENT, fg="#0b1020", activebackground=ACCENT)
            self.vodka_switch_btn.configure(bg=CARD, fg=MUTED if has_vodka else EDGE, activebackground=CAP)

    def switch_runner(self, target: str):
        if target == "vodka":
            if not self.saved_vodka_dir or not Path(self.saved_vodka_dir).is_dir():
                messagebox.showinfo(
                    "Second Runner Not Set",
                    "Set your second runner folder (e.g. VODKA) in 'Setup / Folders…' first.",
                )
                return
            self.active_runner = "vodka"
            self.lmb_dir = Path(self.saved_vodka_dir)
        else:
            if not self.saved_lmb_dir or not Path(self.saved_lmb_dir).is_dir():
                messagebox.showinfo("Main Runner Not Set", "Set your main runner folder in 'Setup / Folders…' first.")
                return
            self.active_runner = "lmb"
            self.lmb_dir = Path(self.saved_lmb_dir)
        self.cfg["active_runner"] = self.active_runner
        save_config(self.cfg)
        self._refresh_runner_ui()
        self.refresh()

    def _schedule_studio_update_check(self):
        if not self.winfo_exists():
            return
        if self.grab_current() is not None:
            self.after(500, self._schedule_studio_update_check)
            return
        threading.Thread(target=self._studio_update_worker, daemon=True).start()

    def _studio_update_worker(self):
        try:
            result = fetch_latest_studio_release()
        except Exception:
            result = {"ok": False, "reason": "Could not check for a VISE Mod Studio update"}
        try:
            self.after(0, lambda: self._on_studio_update_check(result))
        except tk.TclError:
            pass

    def _on_studio_update_check(self, result: dict):
        if not self.winfo_exists() or not result.get("ok") or not result.get("newer"):
            return
        self.studio_release = result
        latest = normalize_version(str(result.get("version") or ""))
        self.studio_update_label.configure(text=f"Update Available for VISE Mod Studio {latest}")
        self._place_studio_update_button()
        self._queue_studio_update_place()
        _bind_tooltip(self.studio_update_label, f"VISE Mod Studio {latest} is available. Click to install it.")
        self.prompt_studio_update()

    def _queue_studio_update_place(self):
        if not self.winfo_exists() or getattr(self, "_studio_update_place_job", None):
            return
        self._studio_update_place_job = self.after_idle(self._run_studio_update_place)

    def _run_studio_update_place(self):
        self._studio_update_place_job = None
        self._place_studio_update_button()

    def _place_studio_update_button(self):
        if getattr(self, "_placing_studio_update", False):
            return
        btn = getattr(self, "studio_update_label", None)
        if btn is None or not self.winfo_exists() or getattr(self, "_filter_bar", None) is None:
            return
        text = str(btn.cget("text") or "").strip()
        if not text:
            btn.place_forget()
            if getattr(self, "_studio_update_row", None) is not None:
                self._studio_update_row.pack_forget()
            return
        self._placing_studio_update = True
        try:
            self.update_idletasks()
            header = self._header_bar
            actions = self._header_actions
            btn_w = btn.winfo_reqwidth()
            header_w = header.winfo_width()
            left_edge = 0
            for widget in (self.app_version_label, self.version_label, self.vise_version_btn):
                if widget.winfo_ismapped():
                    left_edge = max(left_edge, widget.winfo_rootx() + widget.winfo_width() - header.winfo_rootx())
            right_edge = actions.winfo_rootx() - header.winfo_rootx()
            gap_left = left_edge + 16
            gap_right = right_edge - 16
            center = header_w / 2
            half = btn_w / 2
            fits = header_w > 1 and (center - half) >= gap_left and (center + half) <= gap_right
            if fits:
                btn.place_forget()
                if self._studio_update_row.winfo_ismapped():
                    self._studio_update_row.pack_forget()
                    self.update_idletasks()
                x = header.winfo_rootx() - self.winfo_rootx() + center
                y = header.winfo_rooty() - self.winfo_rooty() + header.winfo_height() / 2
                btn.place(x=x, y=y, anchor="center")
                btn.lift()
                return
            btn.place_forget()
            self._studio_update_row.pack_propagate(False)
            self._studio_update_row.configure(height=max(btn.winfo_reqheight() + 4, 28))
            if not self._studio_update_row.winfo_ismapped():
                self._studio_update_row.pack(fill="x", padx=18, pady=(0, 6), before=self._filter_bar)
            self.update_idletasks()
            btn.place(in_=self._studio_update_row, relx=0.5, rely=0.5, anchor="center")
            btn.lift()
        finally:
            self._placing_studio_update = False
            self._sync_minsize()

    def prompt_studio_update(self):
        release = self.studio_release or {}
        if not release.get("newer") or self._studio_update_running:
            return
        latest = normalize_version(str(release.get("version") or ""))
        if not getattr(sys, "frozen", False):
            if messagebox.askyesno(
                "VISE Mod Studio Update",
                f"VISE Mod Studio {latest} is available.\nYou have v{APP_VERSION}.\n\nOpen the release page?",
                parent=self,
            ):
                webbrowser.open(str(release.get("page_url") or f"https://github.com/{STUDIO_REPO}/releases/latest"))
            return
        if not messagebox.askyesno(
            "VISE Mod Studio Update",
            f"VISE Mod Studio {latest} is available.\nYou have v{APP_VERSION}.\n\nDownload and install it now? The app will close and reopen.",
            parent=self,
        ):
            return
        self._studio_update_running = True
        self.studio_update_label.configure(text=f"Downloading {latest}…")
        self._place_studio_update_button()
        threading.Thread(target=self._studio_install_worker, args=(release,), daemon=True).start()

    def _studio_install_worker(self, release: dict):
        def progress(done: int, total: int):
            if total <= 0:
                return
            pct = min(100, int(done * 100 / total))
            try:
                self.after(0, lambda: (self.studio_update_label.configure(text=f"Downloading {pct}%"), self._place_studio_update_button()))
            except tk.TclError:
                pass

        try:
            staged = stage_studio_update(release, progress=progress)
            error = ""
        except Exception as exc:
            staged = None
            error = str(exc) or "The update could not be downloaded."
        try:
            self.after(0, lambda: self._finish_studio_update(staged, error))
        except tk.TclError:
            pass

    def _finish_studio_update(self, staged: Path | None, error: str):
        self._studio_update_running = False
        if not self.winfo_exists():
            return
        latest = normalize_version(str((self.studio_release or {}).get("version") or ""))
        if error or staged is None:
            self.studio_update_label.configure(text=f"Update Available for VISE Mod Studio {latest}")
            self._place_studio_update_button()
            messagebox.showerror("VISE Mod Studio Update", error or "The update could not be installed.", parent=self)
            return
        try:
            launch_studio_update_helper(staged)
        except Exception as exc:
            self.studio_update_label.configure(text=f"Update Available for VISE Mod Studio {latest}")
            self._place_studio_update_button()
            messagebox.showerror("VISE Mod Studio Update", str(exc), parent=self)
            return
        self._on_close()

    def check_mod_updates(self):
        if getattr(self, "_update_check_running", False):
            return
        self.refresh(check_misplaced=False)
        self._update_check_running = True
        self.update_check_btn.configure(text="Checking…", state="disabled")
        mods = [dict(m) for m in self.all_mods]
        threading.Thread(target=self._mod_update_worker, args=(mods,), daemon=True).start()

    def _mod_update_worker(self, mods: list[dict]):
        try:
            result = check_installed_mod_updates(mods)
        except Exception:
            result = {"updates": [], "unchecked": [], "current": 0, "checked": 0, "error": True}
        try:
            self.after(0, lambda: self._on_mod_update_check(result))
        except tk.TclError:
            pass

    def _on_mod_update_check(self, result: dict):
        self._update_check_running = False
        if not self.winfo_exists():
            return
        self.update_check_btn.configure(text="Check Updates", state="normal")
        if result.get("error"):
            messagebox.showerror("Mod Updates", "The update check could not finish.", parent=self)
            return
        self._store_available_updates(result)
        self.apply_filter()
        ModUpdatesDialog(self, result)

    def _store_available_updates(self, result: dict):
        marks: dict[str, dict] = {}
        for item in result.get("updates") or []:
            url = str(item.get("url") or item.get("page_url") or "").strip().lower()
            if not url:
                continue
            marks[url] = {
                "latest": str(item.get("latest") or "").strip(),
                "files": [str(name).lower() for name in item.get("files") or []],
            }
        self.available_updates = marks
        self._refresh_update_notice()

    def _latest_update_for(self, mod: dict) -> str:
        url = str(mod.get("url") or "").strip().lower()
        mark = self.available_updates.get(url) if url else None
        if not mark:
            name = str(mod.get("name") or "").lower()
            for item in self.available_updates.values():
                if name and name in item.get("files", []):
                    mark = item
                    break
        if not mark:
            return ""
        latest = str(mark.get("latest") or "")
        installed = str(mod.get("version") or "")
        if url:
            installed = _highest_version([
                str(item.get("version") or "")
                for item in self.all_mods
                if str(item.get("url") or "").strip().lower() == url
            ]) or installed
        installed_key = mod_version_key(installed)
        latest_key = mod_version_key(latest)
        if installed_key and latest_key and latest_key > installed_key:
            return latest
        return ""

    def _refresh_update_notice(self):
        if getattr(self, "_update_check_running", False):
            return
        self.update_check_btn.configure(
            text="Check Updates", bg=CAP, fg=FG, activebackground=EDGE, activeforeground=FG, state="normal"
        )

    def _refresh_version_badge(self):
        ver = read_lmb_version(self.lmb_dir)
        if ver:
            self.version_label.configure(text=f"{self.runner_label()} {normalize_version(ver)}")
            self.version_label.pack(side="left", padx=(10, 0), pady=(3, 0))
        else:
            self.version_label.pack_forget()
        vver = read_vise_version(self.lmb_dir)
        if vver:
            self.vise_version_btn.configure(text=f"VISE {normalize_version(vver)}")
            self.vise_version_btn.pack(side="left", padx=(6, 0), pady=(3, 0))
        else:
            self.vise_version_btn.pack_forget()
        self._relayout_main()
        self._place_studio_update_button()

    def _refresh_health_badge(self):
        checks = run_health_checks(self.lmb_dir, self.all_mods, self.misplaced, self.duplicates)
        errs = sum(1 for c in checks if c["level"] == "ERR")
        warns = sum(1 for c in checks if c["level"] == "WARN")
        if errs:
            self.health_btn.configure(text=f"Health ({errs} err)", bg="#3d1e22", fg=RED)
        elif warns:
            self.health_btn.configure(text=f"Health ({warns} warn)", bg="#382c18", fg=AMBER)
        else:
            self.health_btn.configure(text="Health OK", bg="#1b3026", fg=GREEN)
        self._relayout_main()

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
        core_count = sum(1 for m in self.all_mods if m.get("core") and not m.get("misplaced"))
        if self.hide_core:
            self.hide_core_btn.configure(
                text=f"Core Hidden ({core_count})" if core_count else "Core Hidden",
                bg=CYAN, fg="#0b1020", activebackground=CYAN,
            )
        else:
            self.hide_core_btn.configure(
                text="Hide Core",
                bg=PANEL, fg=MUTED, activebackground=CAP,
            )

    def toggle_hide_core(self):
        self.hide_core = not self.hide_core
        self.cfg["hide_core"] = self.hide_core
        save_config(self.cfg)
        self._refresh_filter_styles()
        self.apply_filter()

    def set_filter(self, val: str):
        self.filter_var.set(val)
        self._refresh_filter_styles()
        self.apply_filter()

    @staticmethod
    def find_runner_launcher(runner_dir: Path) -> Path | None:
        """Locate the launcher executable for LMB, VODKA, or any other VISE runner."""
        for known in ("larp-launcher.exe", "vodka-launcher.exe"):
            cand = runner_dir / known
            if cand.is_file():
                return cand
        try:
            exes = sorted(
                (p for p in runner_dir.iterdir() if p.is_file() and p.suffix.lower() == ".exe"),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            return None
        skip_prefixes = ("unins", "uninstall", "vc_redist", "crash")
        usable = [
            p for p in exes
            if not p.name.lower().startswith(skip_prefixes)
            and p.name.lower() != "vise mod studio.exe"
        ]
        # Prefer any *launcher*.exe for custom/other VISE runners
        for p in usable:
            if "launcher" in p.name.lower():
                return p
        for fallback in ("vodka.exe", "larp.exe"):
            for p in usable:
                if p.name.lower() == fallback:
                    return p
        return usable[0] if len(usable) == 1 else None

    def launch_runner(self):
        launcher = self.find_runner_launcher(self.lmb_dir)
        if not launcher:
            messagebox.showerror(
                "Launcher Not Found",
                f"Could not find a launcher executable in:\n{self.lmb_dir}",
            )
            return
        target = os.path.normcase(str(launcher.resolve()))
        if any(os.path.normcase(img) == target for img in list_running_images()):
            messagebox.showinfo(
                "Launcher Already Running",
                f"{launcher.name} is already running.\nCheck your taskbar for its window.",
            )
            return
        try:
            subprocess.Popen([str(launcher)], cwd=str(self.lmb_dir))
            self.detail_label.configure(text=f"Started {launcher.name}")
        except Exception as exc:
            messagebox.showerror("Launch Failed", f"Could not start {launcher.name}:\n{exc}")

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

    def _find_existing_mod_info(self, dst: Path) -> tuple[Path | None, str]:
        """Return (existing_path, version_str) checking exact match AND canonical versioned duplicates."""
        candidates = [dst]
        if dst.parent.name.lower() != ".disabled":
            candidates.append(dst.parent / ".disabled" / dst.name)
        existing = next((c for c in candidates if c.is_file()), None)
        if not existing:
            # Also match versioned/copy filenames like home-makeup.asi vs home-makeup-1.3.0.asi
            target_key = canonical_mod_key(dst.name)
            scan_dirs = [dst.parent]
            if dst.parent.name.lower() != ".disabled":
                scan_dirs.append(dst.parent / ".disabled")
            matches: list[Path] = []
            for sd in scan_dirs:
                if not sd.is_dir():
                    continue
                try:
                    for item in sorted(sd.iterdir(), key=lambda x: x.name.lower()):
                        if item.is_file() and canonical_mod_key(item.name) == target_key:
                            matches.append(item)
                except OSError:
                    continue
            if matches:
                # Prefer an enabled match over a disabled one
                existing = next((m for m in matches if m.parent == dst.parent), matches[0])
        if not existing:
            return None, ""
        vise_ver = read_vise_version(self.lmb_dir)
        cache = load_mod_versions_cache(self.lmb_dir)
        comps = find_companions(existing, dst.parent)
        m = {
            "name": existing.name,
            "stem": existing.stem,
            "core": existing.name.lower() in CORE_PLUGINS,
            "main": existing,
            "companions": comps,
        }
        ver, _ = detect_mod_version(m, vise_ver, cache, versions_cache_mtime_ns(self.lmb_dir))
        return existing, ver

    def _detect_incoming_version(self, fname: str, raw_bytes: bytes | None, zip_ver: str = "") -> str:
        ext = Path(fname).suffix.lower()
        if raw_bytes is not None and ext in {".asi", ".dll"}:
            pe = read_pe_version_bytes(raw_bytes)
            if pe:
                return normalize_version(pe)
        if raw_bytes is not None and ext == ".luau":
            lv = read_luau_header_version(raw_bytes[:4096].decode("utf-8", errors="replace"))
            if lv:
                return lv
        fv = extract_version_from_name(fname)
        if fv:
            return fv
        return zip_ver

    @staticmethod
    def _drop_stale_disabled_copy(dst: Path):
        """Remove a same-named .disabled copy replaced by a fresh install (otherwise it can never be re-enabled)."""
        if dst.suffix.lower() not in MOD_EXTS or dst.parent.name.lower() == ".disabled":
            return
        stale = dst.parent / ".disabled" / dst.name
        try:
            if stale.is_file():
                stale.unlink()
        except OSError:
            pass

    def _record_installed_version(self, mod_name: str, version: str, source: str, display_name: str = "", url: str = ""):
        if not version and not display_name and not url:
            return
        cache = load_mod_versions_cache(self.lmb_dir)
        key = mod_name.lower()
        existing = cache.get(key) if isinstance(cache.get(key), dict) else {}
        entry = dict(existing)
        installed = find_installed_mod_path(self.lmb_dir, mod_name)
        # Installing a file records the version of that install, including over an older manual value.
        if version:
            entry["version"] = normalize_version(version)
            entry["source"] = source
        if display_name:
            entry["display_name"] = display_name.strip()
        if url:
            entry["url"] = url.strip()
        if installed:
            stamp_cache_entry(entry, installed)
        cache[key] = entry
        save_mod_versions_cache(self.lmb_dir, cache)

    def _warn_setup_required(self, source_name: str, exc: SetupExeRequiredError):
        messagebox.showwarning(
            "Installer Required",
            f"'{source_name}' can't be installed by drag & drop -- it needs its own setup program.\n\n"
            f"Extract it fully first, then run:\n{exc.setup_rel}\n\n"
            f"VISE Mod Studio didn't install any files from this package "
            f"(it has no standard plugins/mods/scripts layout).",
            parent=self,
        )

    def install_mod_paths(self, paths: list[str]):
        if not self.confirm_game_closed("Installing mods"):
            return
        bin_dir = get_mod_root(self.lmb_dir)
        installed: list[str] = []
        skipped: list[str] = []

        for raw_path in paths:
            src = Path(raw_path)
            ext = src.suffix.lower()
            if src.is_dir():
                doc_skips: list[str] = []
                try:
                    plan = plan_folder_install(src, self.lmb_dir, doc_skips)
                except SetupExeRequiredError as exc:
                    self._warn_setup_required(src.name, exc)
                    continue
                except Exception as exc:
                    skipped.append(f"{src.name}: {exc}")
                    continue
                if not plan:
                    skipped.append(f"{src.name}: empty folder")
                    continue

                folder_ver = extract_version_from_name(src.name)
                meta_texts: list[tuple[str, str]] = []
                for item in src.rglob("*"):
                    if item.is_file() and (item.name.lower() in _BUNDLE_META_NAMES or item.name.lower().endswith("_update.txt")):
                        try:
                            if item.stat().st_size <= 256 * 1024:
                                meta_texts.append((item.name, item.read_text(encoding="utf-8-sig", errors="replace")))
                        except OSError:
                            pass
                bundle_name, bundle_ver, bundle_url = extract_bundle_metadata(meta_texts)
                folder_ver = folder_ver or bundle_ver
                detected_name = bundle_name or extract_mod_name_from_source(src.name)
                rows: list[tuple[str, str, str]] = []
                updates: list[str] = []
                warnings: list[str] = []
                rel_written: list[str] = []
                mod_entries: list[tuple[str, str]] = []

                for src_file, dst in plan:
                    dl = dst.name.lower()
                    rel_src = str(src_file.relative_to(src))
                    rel_dst = str(dst.relative_to(self.lmb_dir))
                    if dl in PROTECTED_ROOT_DLLS and dst.exists():
                        rows.append(("Protected", rel_src, rel_dst))
                        warnings.append(f"Protected core file '{dst.name}' will be kept (not overwritten).")
                        continue
                    is_mod_bin = dst.suffix.lower() in {".asi", ".dll", ".luau"}
                    if is_mod_bin:
                        if dl in CORE_PLUGINS and dst.exists():
                            warnings.append(f"Folder contains core VISE plugin '{dst.name}' — overwriting may break VISE.")
                        old_path, old_ver = self._find_existing_mod_info(dst)
                        try:
                            member_bytes = src_file.read_bytes() if src_file.stat().st_size <= 64 * 1024 * 1024 else None
                        except OSError:
                            member_bytes = None
                        new_ver = self._detect_incoming_version(dst.name, member_bytes, folder_ver)
                        if old_path:
                            is_diff_name = old_path.name.lower() != dst.name.lower()
                            old_is_enabled = old_path.parent.name.lower() != ".disabled"
                            if is_diff_name and old_is_enabled:
                                ver_part = f" ({old_ver or 'installed'} → {new_ver})" if new_ver else ""
                                updates.append(f"{dst.name} duplicates active '{old_path.name}'{ver_part}")
                                rows.append(("Duplicate", rel_src, rel_dst))
                            elif old_ver and new_ver and old_ver != new_ver:
                                updates.append(f"{dst.name}: {old_ver} → {new_ver}")
                                rows.append(("Update", rel_src, rel_dst))
                            elif old_ver and new_ver:
                                updates.append(f"{dst.name}: reinstall {old_ver}")
                                rows.append(("Overwrite", rel_src, rel_dst))
                            elif new_ver:
                                updates.append(f"{dst.name}: installed → {new_ver}")
                                rows.append(("Update", rel_src, rel_dst))
                            else:
                                updates.append(f"{dst.name}: replaces existing file")
                                rows.append(("Overwrite", rel_src, rel_dst))
                        elif dl in CORE_PLUGINS:
                            rows.append(("Core Plugin", rel_src, rel_dst))
                        else:
                            rows.append(("New", rel_src, rel_dst))
                        mod_entries.append((dst.name, new_ver))
                    else:
                        status_lbl = "Overwrite" if dst.exists() else "New"
                        rows.append((status_lbl, rel_src, rel_dst))
                for doc in doc_skips:
                    rows.append(("Skip (doc)", doc, "—"))

                detected_ver = next((mv for _, mv in mod_entries if mv), folder_ver)
                _cache = load_mod_versions_cache(self.lmb_dir)
                _existing_url = next(
                    (str(_cache[mn.lower()].get("url") or "").strip() for mn, _ in mod_entries if isinstance(_cache.get(mn.lower()), dict) and _cache[mn.lower()].get("url")),
                    "",
                )
                dlg = InstallConfirmDialog(
                    self, f"{src.name}/", rows, updates, warnings,
                    detected_name=detected_name, detected_version=detected_ver,
                    detected_url=_existing_url or bundle_url,
                )
                if dlg.result == "cancel":
                    continue
                chosen_name = getattr(dlg, "mod_name", detected_name)
                chosen_ver = getattr(dlg, "mod_version", detected_ver)
                chosen_url = getattr(dlg, "mod_url", "")
                if dlg.result == "snapshot_install":
                    try:
                        create_mods_snapshot(self.lmb_dir, f"Before {src.name}", full_bin=False)
                    except Exception as exc:
                        messagebox.showerror("Snapshot Failed", f"Snapshot failed; install cancelled.\n\n{exc}", parent=self)
                        continue

                for src_file, dst in plan:
                    if dst.name.lower() in PROTECTED_ROOT_DLLS and dst.exists():
                        skipped.append(f"{dst.name} (protected core file kept)")
                        continue
                    try:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(src_file), str(dst))
                    except OSError as exc:
                        skipped.append(f"{dst.name}: {exc} (is the game running?)")
                        continue
                    self._drop_stale_disabled_copy(dst)
                    rel_str = str(dst.relative_to(self.lmb_dir))
                    installed.append(rel_str)
                    rel_written.append(rel_str)

                for mname, mver in mod_entries:
                    if mname.lower() in PROTECTED_ROOT_DLLS or mname.lower() in CORE_PLUGINS:
                        continue
                    final_ver = chosen_ver if chosen_ver and chosen_ver != detected_ver else (mver or chosen_ver)
                    ver_src = "manual" if (chosen_ver and chosen_ver != detected_ver) else ("folder name" if final_ver == folder_ver else "folder")
                    save_install_manifest(self.lmb_dir, mname, rel_written, source_archive=src.name, version=final_ver)
                    self._record_installed_version(mname, final_ver, ver_src, display_name=chosen_name, url=chosen_url)

            elif ext == ".zip":
                doc_skips: list[str] = []
                try:
                    plan = plan_zip_install(src, self.lmb_dir, doc_skips)
                except SetupExeRequiredError as exc:
                    self._warn_setup_required(src.name, exc)
                    continue
                except Exception as exc:
                    skipped.append(f"{src.name}: {exc}")
                    continue
                if not plan:
                    skipped.append(f"{src.name}: empty archive")
                    continue

                zip_ver = extract_version_from_name(src.name)
                rows: list[tuple[str, str, str]] = []
                updates: list[str] = []
                warnings: list[str] = []
                rel_written: list[str] = []
                mod_entries: list[tuple[str, str]] = []  # (mod_name, detected_ver)

                with zipfile.ZipFile(src, "r") as zf:
                    meta_texts = []
                    for zi in zf.infolist():
                        if zi.is_dir() or zi.file_size > 256 * 1024:
                            continue
                        bname = Path(zi.filename).name
                        if bname.lower() in _BUNDLE_META_NAMES or bname.lower().endswith("_update.txt"):
                            try:
                                meta_texts.append((bname, zf.read(zi.filename).decode("utf-8-sig", errors="replace")))
                            except Exception:
                                pass
                    bundle_name, bundle_ver, bundle_url = extract_bundle_metadata(meta_texts)
                    zip_ver = zip_ver or bundle_ver
                    detected_name = bundle_name or extract_mod_name_from_source(src.name)

                    for name, dst in plan:
                        dl = dst.name.lower()
                        rel_dst = str(dst.relative_to(self.lmb_dir))
                        if dl in PROTECTED_ROOT_DLLS and dst.exists():
                            rows.append(("Protected", name, rel_dst))
                            warnings.append(f"Protected core file '{dst.name}' will be kept (not overwritten).")
                            continue
                        is_mod_bin = dst.suffix.lower() in {".asi", ".dll", ".luau"}
                        if is_mod_bin:
                            if dl in CORE_PLUGINS and dst.exists():
                                warnings.append(f"Archive contains core VISE plugin '{dst.name}' — overwriting may break VISE.")
                            old_path, old_ver = self._find_existing_mod_info(dst)
                            try:
                                member_bytes = zf.read(name)
                            except Exception:
                                member_bytes = None
                            new_ver = self._detect_incoming_version(dst.name, member_bytes, zip_ver)
                            if old_path:
                                is_diff_name = old_path.name.lower() != dst.name.lower()
                                old_is_enabled = old_path.parent.name.lower() != ".disabled"
                                if is_diff_name and old_is_enabled:
                                    ver_part = f" ({old_ver or 'installed'} → {new_ver})" if new_ver else ""
                                    updates.append(f"{dst.name} duplicates active '{old_path.name}'{ver_part}")
                                    rows.append(("Duplicate", name, rel_dst))
                                elif old_ver and new_ver and old_ver != new_ver:
                                    updates.append(f"{dst.name}: {old_ver} → {new_ver}")
                                    rows.append(("Update", name, rel_dst))
                                elif old_ver and new_ver:
                                    updates.append(f"{dst.name}: reinstall {old_ver}")
                                    rows.append(("Overwrite", name, rel_dst))
                                elif new_ver:
                                    updates.append(f"{dst.name}: installed → {new_ver}")
                                    rows.append(("Update", name, rel_dst))
                                else:
                                    updates.append(f"{dst.name}: replaces existing file")
                                    rows.append(("Overwrite", name, rel_dst))
                            elif dl in CORE_PLUGINS:
                                rows.append(("Core Plugin", name, rel_dst))
                            else:
                                rows.append(("New", name, rel_dst))
                            mod_entries.append((dst.name, new_ver))
                        else:
                            status_lbl = "Overwrite" if dst.exists() else "New"
                            rows.append((status_lbl, name, rel_dst))
                    for doc in doc_skips:
                        rows.append(("Skip (doc)", doc, "—"))

                    detected_ver = next((mv for _, mv in mod_entries if mv), zip_ver)
                    _cache = load_mod_versions_cache(self.lmb_dir)
                    _existing_url = next(
                        (str(_cache[mn.lower()].get("url") or "").strip() for mn, _ in mod_entries if isinstance(_cache.get(mn.lower()), dict) and _cache[mn.lower()].get("url")),
                        "",
                    )
                    dlg = InstallConfirmDialog(
                        self, src.name, rows, updates, warnings,
                        detected_name=detected_name, detected_version=detected_ver,
                        detected_url=_existing_url or bundle_url,
                    )
                    if dlg.result == "cancel":
                        continue
                    chosen_name = getattr(dlg, "mod_name", detected_name)
                    chosen_ver = getattr(dlg, "mod_version", detected_ver)
                    chosen_url = getattr(dlg, "mod_url", "")
                    if dlg.result == "snapshot_install":
                        try:
                            create_mods_snapshot(self.lmb_dir, f"Before {src.stem}", full_bin=False)
                        except Exception as exc:
                            messagebox.showerror("Snapshot Failed", f"Snapshot failed; install cancelled.\n\n{exc}", parent=self)
                            continue

                    for name, dst in plan:
                        if dst.name.lower() in PROTECTED_ROOT_DLLS and dst.exists():
                            skipped.append(f"{dst.name} (protected core file kept)")
                            continue
                        try:
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            with zf.open(name) as zin, open(dst, "wb") as zout:
                                shutil.copyfileobj(zin, zout)
                        except OSError as exc:
                            skipped.append(f"{dst.name}: {exc} (is the game running?)")
                            continue
                        self._drop_stale_disabled_copy(dst)
                        rel_str = str(dst.relative_to(self.lmb_dir))
                        installed.append(rel_str)
                        rel_written.append(rel_str)

                # Save install manifest & cache detected version for each mod binary in the archive
                for mname, mver in mod_entries:
                    if mname.lower() in PROTECTED_ROOT_DLLS or mname.lower() in CORE_PLUGINS:
                        continue
                    final_ver = chosen_ver if chosen_ver and chosen_ver != detected_ver else (mver or chosen_ver)
                    ver_src = "manual" if (chosen_ver and chosen_ver != detected_ver) else ("zip filename" if final_ver == zip_ver else "archive")
                    save_install_manifest(self.lmb_dir, mname, rel_written, source_archive=src.name, version=final_ver)
                    self._record_installed_version(mname, final_ver, ver_src, display_name=chosen_name, url=chosen_url)

            elif ext in {".asi", ".dll", ".luau"}:
                dl = src.name.lower()
                folder_map = {".asi": bin_dir / "plugins", ".dll": bin_dir / "mods", ".luau": bin_dir / "scripts"}
                dst_dir = folder_map[ext]
                dst = dst_dir / src.name
                rel_dst = str(dst.relative_to(self.lmb_dir))

                if dl in PROTECTED_ROOT_DLLS and dst.exists():
                    skipped.append(f"{src.name} (protected core file kept)")
                    continue

                old_path, old_ver = self._find_existing_mod_info(dst)
                try:
                    raw_bytes = src.read_bytes() if src.stat().st_size <= 64 * 1024 * 1024 else None
                except OSError:
                    raw_bytes = None
                new_ver = self._detect_incoming_version(src.name, raw_bytes, "")

                updates = []
                warnings = []
                if dl in CORE_PLUGINS and dst.exists():
                    warnings.append(f"'{src.name}' is a core VISE plugin — overwriting may break VISE.")
                if old_path:
                    is_diff_name = old_path.name.lower() != dst.name.lower()
                    old_is_enabled = old_path.parent.name.lower() != ".disabled"
                    if is_diff_name and old_is_enabled:
                        ver_part = f" ({old_ver or 'installed'} → {new_ver})" if new_ver else ""
                        updates.append(f"{src.name} duplicates active '{old_path.name}'{ver_part}")
                    elif old_ver and new_ver and old_ver != new_ver:
                        updates.append(f"{src.name}: {old_ver} → {new_ver}")
                    elif old_ver and new_ver:
                        updates.append(f"{src.name}: reinstall {old_ver}")
                    elif new_ver:
                        updates.append(f"{src.name}: installed → {new_ver}")
                    else:
                        updates.append(f"{src.name}: replaces existing file")

                dlg_shown = False
                chosen_name = ""
                chosen_ver = new_ver
                if updates or warnings:
                    is_dup_loose = bool(old_path and old_path.name.lower() != dst.name.lower() and old_path.parent.name.lower() != ".disabled")
                    action_lbl = "Duplicate" if is_dup_loose else ("Update" if old_path and new_ver and old_ver != new_ver else ("Overwrite" if old_path else "Core Plugin"))
                    cache = load_mod_versions_cache(self.lmb_dir)
                    old_entry = cache.get(old_path.name.lower()) if old_path else None
                    detected_name = (
                        str(old_entry.get("display_name") or "").strip()
                        if isinstance(old_entry, dict)
                        else ""
                    ) or extract_mod_name_from_source(src.name)
                    detected_url = (
                        str(old_entry.get("url") or "").strip()
                        if isinstance(old_entry, dict)
                        else ""
                    )
                    dlg = InstallConfirmDialog(
                        self, src.name, [(action_lbl, src.name, rel_dst)], updates, warnings,
                        detected_name=detected_name, detected_version=new_ver,
                        detected_url=detected_url,
                    )
                    dlg_shown = True
                    if dlg.result == "cancel":
                        continue
                    chosen_name = getattr(dlg, "mod_name", detected_name)
                    chosen_ver = getattr(dlg, "mod_version", new_ver)
                    chosen_url = getattr(dlg, "mod_url", "")
                    if dlg.result == "snapshot_install":
                        try:
                            create_mods_snapshot(self.lmb_dir, f"Before {src.stem}", full_bin=False)
                        except Exception as exc:
                            messagebox.showerror("Snapshot Failed", f"Snapshot failed; install cancelled.\n\n{exc}", parent=self)
                            continue

                try:
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(src), str(dst))
                except OSError as exc:
                    skipped.append(f"{src.name}: {exc} (is the game running?)")
                    continue
                self._drop_stale_disabled_copy(dst)
                installed.append(rel_dst)
                if dl not in CORE_PLUGINS and dl not in PROTECTED_ROOT_DLLS:
                    edited_ver = bool(dlg_shown and chosen_ver and chosen_ver != new_ver)
                    final_ver = chosen_ver if edited_ver else new_ver
                    save_install_manifest(self.lmb_dir, src.name, [rel_dst], source_archive=src.name, version=final_ver)
                    if dlg_shown:
                        ver_src = "manual" if edited_ver else "filename"
                        self._record_installed_version(src.name, final_ver, ver_src, display_name=chosen_name, url=chosen_url)
                    elif final_ver and not (raw_bytes and ext in {".asi", ".dll"} and read_pe_version_bytes(raw_bytes)):
                        self._record_installed_version(src.name, final_ver, "filename")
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
                "manifest_extras": [],
                "version": read_pe_version(src) if src.suffix.lower() in {".asi", ".dll"} else "",
                "version_source": "PE header" if src.suffix.lower() in {".asi", ".dll"} else "",
                "base_dir": src.parent,
                "disabled_dir": src.parent / ".disabled",
                "size": path_size(src),
            })
        self.duplicates = scan_duplicate_mods(self.all_mods)
        self.duplicate_paths = {
            m["main"].resolve()
            for g in self.duplicates
            for m in g["mods"]
        }
        for m in self.all_mods:
            m["is_dup"] = not m.get("misplaced") and m["main"].resolve() in self.duplicate_paths
        self.active_profile = self._detect_active_profile()
        self._refresh_version_badge()
        self._refresh_filter_styles()
        self._refresh_health_badge()
        self.apply_filter()
        if check_misplaced:
            if self.misplaced:
                self.after(150, self.warn_misplaced_files)
            elif self.duplicates:
                self.after(150, self.warn_duplicate_mods)

    def warn_duplicate_mods(self):
        if not self.duplicates:
            return
        lines: list[str] = []
        to_disable: list[dict] = []
        for g in self.duplicates:
            mods_desc = []
            for idx, m in enumerate(g["mods"]):
                try:
                    dt = datetime.fromtimestamp(m["main"].stat().st_mtime).strftime("%Y-%m-%d %H:%M")
                except OSError:
                    dt = "?"
                ver_s = f", {m['version']}" if m.get("version") else ""
                keep_note = " [keep]" if idx == 0 else " [older — disable]"
                mods_desc.append(f"      - {m['name']} ({format_size(m['size'])}{ver_s}, {dt}){keep_note}")
                if idx > 0:
                    to_disable.append(m)
            lines.append(f"  • {g['reason']}:\n" + "\n".join(mods_desc))
        if not messagebox.askyesno(
            "Duplicate Mods Detected",
            f"Found {len(self.duplicates)} duplicate active mod group(s):\n\n"
            + "\n\n".join(lines)
            + "\n\nMove the older duplicate(s) to .disabled\\ now?",
            icon="warning",
            parent=self,
        ):
            return
        if not self.confirm_game_closed("Disabling duplicate mods"):
            return
        moved, errors = 0, []
        for m in to_disable:
            try:
                m["disabled_dir"].mkdir(parents=True, exist_ok=True)
                dst = m["disabled_dir"] / m["main"].name
                if dst.exists():
                    errors.append(f"{m['name']}: already exists in .disabled\\")
                    continue
                shutil.move(str(m["main"]), str(dst))
                moved += 1
            except Exception as exc:
                errors.append(f"{m['name']}: {exc}")
        msg = f"Disabled {moved} older duplicate file(s)."
        if errors:
            msg += "\n\nSkipped:\n" + "\n".join(f"  • {e}" for e in errors)
        messagebox.showinfo("Duplicates Handled", msg, parent=self)
        self.refresh(check_misplaced=False)

    def warn_misplaced_files(self):
        if not self.misplaced:
            if self.duplicates:
                self.after(100, self.warn_duplicate_mods)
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
            if self.duplicates:
                self.after(100, self.warn_duplicate_mods)
            return
        if not self.confirm_game_closed("Moving misplaced files"):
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
        if self.duplicates:
            self.after(100, self.warn_duplicate_mods)

    def apply_filter(self):
        f = self.filter_var.get()
        q = self.search_var.get().strip().lower()
        items = []
        for m in self.all_mods:
            is_mis = bool(m.get("misplaced"))
            if self.hide_core and m.get("core") and not is_mis:
                continue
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
            latest = self._latest_update_for(m)
            if q and q not in m["name"].lower() and q not in m.get("display_name", "").lower() and q not in m.get("version", "").lower() and q not in latest.lower() and not any(q in c.name.lower() for c in m["companions"]):
                continue
            items.append(m)

        if self.sort_col == "name":
            items.sort(key=lambda m: (m.get("display_name") or m["name"]).lower(), reverse=not self.sort_asc)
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
        elif self.sort_col == "version":
            with_ver = [m for m in items if m.get("version")]
            without_ver = [m for m in items if not m.get("version")]
            with_ver.sort(
                key=lambda m: (version_sort_key(m["version"]), m["name"].lower()),
                reverse=not self.sort_asc,
            )
            without_ver.sort(key=lambda m: m["name"].lower())
            items = with_ver + without_ver
        elif self.sort_col == "installed":
            items.sort(key=lambda m: m.get("installed_ts", 0.0), reverse=not self.sort_asc)
        self.visible_mods = items
        self.tree.delete(*self.tree.get_children())
        for idx, m in enumerate(items):
            latest = self._latest_update_for(m)
            ver_txt = m.get("version") or "—"
            if latest:
                ver_txt = f"{ver_txt} → {normalize_version(latest)}"
            is_dup = m.get("is_dup", False)
            dname = m.get("display_name", "")
            name_txt = f"{dname}  ({m['name']})" if dname and dname.lower() != m["stem"].lower() else m["name"]
            if m.get("misplaced"):
                status_text, page_txt, tag = "Misplaced", m.get("target_hint", "Wrong folder"), "misplaced"
            else:
                status_text = m["status"] + (" (Dup)" if is_dup else (" (Core)" if m["core"] else ""))
                if latest:
                    status_text = "Update"
                page_txt = ""
                if is_dup:
                    tag = "duplicate"
                elif latest:
                    tag = "update"
                else:
                    tag = "core" if m["core"] else ("enabled" if m["status"] == "Enabled" else "disabled")
            self.tree.insert("", "end", iid=str(idx), tags=(tag,), values=(
                status_text, name_txt, m["kind"], ver_txt, m.get("installed_date") or "—", page_txt
            ))
        self._autofit_columns()
        self.after_idle(self._sync_page_buttons)

        enabled_count = sum(1 for m in self.all_mods if m["status"] == "Enabled")
        disabled_count = sum(1 for m in self.all_mods if m["status"] == "Disabled")
        mis_count = len(self.misplaced)
        dup_count = len(self.duplicates)
        summary_parts = [f"{enabled_count} enabled", f"{disabled_count} disabled"]
        if self.active_profile:
            summary_parts.insert(0, f"Profile: {self.active_profile}")
        if dup_count:
            summary_parts.append(f"{dup_count} duplicate")
        if mis_count:
            summary_parts.append(f"{mis_count} misplaced")
        update_count = len({
            str(m.get("url") or m.get("name") or "").lower()
            for m in self.all_mods
            if self._latest_update_for(m)
        })
        if update_count:
            summary_parts.append("1 update" if update_count == 1 else f"{update_count} updates")
        self.count_label.configure(
            text="  •  ".join(summary_parts),
            fg=RED if (mis_count or dup_count) else (AMBER if update_count else MUTED),
        )
        self._relayout_main()
        self._refresh_update_notice()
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
            self.detail_label.configure(text=DETAIL_HINT)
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
        man_extras = m.get("manifest_extras", [])
        man_txt = f" + {len(man_extras)} manifest file(s)" if man_extras else ""
        ver_txt = f"  •  {m['version']} ({m['version_source']})" if m.get("version") else ""
        core_txt = "  [Core VISE plugin]" if m["core"] else ""
        self.detail_label.configure(text=f"{m['main']}{comp_txt}{man_txt}{ver_txt}{core_txt}")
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
        if not self.confirm_game_closed("Enabling or disabling mods"):
            return
        errors = [e for m in selected if (e := move_mod_file(m, enable=m["status"] != "Enabled"))]
        if errors:
            messagebox.showerror("Some moves failed", "\n".join(errors) + "\n\nMake sure the game is closed.")
        self.refresh(check_misplaced=False)

    def uninstall_selected(self):
        selected = self._selected_mods()
        if not selected:
            messagebox.showinfo("No selection", "Select one or more mods first.")
            return
        targets: list[Path] = []
        per_mod_targets: dict[str, list[Path]] = {}
        for m in selected:
            other_claimed = get_other_manifest_files(self.lmb_dir, m["name"])
            m_list: list[Path] = [m["main"]] + list(m["companions"])
            for ep in m.get("manifest_extras", []):
                try:
                    if ep.resolve() not in other_claimed:
                        m_list.append(ep)
                except OSError:
                    pass
            per_mod_targets[m["name"]] = m_list
            targets.extend(m_list)
        # Deduplicate preserving order
        seen = set()
        uniq = []
        for t in targets:
            if t not in seen:
                seen.add(t)
                uniq.append(t)
        if not self.confirm_game_closed("Uninstalling mods"):
            return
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

        cache = load_mod_versions_cache(self.lmb_dir)
        cache_dirty = False

        if self.use_trash_var.get():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            for m in selected:
                m_targets = per_mod_targets.get(m["name"], [m["main"]] + m["companions"])
                safe_bucket = re.sub(r"[^a-zA-Z0-9._-]+", "_", m["name"])
                bucket = self.lmb_dir / ".mod-trash" / f"{stamp}_{safe_bucket}"
                suffix_n = 2
                while bucket.exists():
                    bucket = self.lmb_dir / ".mod-trash" / f"{stamp}_{safe_bucket}_{suffix_n}"
                    suffix_n += 1
                bucket.mkdir(parents=True, exist_ok=True)
                records = []
                manifest_stored = ""
                failed = False
                try:
                    for i, p in enumerate(m_targets):
                        if not p.exists():
                            continue
                        stored_name = f"{i}_{p.name}"
                        shutil.move(str(p), str(bucket / stored_name))
                        records.append({"stored": stored_name, "original": str(p)})
                    mp = _manifest_path(self.lmb_dir, m["name"])
                    if mp.is_file():
                        manifest_stored = "_manifest.json"
                        shutil.move(str(mp), str(bucket / manifest_stored))
                except Exception as exc:
                    failed = True
                    messagebox.showerror(
                        "Error",
                        f"Uninstall failed for {m['name']}:\n{exc}\n\n"
                        f"{len(records)} item(s) already moved are recoverable from Backup Trash.\n"
                        "Make sure the game is closed.",
                    )
                finally:
                    if records or manifest_stored:
                        meta_obj = {
                            "name": m["name"],
                            "kind": m["kind"],
                            "version": m.get("version", ""),
                            "removed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "items": records,
                        }
                        if manifest_stored:
                            meta_obj["manifest"] = manifest_stored
                        (bucket / "_meta.json").write_text(json.dumps(meta_obj, indent=2), encoding="utf-8")
                    else:
                        shutil.rmtree(bucket, ignore_errors=True)
                key = m["name"].lower()
                if not failed and key in cache and cache[key].get("source") != "manual":
                    del cache[key]
                    cache_dirty = True
        else:
            for p in uniq:
                try:
                    if p.is_dir():
                        shutil.rmtree(p)
                    elif p.exists():
                        p.unlink()
                except Exception as exc:
                    messagebox.showerror("Error", f"Delete failed for {p.name}:\n{exc}")
            for m in selected:
                delete_install_manifest(self.lmb_dir, m["name"])
                key = m["name"].lower()
                if key in cache and cache[key].get("source") != "manual":
                    del cache[key]
                    cache_dirty = True

        if cache_dirty:
            save_mod_versions_cache(self.lmb_dir, cache)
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
            if m.get("url"):
                menu.add_command(label="Open Mod Page", command=lambda u=m["url"]: self._open_mod_url(u))
            menu.add_separator()
            menu.add_command(label="Edit Mod Info…", command=lambda mod=m: self.edit_mod_info(mod))
            if m.get("version_source") == "manual":
                menu.add_command(label="Clear Manual Version", command=lambda mod=m: self.clear_mod_version(mod))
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

    def _open_mod_url(self, url: str):
        u = (url or "").strip()
        if not u:
            return
        if not re.match(r"^https?://", u, re.IGNORECASE):
            u = "https://" + u
        webbrowser.open(u)

    def edit_mod_info(self, mod: dict, focus_field: str = "name"):
        dlg = tk.Toplevel(self)
        dlg.title(f"Edit Mod Info — {mod['name']}")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()

        body = tk.Frame(dlg, bg=BG, padx=18, pady=14)
        body.pack(fill="both", expand=True)

        tk.Label(
            body, text=mod["name"], bg=BG, fg=FG,
            font=("Segoe UI", 11, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 10))

        name_var = tk.StringVar(value=mod.get("display_name", ""))
        ver_var = tk.StringVar(value=mod.get("version", ""))
        url_var = tk.StringVar(value=mod.get("url", ""))

        def _row(label_text: str, var: tk.StringVar) -> tk.Entry:
            tk.Label(body, text=label_text, bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w").pack(fill="x", pady=(4, 2))
            e = tk.Entry(
                body, textvariable=var, width=52, bg=CARD, fg=FG,
                insertbackground=FG, relief="flat", font=("Segoe UI", 10),
                highlightthickness=1, highlightbackground=EDGE, highlightcolor=ACCENT,
            )
            e.pack(fill="x", ipady=4, pady=(0, 4))
            return e

        e_name = _row("Mod Name (leave blank to use filename):", name_var)
        e_ver = _row("Version (leave blank to clear):", ver_var)
        e_url = _row("Mod Page / URL (optional):", url_var)
        tk.Label(
            body, text="GitHub links work best for update checks.",
            bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w",
        ).pack(fill="x", pady=(0, 4))

        def _save(*_args):
            cache = load_mod_versions_cache(self.lmb_dir)
            key = mod["name"].lower()
            entry = dict(cache.get(key)) if isinstance(cache.get(key), dict) else {}

            n_val = name_var.get().strip()
            if n_val:
                entry["display_name"] = n_val
            else:
                entry.pop("display_name", None)

            v_val = ver_var.get().strip()
            if v_val:
                if v_val != (mod.get("version") or ""):
                    entry["version"] = normalize_version(v_val)
                    entry["source"] = "manual"
                stamp_cache_entry(entry, mod["main"])
            else:
                entry.pop("version", None)
                entry.pop("source", None)
                entry.pop("file_size", None)
                entry.pop("file_mtime_ns", None)

            u_val = url_var.get().strip()
            if u_val:
                entry["url"] = u_val
            else:
                entry.pop("url", None)

            if entry:
                cache[key] = entry
            else:
                cache.pop(key, None)
            save_mod_versions_cache(self.lmb_dir, cache)
            dlg.destroy()
            self.refresh(check_misplaced=False)

        btn_row = tk.Frame(body, bg=BG)
        btn_row.pack(fill="x", pady=(12, 0))
        tk.Button(
            btn_row, text="Cancel", command=dlg.destroy,
            bg=CARD, fg=FG, activebackground=PANEL, activeforeground=FG,
            relief="flat", font=("Segoe UI", 9), padx=14, pady=5, cursor="hand2",
        ).pack(side="right", padx=(8, 0))
        tk.Button(
            btn_row, text="Save", command=_save,
            bg=ACCENT, fg="#0b1020", activebackground=ACCENT, activeforeground="#0b1020",
            relief="flat", font=("Segoe UI", 9, "bold"), padx=18, pady=5, cursor="hand2",
        ).pack(side="right")

        dlg.bind("<Return>", _save)
        dlg.bind("<Escape>", lambda *_: dlg.destroy())

        dlg.update_idletasks()
        px = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2
        py = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{max(px, 20)}+{max(py, 20)}")
        target = {"name": e_name, "version": e_ver, "url": e_url}.get(focus_field, e_name)
        target.focus_set()
        target.select_range(0, "end")

    def clear_mod_version(self, mod: dict):
        cache = load_mod_versions_cache(self.lmb_dir)
        key = mod["name"].lower()
        entry = dict(cache.get(key)) if isinstance(cache.get(key), dict) else None
        if entry is not None:
            entry.pop("version", None)
            entry.pop("source", None)
            if entry:
                cache[key] = entry
            else:
                cache.pop(key, None)
            save_mod_versions_cache(self.lmb_dir, cache)
            self.refresh(check_misplaced=False)

    def export_mod_list(self, fmt: str, save: bool = False):
        runner_name = self.runner_label()
        lmb_ver = read_lmb_version(self.lmb_dir)
        vise_ver = read_vise_version(self.lmb_dir)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mods_sorted = sorted(self.all_mods, key=lambda m: (m["status"] != "Enabled", m["kind"], m["name"].lower()))

        def build_markdown() -> str:
            header_parts = [f"# VISE Mod List ({runner_name})"]
            meta = [f"Exported: {stamp}"]
            if lmb_ver:
                meta.append(f"LMB: {lmb_ver}")
            if vise_ver:
                meta.append(f"VISE: {vise_ver}")
            header_parts.append(" • ".join(meta))
            lines = header_parts + [
                "",
                "| Status | Mod | Type | Version | Size |",
                "| --- | --- | --- | --- | ---: |",
            ]
            for m in mods_sorted:
                st = m["status"] + (" (Core)" if m.get("core") else "")
                ver = m.get("version") or "—"
                lines.append(f"| {st} | {m['name']} | {m['kind']} | {ver} | {format_size(m['size'])} |")
            return "\n".join(lines) + "\n"

        def build_text() -> str:
            meta = [f"VISE Mod List ({runner_name}) — {stamp}"]
            if lmb_ver:
                meta.append(f"LMB: {lmb_ver}")
            if vise_ver:
                meta.append(f"VISE: {vise_ver}")
            lines = [" | ".join(meta), "-" * 72]
            for m in mods_sorted:
                st = m["status"] + (" (Core)" if m.get("core") else "")
                ver = m.get("version") or "—"
                lines.append(f"[{st}] {m['name']}  ({m['kind']}, {ver}, {format_size(m['size'])})")
            return "\n".join(lines) + "\n"

        def build_json() -> str:
            payload = {
                "exported_at": stamp,
                "runner": runner_name,
                "runner_dir": str(self.lmb_dir),
                "lmb_version": lmb_ver,
                "vise_version": vise_ver,
                "mods": [
                    {
                        "name": m["name"],
                        "kind": m["kind"],
                        "status": m["status"],
                        "core": bool(m.get("core")),
                        "version": m.get("version", ""),
                        "version_source": m.get("version_source", ""),
                        "size_bytes": m["size"],
                    }
                    for m in mods_sorted
                ],
            }
            return json.dumps(payload, indent=2) + "\n"

        if save:
            out_path = filedialog.asksaveasfilename(
                parent=self,
                title="Export Mod List",
                defaultextension=".md",
                initialfile=f"vise-mods-{runner_name.lower()}-{datetime.now().strftime('%Y%m%d')}.md",
                filetypes=[
                    ("Markdown", "*.md"),
                    ("Plain text", "*.txt"),
                    ("JSON", "*.json"),
                    ("All files", "*.*"),
                ],
            )
            if not out_path:
                return
            p = Path(out_path)
            ext = p.suffix.lower()
            content = build_json() if ext == ".json" else (build_text() if ext == ".txt" else build_markdown())
            try:
                p.write_text(content, encoding="utf-8")
                self.detail_label.configure(text=f"Exported {len(mods_sorted)} mod(s) to {p}")
            except OSError as exc:
                messagebox.showerror("Export Failed", f"Could not save file:\n{exc}", parent=self)
            return

        content = build_markdown() if fmt == "md" else build_text()
        self.clipboard_clear()
        self.clipboard_append(content)
        label = "Markdown table" if fmt == "md" else "plain text list"
        self.detail_label.configure(text=f"Copied {len(mods_sorted)} mod(s) as {label} to clipboard.")

    def _on_tree_double_click(self, event):
        if self.tree.identify_region(event.x, event.y) not in ("cell", "tree"):
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        try:
            m = self.visible_mods[int(iid)]
        except (ValueError, IndexError):
            return
        self.edit_mod_info(m)

    def _on_tree_yview(self, *args):
        self.tree.yview(*args)
        self.after_idle(self._sync_page_buttons)

    def _on_tree_configure(self, _event=None):
        if getattr(self, "_autofit_scheduled", False):
            return
        self._autofit_scheduled = True

        def _run():
            self._autofit_scheduled = False
            self._autofit_columns()
            self._sync_page_buttons()

        self.after_idle(_run)

    def _autofit_columns(self):
        try:
            import tkinter.font as tkfont
            cell_font = tkfont.Font(family="Segoe UI", size=9)
            hdr_font = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        except Exception:
            return
        bounds = {
            "status": (88, 165),
            "name": (200, 560),
            "kind": (92, 150),
            "version": (80, 190),
            "installed": (104, 132),
            "page": (106, 114),
        }
        col_idx = {"status": 0, "name": 1, "kind": 2, "version": 3, "installed": 4, "page": 5}
        rows = [self.tree.item(iid, "values") for iid in self.tree.get_children("")]
        desired: dict[str, int] = {}
        for col, (lo, hi) in bounds.items():
            max_w = hdr_font.measure(str(self.tree.heading(col, "text") or "")) + 24
            if col != "page":
                idx = col_idx[col]
                for vals in rows:
                    if idx < len(vals):
                        max_w = max(max_w, cell_font.measure(str(vals[idx])) + 20)
            desired[col] = max(lo, min(max_w, hi))

        avail = self.tree.winfo_width()
        if avail >= 250:
            avail -= 2  # widget border
            total = sum(desired.values())
            if total < avail:
                # Spread the surplus proportionally (except the compact page
                # column) so no one column hoards a big empty gap.
                grow_cols = [c for c in bounds if c != "page"]
                weight_sum = sum(desired[c] for c in grow_cols) or 1
                surplus = avail - total
                handed_out = 0
                for c in grow_cols:
                    add = int(surplus * desired[c] / weight_sum)
                    desired[c] += add
                    handed_out += add
                desired["name"] += surplus - handed_out
            elif total > avail:
                overflow = total - avail
                shrink = min(overflow, desired["name"] - bounds["name"][0])
                desired["name"] -= shrink
                overflow -= shrink
                if overflow > 0:
                    shrink_cols = [c for c in ("status", "kind", "version", "installed") if desired[c] > bounds[c][0]]
                    room = sum(desired[c] - bounds[c][0] for c in shrink_cols)
                    if room > 0:
                        for c in shrink_cols:
                            cut = min(int(overflow * (desired[c] - bounds[c][0]) / room), desired[c] - bounds[c][0])
                            desired[c] -= cut

        for col, w in desired.items():
            if int(self.tree.column(col, "width")) != w:
                self.tree.column(col, width=w)

    def _sync_page_buttons(self):
        if not hasattr(self, "_page_btns"):
            return
        for btn in self._page_btns.values():
            try:
                btn.destroy()
            except Exception:
                pass
        self._page_btns.clear()
        for iid in self.tree.get_children(""):
            try:
                m = self.visible_mods[int(iid)]
            except (ValueError, IndexError):
                continue
            if m.get("misplaced"):
                continue
            has_update = bool(self._latest_update_for(m))
            bbox = self.tree.bbox(iid, "page")
            if bbox:
                bx, by, bw, bh = bbox
                if bw >= 36 and bh >= 14:
                    has_url = bool(m.get("url"))
                    if has_update and has_url:
                        page_bg, page_fg, page_active = AMBER, "#1a1200", "#ffbc59"
                    elif has_url:
                        page_bg, page_fg, page_active = ACCENT, "#000000", ACCENT
                    else:
                        page_bg, page_fg, page_active = CARD, MUTED, PANEL
                    btn = tk.Button(
                        self.tree,
                        text="Open Page ↗" if has_url else "Add URL…",
                        command=(lambda url=m["url"]: self._open_mod_url(url)) if has_url else (lambda mod=m: self.edit_mod_info(mod, focus_field="url")),
                        bg=page_bg,
                        fg=page_fg,
                        activebackground=page_active,
                        activeforeground=page_fg if not (has_update and has_url) else "#1a1200",
                        font=("Segoe UI", 8, "bold" if has_url else "normal"),
                        relief="raised",
                        bd=1,
                        cursor="hand2",
                        padx=6,
                        pady=0,
                    )
                    btn_w = min(max(bw - 8, 40), 90)
                    btn_h = min(max(bh - 8, 14), 18)
                    btn.place(x=bx + (bw - btn_w) // 2, y=by + max((bh - btn_h) // 2, 1), width=btn_w, height=btn_h)
                    self._page_btns[iid] = btn

    def toggle_sort(self, col: str):
        if self.sort_col == col:
            self.sort_asc = not self.sort_asc
        else:
            self.sort_col = col
            self.sort_asc = False if col == "installed" else True
        titles = {"status": "Status", "name": "Mod File", "kind": "Type", "version": "Version", "installed": "Installed"}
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


def _acquire_single_instance():
    """Ensure only one instance of VISE Mod Studio runs at a time on Windows.

    Returns the mutex handle if this is the first instance, or None if another
    instance is already running (after bringing its window to the front).
    """
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        mutex = kernel32.CreateMutexW(None, False, "Local\\VISE_Mod_Studio_SingleInstance")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            if mutex:
                kernel32.CloseHandle(mutex)
            # Bring existing VISE Mod Studio window to the foreground
            found = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _cb(hwnd, _lp):
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buf, length + 1)
                        if buf.value.startswith("VISE Mod Studio"):
                            found.append(hwnd)
                            return False
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
            if found:
                user32.ShowWindow(found[0], 9)  # SW_RESTORE
                user32.SetForegroundWindow(found[0])
            return None
        return mutex
    except Exception:
        return True


if __name__ == "__main__":
    _instance_mutex = _acquire_single_instance()
    if _instance_mutex is None:
        sys.exit(0)
    app = ModManagerApp()
    app._instance_mutex = _instance_mutex
    app.mainloop()
