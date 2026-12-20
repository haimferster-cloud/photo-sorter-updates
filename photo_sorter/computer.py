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

from .core import (IMAGE_EXTS, SYNCED_SOURCE_IDS, VIDEO_EXTS, Photo,
                   image_info, is_cloud_placeholder, new_scan_stats,
                   rule_tags, sha256_file, synced_source_for_path)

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
        # Synced folders (incl. OneDrive-redirected Pictures) are
        # excluded from local scanning; cloud API only.
        from .origin import is_active_synced_path
        roots += [Path(f["path"]) for f in user_folders()
                  if f["exists"]
                  and not is_active_synced_path(f["path"])]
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
    from .origin import is_active_synced_path
    if is_active_synced_path(dirpath):
        # CRITICAL: CONNECTED sync folders are NEVER scanned via
        # the PC (opening files downloads them); cloud API only,
        # separately approved, no include override. A disconnected
        # folder merely named OneDrive is local and IS scanned.
        return True
    if n in include_norm:
        return False                     # the explicitly included folder itself;
        # system/cache names UNDER an included drive/folder stay excluded
    if dirpath.name.lower() in EXCLUDE_DIR_NAMES:
        # a user folder literally named e.g. "Temp" at a shallow level is
        # still skipped by default; --include it to override.
        return True
    return False


def iter_pc_entries(roots, excluded_norm=(), include_norm=(),
                    include_videos=False, stats=None):
    """Yield (Path, stat) for image/video files across all roots.

    Metadata only (os.scandir): no file is opened here, so checking
    the whole PC for changes stays a fast name/size/mtime pass.
    """
    exts = IMAGE_EXTS | (VIDEO_EXTS if include_videos else set())
    own_norm = [_norm(p) for p in app_own_paths()]
    seen_files = set()

    def walk(folder: Path, root: Path):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for entry in entries:
            sub = Path(entry.path)
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.is_symlink():
                        if stats is not None:
                            stats["skipped_links"] = stats.get("skipped_links", 0) + 1
                        continue
                    if _dir_excluded(sub, root, excluded_norm,
                                     include_norm, own_norm):
                        if stats is not None:
                            from .origin import is_active_synced_path
                            key = ("skipped_synced_dirs"
                                   if is_active_synced_path(sub)
                                   else "skipped_dirs")
                            stats[key] = stats.get(key, 0) + 1
                            if key == "skipped_synced_dirs":
                                stats.setdefault(
                                    "synced_folders_skipped", [])
                                if str(sub) not in stats[
                                        "synced_folders_skipped"]:
                                    stats["synced_folders_skipped"].append(
                                        str(sub))
                        continue
                    yield from walk(sub, root)
                elif Path(entry.name).suffix.lower() in exts:
                    key = _norm(sub)
                    if key in seen_files:
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if is_cloud_placeholder(sub, st):
                        # Files On-Demand placeholder: opening it
                        # would download it. Never open, never yield.
                        if stats is not None:
                            stats["placeholder_skipped"] = stats.get(
                                "placeholder_skipped", 0) + 1
                        continue
                    seen_files.add(key)
                    yield sub, st
            except OSError:
                if stats is not None:
                    stats["errors"] = stats.get("errors", 0) + 1
                continue

    for root in roots:
        root = Path(root)
        from .origin import is_active_synced_path
        if is_active_synced_path(root):
            if stats is not None:
                stats["skipped_synced_dirs"] = stats.get(
                    "skipped_synced_dirs", 0) + 1
                stats.setdefault("synced_folders_skipped", [])
                if str(root) not in stats["synced_folders_skipped"]:
                    stats["synced_folders_skipped"].append(str(root))
            continue
        if not root.exists():
            if stats is not None:
                stats.setdefault("missing_roots", []).append(str(root))
            continue
        yield from walk(root, root)


def iter_pc_files(roots, excluded_norm=(), include_norm=(),
                  include_videos=False, stats=None):
    """Yield image (optionally video) file Paths across all roots."""
    for path, _st in iter_pc_entries(roots, excluded_norm, include_norm,
                                     include_videos=include_videos,
                                     stats=stats):
        yield path


