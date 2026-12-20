"""Whole-PC photo discovery: every drive + user folders, one gallery.

Default scan covers all fixed/removable/network drives on Windows
(so Pictures, Desktop, Downloads, Documents, synced folders and any
other drive are all included), while always skipping:
  * Windows system folders (Windows, Program Files, ProgramData,
    $Recycle.Bin, System Volume Information, Recovery, EFI...)
  * caches / app data (AppData, .cache, node_modules, .git...)
  * this app's own data (~/.photo_sorter: index, trash, phone/cloud
    mirrors, model cache) and the app install folder itself
  * symlinks/junctions (avoids loops and double-counting)

The user can add include folders (explicit include overrides the
system exclusions, except the app's own data/trash which is NEVER
scanned), exclude any folder, limit to user folders only, or limit
to chosen drives. Choices can be saved to ~/.photo_sorter/pc_scan.json.

Scanning is incremental: files whose size+mtime match the index are
reused without re-hashing/re-tagging, so a nightly whole-PC run is
fast after the first one. Everything is local; nothing is deleted
here - deletion stays behind the existing approval flow.
"""
from __future__ import annotations

import json
import os
import string
from pathlib import Path

from .core import IMAGE_EXTS, VIDEO_EXTS, Photo, image_info, rule_tags, sha256_file

DEFAULT_HOME = Path.home() / ".photo_sorter"
CONFIG_PATH = DEFAULT_HOME / "pc_scan.json"

# Directory names never descended into (case-insensitive).
EXCLUDE_DIR_NAMES = {
    # Windows system
    "windows", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information", "recovery", "boot",
    "efi", "perflogs", "msocache", "$winreagent", "$windows.~bt",
    "$windows.~ws", "config.msi", "found.000",
    # app data / caches
    "appdata", "local settings", "application data", ".cache",
    "cache", "caches", "code cache", "gpucache", "shadercache",
    "node_modules", ".git", ".svn", "__pycache__", ".thumbnails",
    "thumbnails", ".trash", ".trashed", "$recycle.bin",
    "temp", "tmp", ".tmp",
    # this app
    ".photo_sorter", ".photo_sorter_trash",
}

# Paths (relative to a drive root) excluded even though the name is generic
EXCLUDE_ROOT_RELATIVE = {
    "windows", "program files", "program files (x86)", "programdata",
    "recovery", "perflogs",
}


def _norm(path) -> str:
    """Normalized absolute path string for prefix comparisons."""
    try:
        p = str(Path(path).expanduser().resolve())
    except Exception:
        p = str(Path(path).expanduser().absolute())
    return os.path.normcase(p).rstrip("\\/")


def app_own_paths():
    """Folders that must NEVER be scanned: app data + install folder."""
    paths = [DEFAULT_HOME]
    try:
        paths.append(Path(__file__).resolve().parent.parent)  # install folder
    except Exception:
        pass
    return paths


def _is_under(path_norm: str, roots_norm) -> bool:
    for root in roots_norm:
        if path_norm == root or path_norm.startswith(root + os.sep) \
                or path_norm.startswith(root + "/"):
            return True
    return False


# ------------------------------------------------------------------ drives
def windows_drives():
    """[(letter, kind)] for present drives; skips CD-ROM/unknown.

    kind: fixed | removable | network. Empty list off Windows.
    """
    if os.name != "nt":
        return []
    drives = []
    try:
        import ctypes
        get_type = ctypes.windll.kernel32.GetDriveTypeW
    except Exception:
        get_type = None
    kinds = {2: "removable", 3: "fixed", 4: "network"}
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if not os.path.exists(root):
            continue
        if get_type is not None:
            kind = kinds.get(get_type(root))
            if kind is None:      # CD-ROM / RAM / unknown: skip
                continue
        else:
            kind = "fixed"
        drives.append((letter, kind))
    return drives


