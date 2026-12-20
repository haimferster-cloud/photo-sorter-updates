"""Source discovery: whole phone via ADB + backup/sync places.

Phone: scans ALL of /sdcard (camera, WhatsApp, Instagram, Telegram,
Downloads, Screenshots, every app folder), not just DCIM/Pictures.
Discovery: finds where else photos may be copied - synced folders on
the PC (Google Drive / OneDrive / Dropbox / iCloud / Samsung) and
backup apps installed on the phone (Google Photos, OneDrive, Samsung
Cloud/Gallery, Dropbox, WhatsApp backup...).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .core import IMAGE_EXTS, VIDEO_EXTS

# Known photo locations on Android (checked first, then full /sdcard)
PHONE_KNOWN_DIRS = [
    "/sdcard/DCIM", "/sdcard/Pictures", "/sdcard/Download", "/sdcard/Downloads",
    "/sdcard/Pictures/Screenshots", "/sdcard/DCIM/Screenshots",
    "/sdcard/WhatsApp/Media", "/sdcard/Android/media/com.whatsapp/WhatsApp/Media",
    "/sdcard/Android/media/com.whatsapp.w4b/WhatsApp Business/Media",
    "/sdcard/Pictures/Instagram", "/sdcard/Android/media/com.instagram.android",
    "/sdcard/Telegram", "/sdcard/Android/media/org.telegram.messenger",
    "/sdcard/Pictures/Facebook", "/sdcard/Pictures/Messenger",
    "/sdcard/Android/media/com.facebook.orca",
    "/sdcard/Snapchat", "/sdcard/Pictures/Snapchat",
    "/sdcard/Android/media/com.zhiliaoapp.musically",  # TikTok
    "/sdcard/Movies", "/sdcard/Documents", "/sdcard/Edited",
    "/sdcard/Pictures/Google Photos", "/sdcard/OneDrive",
    "/sdcard/Samsung", "/sdcard/Pictures/Samsung",
]

# Packages that may back up / sync photos off the phone
BACKUP_PACKAGES = {
    "com.google.android.apps.photos": "Google Photos (גיבוי ענן)",
    "com.microsoft.skydrive": "OneDrive (גיבוי/סנכרון)",
    "com.samsung.android.cloud": "Samsung Cloud",
    "com.sec.android.gallery3d": "Samsung Gallery (סנכרון OneDrive/Cloud)",
    "com.dropbox.android": "Dropbox (העלאת מצלמה)",
    "com.whatsapp": "WhatsApp (גיבוי צ'אט/מדיה)",
    "com.whatsapp.w4b": "WhatsApp Business (גיבוי)",
    "com.google.android.apps.docs": "Google Drive",
    "com.amazon.clouddrive.photos": "Amazon Photos",
    "com.apple.android.music": "Apple (לא תמונות בדרך כלל)",
    "org.telegram.messenger": "Telegram (ענן)",
}

SKIP_PHONE_PARTS = ("/cache/", "/.thumbnails/", "/Android/data/",
                    "/Android/obb/", "/.trash", "/.trashed")


def adb_install_dir() -> Path:
    return Path.home() / ".photo_sorter" / "platform-tools"


def find_adb(adb="adb"):
    """Locate adb without assuming PATH. Returns path or None.

    PHOTO_SORTER_ADB, when set, is authoritative (tests / power users).
    Searches our one-click install, PATH, and common Android SDK spots.
    Metadata only; never downloads anything."""
    if adb and adb != "adb":
        return adb if Path(adb).exists() or shutil.which(adb) else None
    override = os.environ.get("PHOTO_SORTER_ADB")
    exe = "adb.exe" if sys.platform.startswith("win") else "adb"
    if override:
        p = Path(override).expanduser()
        if p.is_dir():
            p = p / exe
        return str(p) if p.exists() else None
    cands = [adb_install_dir() / exe]
    found = shutil.which("adb")
    if found:
        cands.append(Path(found))
    home = Path.home()
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramFiles"),
                 os.environ.get("ProgramFiles(x86)")):
        if base:
            cands += [Path(base) / "Android/Sdk/platform-tools" / exe,
                      Path(base) / "Android/android-sdk/platform-tools" / exe]
    cands += [home / "Android/Sdk/platform-tools" / exe,
              home / "AppData/Local/Android/Sdk/platform-tools" / exe,
              home / "Library/Android/sdk/platform-tools" / exe]
    for c in cands:
        try:
            if c.exists():
                return str(c)
        except OSError:
            continue
    return None


ADB_MISSING_HE = ("ADB לא מותקן במחשב, אז הטלפון דולג בסריקה הזו. "
                  "שאר המקורות ממשיכים כרגיל. אפשר להתקין ADB "
                  "(platform-tools של Google) בלחיצה אחת מהגלריה, "
                  "ואז לחבר את הטלפון ב-USB עם USB debugging.")


def install_platform_tools(log=print):
    """One-click official Google platform-tools install (user-approved
    only; caller enforces confirm). Extracts to ~/.photo_sorter/
    platform-tools. Returns adb path. Raises ValueError in Hebrew."""
    import io
    import urllib.request
    import zipfile
    existing = find_adb()
    if existing:
        return existing
    if sys.platform.startswith("win"):
        name = "platform-tools-latest-windows.zip"
    elif sys.platform == "darwin":
        name = "platform-tools-latest-darwin.zip"
    else:
        name = "platform-tools-latest-linux.zip"
    url = f"https://dl.google.com/android/repository/{name}"
    log(f"מוריד platform-tools רשמי מ-Google: {url}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "photo-sorter"})
        with urllib.request.urlopen(req, timeout=300) as r:
            data = r.read()
    except Exception as e:
        raise ValueError(f"הורדת ADB נכשלה: {e}. בדוק אינטרנט ונסה שוב.")
    dest_root = Path.home() / ".photo_sorter"
    dest_root.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                target = (dest_root / info.filename).resolve()
                if not str(target).startswith(str(dest_root.resolve())):
                    raise ValueError("קובץ התקנת ADB לא בטוח — בוטל")
            z.extractall(dest_root)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"חילוץ ADB נכשל: {e}")
    adb = find_adb()
    if not adb:
        raise ValueError("ADB הורד אבל adb לא נמצא אחרי החילוץ")
    if not sys.platform.startswith("win"):
        try:
            os.chmod(adb, 0o755)
        except OSError:
            pass
    log(f"ADB הותקן: {adb}")
    return adb


def _adb(serial, args, adb="adb", timeout=120):
    exe = find_adb(adb)
    if not exe:
        raise FileNotFoundError(ADB_MISSING_HE)
    cmd = [exe] + (["-s", serial] if serial else []) + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def adb_phone_inventory(serial, adb="adb", full=True, include_videos=False,
                        include_cache=False, log=print):
    """List every image on the phone. full=True scans all /sdcard.

    Returns list of remote paths. Uses `find` on-device; falls back to
    known dirs if find is unavailable.
    """
    exts = IMAGE_EXTS | (VIDEO_EXTS if include_videos else set())
    name_args = []
    for i, ext in enumerate(sorted(exts)):
        if i:
            name_args.append("-o")
        name_args += ["-iname", f"*{ext}"]
    roots = ["/sdcard"] if full else PHONE_KNOWN_DIRS
    paths = []
    for root in roots:
        # build: find ROOT -type f \( -iname '*.jpg' -o ... \) 2>/dev/null
        inner = " ".join(
            a if a in ("-o", "-type", "f", "-iname") else f"'{a}'"
            for a in ["-type", "f"] + name_args)
        cmd = f"find {root} {inner} 2>/dev/null"
        try:
            r = _adb(serial, ["shell", cmd], adb=adb, timeout=1800)
        except Exception as e:
            log(f"{root}: שגיאה {e}")
            continue
        found = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith("/")]
        if not include_cache:
            found = [p for p in found
                     if not any(part in p for part in SKIP_PHONE_PARTS)]
        paths.extend(found)
        log(f"{root}: {len(found)} תמונות")
    # dedupe, keep order
    seen, out = set(), []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def adb_phone_metadata(serial, remote_paths, adb="adb", batch=200):
    """{remote_path: (size, mtime_epoch)} via batched stat."""
    meta = {}
    for i in range(0, len(remote_paths), batch):
        chunk = [p for p in remote_paths[i:i + batch] if "'" not in p]
        if not chunk:
            continue
        quoted = " ".join(f"'{p}'" for p in chunk)
        try:
            r = _adb(serial, ["shell",
                              f"stat -c '%s %Y %n' {quoted} 2>/dev/null"],
                     adb=adb, timeout=300)
        except Exception:
            continue
        for line in r.stdout.splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3 and parts[0].isdigit() \
                    and parts[1].isdigit():
                meta[parts[2].strip()] = (int(parts[0]), int(parts[1]))
    return meta


def adb_phone_sizes(serial, remote_paths, adb="adb", batch=200):
    """{remote_path: size} (kept for compatibility)."""
    return {p: size for p, (size, _m) in
            adb_phone_metadata(serial, remote_paths, adb=adb,
                               batch=batch).items()}


def adb_pull_all(serial, dest: Path, adb="adb", full=True,
                 include_videos=False, log=print, progress=None,
                 stats_out=None):
    """Incremental pull of ALL phone photos, preserving structure.

    Mirror: dest/<serial>/sdcard/<relative path>. A file is pulled
    only when its phone size or mtime differs from the local mirror
    (metadata check first); unchanged files are not transferred.
    stats_out gets total/pulled/skipped_unchanged/failed/remote_paths.
    Returns (local_paths, remote_map) where remote_map[local]=remote.
    Files deleted on the phone are NOT deleted from the mirror; the
    caller marks them missing in the index via the inventory.
    """
    dest = Path(dest)
    base = dest / serial
    remote_paths = adb_phone_inventory(serial, adb=adb, full=full,
                                       include_videos=include_videos, log=log)
    meta = adb_phone_metadata(serial, remote_paths, adb=adb)
    local_paths, remote_map = [], {}
    pulled = skipped = failed = 0
    failed_paths = []
    for i, remote in enumerate(remote_paths, 1):
        rel = remote.lstrip("/")
        local = base / rel
        remote_map[str(local)] = remote
        local_paths.append(str(local))
        size, mtime = meta.get(remote, (None, None))
        unchanged = False
        if local.exists() and local.stat().st_size > 0:
            st = local.stat()
            if size is None:
                unchanged = True   # no metadata: keep mirror, don't re-pull
            elif st.st_size == size and (
                    mtime is None or abs(st.st_mtime - mtime) <= 2):
                unchanged = True
        if unchanged:
            skipped += 1
        else:
            local.parent.mkdir(parents=True, exist_ok=True)
            try:
                r = _adb(serial, ["pull", "-a", remote, str(local)],
                         adb=adb, timeout=1800)
                if local.exists() and local.stat().st_size > 0:
                    pulled += 1
                    if mtime:
                        try:
                            os.utime(local, (mtime, mtime))
                        except OSError:
                            pass
                else:
                    failed += 1
                    failed_paths.append(remote)
                    log(f"נכשל: {remote} {(r.stderr or '').strip()[:120]}")
            except Exception as e:
                failed += 1
                failed_paths.append(remote)
                log(f"נכשל: {remote} {e}")
        if progress:
            progress(i, len(remote_paths))
    log(f"טלפון {serial}: נמשכו {pulled} חדשות/שונות, "
        f"{skipped} ללא שינוי (לא נמשכו), נכשלו {failed}, "
        f"סה\"כ {len(remote_paths)}")
    if stats_out is not None:
        stats_out.update({"total": len(remote_paths), "pulled": pulled,
                          "skipped_unchanged": skipped, "failed": failed,
                          "failed_paths": failed_paths,
                          "remote_paths": list(remote_paths),
                          "complete": full and failed == 0})
    return local_paths, remote_map


def adb_backup_apps(serial, adb="adb"):
    """Which backup/sync apps are installed on the phone."""
    try:
        r = _adb(serial, ["shell", "pm list packages"], adb=adb, timeout=120)
    except Exception as e:
        return [], f"ADB שגיאה: {e}"
    installed = {ln.replace("package:", "").strip()
                 for ln in r.stdout.splitlines() if ln.startswith("package:")}
    found = [{"package": pkg, "name": name}
             for pkg, name in BACKUP_PACKAGES.items() if pkg in installed]
    return found, ""


def discover_local_sync_folders(home=None):
    """Synced cloud folders on this PC that may hold photo copies."""
    home = Path(home or Path.home())
    candidates = []
    env = os.environ
    for var, label in (("OneDrive", "OneDrive"), ("OneDriveConsumer", "OneDrive אישי"),
                       ("OneDriveCommercial", "OneDrive עבודה")):
        if env.get(var):
            candidates.append((label, Path(env[var])))
    known = [
        ("Google Drive", home / "Google Drive"),
        ("Google Drive", home / "My Drive"),
        ("Google Drive", home / "הכונן שלי"),
        ("OneDrive", home / "OneDrive"),
        ("Dropbox", home / "Dropbox"),
        ("iCloud Drive", home / "iCloudDrive"),
        ("iCloud Photos", home / "Pictures" / "iCloud Photos"),
        ("Samsung", home / "Samsung"),
        ("תמונות Windows", home / "Pictures"),
        ("הורדות", home / "Downloads"),
    ]
    # Google Drive for desktop mounts as a drive letter on Windows
    if os.name == "nt":
        for letter in "GHIJKLMNOPQRSTUVWXYZ":
            p = Path(f"{letter}:/My Drive")
            if p.exists():
                known.append(("Google Drive (כונן)", p))
    seen, out = set(), []
    for label, path in candidates + known:
        try:
            exists = path.exists()
        except OSError:
            exists = False
        if exists and str(path) not in seen:
            seen.add(str(path))
            out.append({"label": label, "path": str(path)})
    return out


def discover_all(serial="", adb="adb", log=print):
    """Full report: local sync folders + phone backup apps + known dirs."""
    report = {"local_folders": discover_local_sync_folders(),
              "phone_apps": [], "phone_dirs": []}
    if serial:
        apps, err = adb_backup_apps(serial, adb=adb)
        report["phone_apps"] = apps
        if err:
            log(err)
        for d in PHONE_KNOWN_DIRS:
            try:
                r = _adb(serial, ["shell", f"[ -d '{d}' ] && echo yes"],
                         adb=adb, timeout=60)
                if "yes" in r.stdout:
                    report["phone_dirs"].append(d)
            except Exception:
                pass
    return report