def scan_pc(existing=None, user_only=False, drives=None, include=None,
            exclude=None, include_videos=False, progress=None,
            on_found=None, on_total=None, on_batch=None):
    """Check the whole PC for changes against index memory.

    existing: {path: Photo} from Index.existing_map() (incl. missing).
    The walk reads only name/size/mtime. Unchanged files reuse their
    stored hash/tags untouched; only new/changed files are hashed and
    rule-tagged, and only those land in stats['changed_paths'] for
    model tagging. Previously indexed PC files under the scanned
    roots that are gone are reported in stats['missing_paths'] for
    the caller to mark missing (never deleted). Roots that do not
    exist (unplugged drive) never cause missing marks.
    Returns (photos, stats): new/changed/unchanged/returned/missing.
    """
    import time as _time
    roots, excluded_norm, include_norm, info = pc_roots(
        user_only=user_only, drives=drives, include=include, exclude=exclude)
    existing = existing or {}
    existing_norm = {_norm(p): photo for p, photo in existing.items()}
    stats = new_scan_stats()
    stats.update({"roots": [str(r) for r in roots], "info": info,
                  "reused": 0, "skipped_dirs": 0, "skipped_links": 0,
                  "missing_roots": []})
    # Metadata pass first so the UI knows the exact total (real
    # percent + ETA) before hashing only the changed files.
    candidates = []
    for p, st in iter_pc_entries(roots, excluded_norm, include_norm,
                                 include_videos=include_videos,
                                 stats=stats):
        candidates.append((p, st))
        if on_found and len(candidates) % 200 == 0:
            on_found(len(candidates))
    if on_found:
        on_found(len(candidates))
    if on_total:
        on_total(len(candidates))
    photos = []
    batch = []
    for done, (p, st) in enumerate(candidates, 1):
        stats["seen_paths"].append(str(p))
        old = existing_norm.get(_norm(p))
        if old is not None and old.size == st.st_size \
                and abs((old.mtime or 0) - st.st_mtime) < 0.01 and old.sha256:
            was_missing = old.missing
            old.path = str(p)            # canonical current path
            if old.source in ("folder", "pc", "") \
                    or old.source in SYNCED_SOURCE_IDS:
                # synced folder = online backup copy, label its cloud
                old.source = "pc"
            old.missing = False
            old.last_seen = _time.time()
            photos.append(old)
            stats["returned" if was_missing else "unchanged"] += 1
            stats["reused"] += 1
        else:
            photo = Photo(path=str(p), size=st.st_size, mtime=st.st_mtime,
                          source="pc",
                          last_seen=_time.time(),
                          people=list(old.people) if old else [])
            try:
                photo.sha256 = sha256_file(p)
            except OSError:
                stats["errors"] += 1
                if progress:
                    progress(done, str(p))
                continue
            if p.suffix.lower() in IMAGE_EXTS:
                photo.width, photo.height, photo.ahash, photo.blur_score = \
                    image_info(p)
            photo.tags = rule_tags(photo)
            photos.append(photo)
            stats["changed" if old is not None else "new"] += 1
            stats["changed_paths"].append(photo.path)
        if on_batch:
            batch.append(photos[-1]) if photos else None
            if len(batch) >= 500:
                on_batch(batch); batch = []
        if progress:
            progress(done, str(p))
    if on_batch and batch:
        on_batch(batch)
    # Missing: indexed PC/folder files under roots that exist, not
    # seen now, and not inside an excluded/app-own folder.
    seen = {_norm(p) for p in stats["seen_paths"]}
    live_roots = [r for r in roots if Path(r).exists()]
    own_norm = [_norm(p) for p in app_own_paths()]
    missing = []
    for old in existing.values():
        if old.missing or old.effective_source() in SYNCED_SOURCE_IDS:
            continue  # excluded locally by design, not missing
        if old.source not in ("pc", "folder", ""):
            continue
        n = _norm(old.path)
        if n in seen:
            continue
        if not any(_is_under(n, [_norm(r)]) for r in live_roots):
            continue
        if _is_under(n, excluded_norm) or _is_under(n, own_norm):
            continue
        # excluded dir names only count BELOW the scanned root
        rel_excluded = False
        for r in live_roots:
            try:
                rel = Path(old.path).relative_to(r)
            except ValueError:
                continue
            if any(part.lower() in EXCLUDE_DIR_NAMES
                   for part in rel.parts[:-1]):
                rel_excluded = True
        if rel_excluded:
            continue
        missing.append(old.path)
    stats["missing_paths"] = sorted(set(missing))
    stats["missing"] = len(stats["missing_paths"])
    stats["total"] = len(stats["seen_paths"])
    return photos, stats


def count_pc_files(user_only=False, drives=None, include=None, exclude=None,
                   include_videos=False):
    """Dry run: count files + total size without hashing/tagging."""
    roots, excluded_norm, include_norm, info = pc_roots(
        user_only=user_only, drives=drives, include=include, exclude=exclude)
    stats = {"roots": [str(r) for r in roots], "info": info,
             "skipped_dirs": 0, "skipped_links": 0}
    count = total = 0
    for _p, st in iter_pc_entries(roots, excluded_norm, include_norm,
                                  include_videos=include_videos,
                                  stats=stats):
        count += 1
        total += st.st_size
    stats["count"] = count
    stats["bytes"] = total
    return stats