def user_folders():
    """Pictures/Desktop/Downloads/Documents/... (registry-aware on Windows)."""
    home = Path.home()
    folders = {}
    # Windows shell folders (handles redirected / OneDrive locations)
    if os.name == "nt":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders")
            names = {"My Pictures": "Pictures", "Desktop": "Desktop",
                     "Personal": "Documents", "My Video": "Videos",
                     "{374DE290-123F-4565-9164-39C4925E467B}": "Downloads"}
            for reg_name, label in names.items():
                try:
                    value, _ = winreg.QueryValueEx(key, reg_name)
                    folders[label] = Path(os.path.expandvars(value))
                except OSError:
                    pass
        except Exception:
            pass
    for label in ("Pictures", "Desktop", "Downloads", "Documents", "Videos"):
        folders.setdefault(label, home / label)
    # synced / backup folders that live under the profile
    for var, label in (("OneDrive", "OneDrive"),
                       ("OneDriveConsumer", "OneDrive אישי"),
                       ("OneDriveCommercial", "OneDrive עבודה")):
        if os.environ.get(var):
            folders[label] = Path(os.environ[var])
    for label, name in (("OneDrive", "OneDrive"),
                        ("Google Drive", "Google Drive"),
                        ("Google Drive", "My Drive"),
                        ("Dropbox", "Dropbox"),
                        ("iCloud Drive", "iCloudDrive"),
                        ("iCloud Photos", "Pictures/iCloud Photos")):
        p = home / name
        if p.exists():
            folders.setdefault(label, p)
    seen, out = set(), []
    for label, path in folders.items():
        n = _norm(path)
        if n not in seen:
            seen.add(n)
            out.append({"label": label, "path": str(path),
                        "exists": path.exists()})
    return out


# ------------------------------------------------------------------ config
def load_config(path=CONFIG_PATH):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return {"include": list(data.get("include", [])),
                "exclude": list(data.get("exclude", [])),
                "drives": list(data.get("drives", [])),
                "user_only": bool(data.get("user_only", False))}
    except Exception:
        return {"include": [], "exclude": [], "drives": [], "user_only": False}


def save_config(config, path=CONFIG_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(config, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    return str(path)


# ------------------------------------------------------------------ roots
def pc_roots(user_only=False, drives=None, include=None, exclude=None):
    """Resolve scan roots. Returns (roots, excluded_norm, info).

    Default: every drive root (covers user folders too).
    user_only: Pictures/Desktop/Downloads/Documents/Videos + synced.
    drives: restrict to these letters. include: extra folders (also
    overrides system-name exclusions inside them). exclude: folders
    to skip entirely. App-own folders are always excluded.
    """
    include = [Path(p).expanduser() for p in (include or [])]
    roots = []
    if user_only:
        roots += [Path(f["path"]) for f in user_folders() if f["exists"]]
    elif os.name == "nt":
        found = windows_drives()
        if drives:
            wanted = {d.upper().rstrip(":\\/") for d in drives}
            found = [(l, k) for l, k in found if l in wanted]
        roots += [Path(f"{letter}:\\") for letter, _ in found]
    else:
        # non-Windows (dev/test): home is the safe default root
        roots.append(Path.home())
    roots += include
    # dedupe + drop roots contained in another root (keep the widest),
    # unless the contained one is an explicit include (override marker)
    include_norm = {_norm(p) for p in include}
    uniq, seen = [], set()
    for r in roots:
        n = _norm(r)
        if n not in seen:
            seen.add(n)
            uniq.append(r)
    final = []
    for r in uniq:
        n = _norm(r)
        contained = any(_norm(o) != n and _is_under(n, [_norm(o)])
                        for o in uniq)
        if contained and n not in include_norm:
            continue
        final.append(r)
    excluded = [_norm(p) for p in (exclude or [])]
    info = {"drives": windows_drives() if os.name == "nt" else [],
            "user_folders": user_folders(),
            "include": [str(p) for p in include],
            "exclude": [str(p) for p in (exclude or [])],
            "user_only": user_only}
    return final, excluded, include_norm, info


def _dir_excluded(dirpath: Path, root: Path, excluded_norm, include_norm,
                  own_norm) -> bool:
    n = _norm(dirpath)
    if _is_under(n, own_norm):
        return True                      # app data/trash: never, no override
    if _is_under(n, excluded_norm):
        return True                      # user exclusion wins
    if n in include_norm:
        return False                     # the explicitly included folder itself;
        # system/cache names UNDER an included drive/folder stay excluded
    if dirpath.name.lower() in EXCLUDE_DIR_NAMES:
        # a user folder literally named e.g. "Temp" at a shallow level is
        # still skipped by default; --include it to override.
        return True
    return False


def iter_pc_files(roots, excluded_norm=(), include_norm=(),
                  include_videos=False, stats=None):
    """Yield image (optionally video) file Paths across all roots."""
    exts = IMAGE_EXTS | (VIDEO_EXTS if include_videos else set())
    own_norm = [_norm(p) for p in app_own_paths()]
    seen_files = set()
    for root in roots:
        root = Path(root)
        if not root.exists():
            if stats is not None:
                stats.setdefault("missing_roots", []).append(str(root))
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            here = Path(dirpath)
            keep = []
            for d in dirnames:
                sub = here / d
                try:
                    if sub.is_symlink():
                        if stats is not None:
                            stats["skipped_links"] = stats.get("skipped_links", 0) + 1
                        continue
                except OSError:
                    continue
                if _dir_excluded(sub, root, excluded_norm, include_norm, own_norm):
                    if stats is not None:
                        stats["skipped_dirs"] = stats.get("skipped_dirs", 0) + 1
                    continue
                keep.append(d)
            dirnames[:] = keep
            for name in filenames:
                if Path(name).suffix.lower() not in exts:
                    continue
                p = here / name
                key = _norm(p)
                if key in seen_files:
                    continue
                seen_files.add(key)
                yield p


def scan_pc(existing=None, user_only=False, drives=None, include=None,
            exclude=None, include_videos=False, progress=None,
            on_found=None, on_total=None):
    """Scan the whole PC into Photo objects with source='pc'.

    existing: {path: Photo} from the index; unchanged files
    (same size+mtime) are reused as-is (no re-hash, tags kept).
    Returns (photos, stats) where stats has new/reused/skipped counts
    and 'changed_paths' = paths that still need model tagging.
    """
    roots, excluded_norm, include_norm, info = pc_roots(
        user_only=user_only, drives=drives, include=include, exclude=exclude)
    existing = existing or {}
    # index paths may differ in case/separators on Windows
    existing_norm = {_norm(p): photo for p, photo in existing.items()}
    stats = {"roots": [str(r) for r in roots], "info": info,
             "new": 0, "reused": 0, "skipped_dirs": 0, "skipped_links": 0,
             "errors": 0, "changed_paths": []}
    # Collect first so the UI knows the exact total (real percent +
    # ETA) before the slow hash/tag pass starts.
    candidates = []
    for p in iter_pc_files(roots, excluded_norm, include_norm,
                           include_videos=include_videos, stats=stats):
        candidates.append(p)
        if on_found and len(candidates) % 200 == 0:
            on_found(len(candidates))
    if on_found:
        on_found(len(candidates))
    if on_total:
        on_total(len(candidates))
    photos = []
    for done, p in enumerate(candidates, 1):
        try:
            st = p.stat()
        except OSError:
            stats["errors"] += 1
            continue
        old = existing_norm.get(_norm(p))
        if old is not None and old.size == st.st_size \
                and abs(old.mtime - st.st_mtime) < 0.01 and old.sha256:
            old.path = str(p)            # canonical current path
            if old.source in ("folder", "pc", ""):
                old.source = "pc"
            photos.append(old)
            stats["reused"] += 1
        else:
            photo = Photo(path=str(p), size=st.st_size, mtime=st.st_mtime,
                          source="pc")
            try:
                photo.sha256 = sha256_file(p)
            except OSError:
                stats["errors"] += 1
                continue
            if p.suffix.lower() in IMAGE_EXTS:
                photo.width, photo.height, photo.ahash, photo.blur_score = \
                    image_info(p)
            photo.tags = rule_tags(photo)
            if old is not None:          # keep user data across rescans
                photo.caption = old.caption
                photo.people = list(old.people)
            photos.append(photo)
            stats["new"] += 1
            stats["changed_paths"].append(photo.path)
        if progress:
            progress(done, str(p))
    return photos, stats


def count_pc_files(user_only=False, drives=None, include=None, exclude=None,
                   include_videos=False):
    """Dry run: count files + total size without hashing/tagging."""
    roots, excluded_norm, include_norm, info = pc_roots(
        user_only=user_only, drives=drives, include=include, exclude=exclude)
    stats = {"roots": [str(r) for r in roots], "info": info,
             "skipped_dirs": 0, "skipped_links": 0}
    count = total = 0
    for p in iter_pc_files(roots, excluded_norm, include_norm,
                           include_videos=include_videos, stats=stats):
        count += 1
        try:
            total += p.stat().st_size
        except OSError:
            pass
    stats["count"] = count
    stats["bytes"] = total
    return stats
