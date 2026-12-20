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
import re
import shutil
import subprocess
from .procutil import popen_hidden, run_hidden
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


# 2.0.0: never download platform-tools when ADB already exists
# somewhere on this computer. Search order: explicit override,
# remembered path, fresh PATH (incl. registry PATH on Windows —
# a hidden-launched gallery may inherit a stale PATH), SDK env
# vars, registry install locations, known SDK/Studio locations,
# then a bounded walk of user folders and drive roots looking for
# platform-tools / android-sdk folders. Directory names only;
# synced cloud folders are never walked (that could download).
_ADB_CACHE = {"path": None, "source": "", "checked_at": 0.0,
              "searched": []}
_ADB_SKIP_DIRS = {
    "node_modules", ".git", ".cache", "cache", "__pycache__",
    "appdata", "$recycle.bin", "system volume information",
    "windows", "program files", "program files (x86)", "programdata",
    "onedrive", "dropbox", "icloudrive", "google drive", "my drive",
    ".photo_sorter", "thumbs", "cloud_mirror", "phone_mirror",
}
_ADB_HINT_DIRS = ("platform-tools", "android-sdk", "android_sdk",
                  "sdk", "android", "adb", "android-tools")


def _adb_exe_name():
    return "adb.exe" if sys.platform.startswith("win") else "adb"


def _adb_ok(path):
    try:
        return bool(path) and Path(path).is_file()
    except OSError:
        return False


def _adb_remembered():
    try:
        import json as _json
        data = _json.loads(
            (Path.home() / ".photo_sorter" / "adb-path.json")
            .read_text(encoding="utf-8"))
        return data.get("path", ""), data.get("source", "")
    except Exception:
        return "", ""


def _adb_remember(path, source):
    try:
        import json as _json
        folder = Path.home() / ".photo_sorter"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "adb-path.json").write_text(
            _json.dumps({"path": str(path), "source": source},
                        ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _windows_registry_values():
    """(path_entries, install_roots) from the registry, Windows only.
    Metadata only; silently empty elsewhere."""
    entries, roots = [], []
    if not sys.platform.startswith("win"):
        return entries, roots
    try:
        import winreg
    except Exception:
        return entries, roots

    def read(hive, key, name):
        try:
            with winreg.OpenKey(hive, key) as k:
                value, _ = winreg.QueryValueEx(k, name)
                return str(value or "")
        except OSError:
            return ""

    for hive, key in (
            (winreg.HKEY_CURRENT_USER, r"Environment"),
            (winreg.HKEY_LOCAL_MACHINE,
             r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        entries += [e for e in read(hive, key, "Path").split(";") if e]
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for key in (r"SOFTWARE\Android Studio",
                    r"SOFTWARE\Google\Android Studio",
                    r"SOFTWARE\WOW6432Node\Android Studio"):
            for name in ("Path", "InstallPath", "SdkPath"):
                value = read(hive, key, name)
                if value:
                    roots.append(value)
        # Uninstall entries: Android Studio / platform-tools installs
        for base in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                     r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(hive, base) as k:
                    count = winreg.QueryInfoKey(k)[0]
                    for i in range(min(count, 400)):
                        try:
                            sub = winreg.EnumKey(k, i)
                        except OSError:
                            break
                        label = read(hive, base + "\\" + sub,
                                     "DisplayName").lower()
                        if "android" in label or "platform-tools" in label:
                            loc = read(hive, base + "\\" + sub,
                                       "InstallLocation")
                            if loc:
                                roots.append(loc)
            except OSError:
                continue
    return entries, roots


def _adb_candidates():
    """(path, source_label) quick candidates, best first."""
    exe = _adb_exe_name()
    home = Path.home()
    out = []

    def add(path, source):
        if path:
            out.append((Path(path), source))

    remembered, remembered_src = _adb_remembered()
    add(remembered, remembered_src or "נמצא קודם ונשמר")
    found = shutil.which("adb") or shutil.which(exe)
    add(found, "PATH של המערכת")
    reg_entries, reg_roots = _windows_registry_values()
    for entry in reg_entries:
        add(Path(os.path.expandvars(entry)) / exe,
            "PATH מהרישום של Windows")
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_SDK_HOME"):
        base = os.environ.get(var)
        if base:
            add(Path(base) / "platform-tools" / exe, f"משתנה {var}")
            add(Path(base) / exe, f"משתנה {var}")
    for root in reg_roots:
        root = Path(os.path.expandvars(root))
        add(root / "platform-tools" / exe, "רישום Windows (התקנת Android)")
        add(root / "sdk" / "platform-tools" / exe,
            "רישום Windows (התקנת Android)")
        add(root / exe, "רישום Windows (התקנת Android)")
    add(adb_install_dir() / exe, "התקנת הגלריה")
    bases = [os.environ.get(v) for v in
             ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)",
              "ProgramData", "APPDATA")]
    for base in bases:
        if not base:
            continue
        b = Path(base)
        for rel in ("Android/Sdk/platform-tools", "Android/android-sdk/platform-tools",
                    "Android/platform-tools", "Google/Android/platform-tools",
                    "scoop/apps/adb/current", "scoop/apps/android-clt/current/platform-tools",
                    "chocolatey/lib/adb/tools/platform-tools",
                    "Microsoft/WinGet/Packages"):
            add(b / rel / exe, "תיקיית SDK מוכרת במחשב")
    for rel in ("Android/Sdk/platform-tools", "AppData/Local/Android/Sdk/platform-tools",
                "Library/Android/sdk/platform-tools", "android-sdk/platform-tools",
                "Android/platform-tools", "platform-tools", "sdk/platform-tools",
                "scoop/apps/adb/current", ".local/share/android-sdk/platform-tools"):
        add(home / rel / exe, "תיקיית משתמש")
    return out


def _adb_deep_search(deadline_sec=25):
    """Bounded walk for an existing adb: user folders + drive
    roots, hint-named folders first. Names/metadata only, synced
    folders skipped, time-boxed so a scan never hangs on it."""
    import time as _time
    exe = _adb_exe_name()
    home = Path.home()
    roots = [home]
    if sys.platform.startswith("win"):
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = Path(f"{letter}:/")
            try:
                if drive.exists():
                    roots.append(drive)
            except OSError:
                continue
    else:
        roots += [Path("/opt"), Path("/usr/local"), Path("/usr/lib")]
    deadline = _time.time() + deadline_sec
    seen = set()
    for root in roots:
        if _time.time() > deadline:
            break
        # Breadth-first, shallow first, hint folders jump the queue.
        queue = [(root, 0)]
        while queue and _time.time() <= deadline:
            folder, depth = queue.pop(0)
            key = str(folder).lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                continue
            subdirs = []
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False):
                        if entry.name.lower() == exe.lower():
                            return entry.path, f"נמצא בחיפוש במחשב: {folder}"
                    elif entry.is_dir(follow_symlinks=False):
                        name = entry.name.lower()
                        if name in _ADB_SKIP_DIRS or name.startswith("."):
                            if name not in (".android",):
                                continue
                        subdirs.append((Path(entry.path), depth + 1,
                                        any(h in name
                                            for h in _ADB_HINT_DIRS)))
                except OSError:
                    continue
            max_depth = 7 if folder == home or depth < 2 else 5
            hints = [d for d in subdirs if d[2] and d[1] <= max_depth]
            rest = [d for d in subdirs if not d[2] and d[1] <= max_depth]
            # User folders: only descend into plausible trees when
            # deep, to keep the whole search fast and metadata-only.
            if depth >= 3:
                rest = [d for d in rest
                        if any(h in d[0].name.lower()
                               for h in _ADB_HINT_DIRS + ("work", "tools",
                                                          "dev", "code"))]
            queue = [(d[0], d[1]) for d in hints] + queue + \
                    [(d[0], d[1]) for d in rest]
    return None, ""


def adb_status(force_search=False):
    """Where ADB already is on this computer (or that it truly is
    not). Cached; force_search re-runs the deep walk."""
    import time as _time
    now = _time.time()
    if (not force_search and _ADB_CACHE["path"]
            and _adb_ok(_ADB_CACHE["path"])):
        return {"found": True, "path": _ADB_CACHE["path"],
                "source": _ADB_CACHE["source"],
                "searched": _ADB_CACHE["searched"]}
    if (not force_search and not _ADB_CACHE["path"]
            and now - _ADB_CACHE["checked_at"] < 600
            and _ADB_CACHE["checked_at"]):
        return {"found": False, "path": "", "source": "",
                "searched": _ADB_CACHE["searched"]}
    searched = ["PATH", "רישום Windows", "משתני SDK",
                "תיקיות SDK/משתמש מוכרות"]
    for path, source in _adb_candidates():
        if _adb_ok(path):
            _ADB_CACHE.update(path=str(path), source=source,
                              checked_at=now, searched=searched)
            _adb_remember(path, source)
            return {"found": True, "path": str(path),
                    "source": source, "searched": searched}
    searched.append("חיפוש בתיקיות המשתמש ובכוננים")
    found, source = _adb_deep_search()
    if found:
        _ADB_CACHE.update(path=found, source=source,
                          checked_at=now, searched=searched)
        _adb_remember(found, source)
        return {"found": True, "path": found, "source": source,
                "searched": searched}
    _ADB_CACHE.update(path=None, source="", checked_at=now,
                      searched=searched)
    return {"found": False, "path": "", "source": "",
            "searched": searched}


def find_adb(adb="adb"):
    """Locate an existing adb anywhere on this computer.

    PHOTO_SORTER_ADB, when set, is authoritative (tests / power
    users). Otherwise: remembered path, PATH (incl. registry
    PATH), SDK env vars, registry install locations, known SDK
    folders, then a bounded deep walk. Metadata only; this never
    downloads anything. Returns path or None."""
    if adb and adb != "adb":
        return adb if Path(adb).exists() or shutil.which(adb) else None
    override = os.environ.get("PHOTO_SORTER_ADB")
    exe = _adb_exe_name()
    if override:
        p = Path(override).expanduser()
        if p.is_dir():
            p = p / exe
        return str(p) if p.exists() else None
    status = adb_status()
    return status["path"] or None


ADB_MISSING_HE = ("לא נמצא ADB בכל המחשב (נבדקו PATH, רישום "
                  "Windows, תיקיות SDK ותיקיות המשתמש), אז הטלפון "
                  "דולג בסריקה הזו. שאר המקורות ממשיכים כרגיל. "
                  "אפשר להתקין ADB (platform-tools של Google) "
                  "בלחיצה אחת מהגלריה — רק באישורך — ואז לחבר "
                  "את הטלפון ב-USB עם USB debugging.")


def install_platform_tools(log=print):
    """Download official platform-tools ONLY if no ADB exists
    anywhere on this computer (user-approved; caller enforces
    confirm). An existing ADB is used as-is, nothing downloaded."""
    status = adb_status(force_search=True)
    if status["found"]:
        log(f"נמצא ADB קיים במחשב: {status['path']} "
            f"({status['source']}) — לא מוריד כלום, משתמש בקיים.")
        return status["path"]
    import io
    import urllib.request
    import zipfile
    if sys.platform.startswith("win"):
        name = "platform-tools-latest-windows.zip"
    elif sys.platform == "darwin":
        name = "platform-tools-latest-darwin.zip"
    else:
        name = "platform-tools-latest-linux.zip"
    url = f"https://dl.google.com/android/repository/{name}"
    log(f"לא נמצא ADB במחשב. מוריד platform-tools רשמי מ-Google: {url}")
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
    _ADB_CACHE.update(path=None, checked_at=0.0)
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



# ------------------------------------------------- phones 2.2.0
# Several phones at once: every phone is its own source
# adb:<serial> with its own mirror folder, so scan/approval/
# missing/deletion never mix between phones. The accounts screen
# shows ADB itself (existing-first search, 2.0.0), every connected
# phone with its real state (device / unauthorized / offline /
# ...), and in Hebrew what to do for each state.
PHONE_STATE_LABELS = {
    "device": "✅ מחובר ומוכן לסריקה",
    "unauthorized": "🔐 מחובר אבל לא אושר בטלפון (unauthorized)",
    "offline": "⚠️ לא מגיב (offline)",
    "recovery": "⚠️ במצב recovery — לא לסריקה",
    "bootloader": "⚠️ במצב bootloader — לא לסריקה",
    "sideload": "⚠️ במצב sideload — לא לסריקה",
    "authorizing": "🔐 מחכה לאישור בטלפון…",
    "connecting": "⏳ מתחבר…",
}
PHONE_STATE_ACTIONS = {
    "device": "אפשר לסרוק את הטלפון הזה בנפרד, או את כל "
              "הטלפונים יחד — כל אחד מקור נפרד.",
    "unauthorized": "פתח את מסך הטלפון ואשר את חלון ה-RSA "
                    "(\"Allow USB debugging\"), סמן \"Always allow "
                    "from this computer\" אם מוצע, ואז לחץ בדוק שוב. "
                    "אם החלון לא קופץ: נתק וחבר USB, או בטלפון "
                    "אפשרויות מפתחים → Revoke USB debugging "
                    "authorizations וחבר שוב.",
    "offline": "נתק וחבר את כבל ה-USB (נסה כבל/יציאה אחרים, "
               "הטלפון פתוח), או חבר מחדש ב-Wi-Fi ADB למטה, "
               "ואז לחץ בדוק שוב.",
    "recovery": "הפעל את הטלפון רגיל (לא recovery) וחבר שוב.",
    "bootloader": "הפעל את הטלפון רגיל (לא bootloader) וחבר שוב.",
    "sideload": "הפעל את הטלפון רגיל וחבר שוב.",
    "authorizing": "אשר את חלון ה-RSA בטלפון ואז לחץ בדוק שוב.",
    "connecting": "חכה רגע ולחץ בדוק שוב.",
}
PHONE_INSTRUCTIONS = [
    "בטלפון: הגדרות → אודות הטלפון → לחץ 7 פעמים על מספר "
    "הגרסה (Build number) כדי לפתוח אפשרויות מפתחים.",
    "הגדרות → אפשרויות מפתחים → הפעל USB debugging "
    "(ניפוי באגים ב-USB).",
    "חבר את הטלפון למחשב בכבל USB, פתח את נעילת המסך, ובחר "
    "בטלפון מצב העברת קבצים (File transfer) אם נשאלת.",
    "אשר בטלפון את חלון ה-RSA: Allow USB debugging "
    "(אפשר תמיד מהמחשב הזה), ואז לחץ כאן בדוק שוב.",
    "כמה טלפונים במקביל: חבר את כולם — כל טלפון מופיע כאן "
    "בנפרד לפי שם/מספר סידורי, נסרק כמקור נפרד, ומחיקה "
    "מהטלפון הולכת רק לטלפון של העותק.",
    "רקע בלי לפתוח מסך: אחרי אישור ראשון (USB debugging + "
    "Allow תמיד מהמחשב הזה, ופתיחת נעילה אחת אחרי הפעלה מחדש "
    "של הטלפון), ADB מורשה עובד גם כשהמסך כבוי/נעול — הגלריה "
    "מנסה לסרוק ברקע בלי להעיר את המסך. רק אם הטלפון הופעל "
    "מחדש ועדיין לא נפתח פעם אחת, או היצרן חוסם, היא מחכה "
    "לפתיחת נעילה וממשיכה לבד. היא לא עוקפת PIN/טביעה/פנים.",
    "סנכרון רקע אוטומטי: במסך הטלפונים אפשר להדליק באישורך "
    "העברה אוטומטית כשהטלפון בטעינה ו/או בבית ב-Wi-Fi ADB "
    "(אותה רשת). הגלריה בודקת כל דקה, מחברת לבד טלפון Wi-Fi "
    "מצומד שנמצא ברשת (mDNS), ומושכת רק חדשות/שונות — גם "
    "בלילה וגם עם מסך כבוי. אפשר להגביל ללילה בלבד.",
    "גיבוי ענן כמקור: אם בטלפון דולק גיבוי תמונות ל-OneDrive/"
    "Google Photos/Dropbox, חבר את החשבון במסך הענן — הגלריה "
    "סורקת את הענן גם כשהטלפון כבוי לגמרי. Google Photos: "
    "ה-API לא רואה ספרייה קיימת, לכן Takeout; OneDrive/Dropbox "
    "עובדים ישירות.",
    "Keep-awake באישורך: במסך הטלפונים אפשר להדליק 'השאר מסך ער "
    "בזמן סריקה'. אז בזמן סריקה בלבד מופעל svc power stayon "
    "(מסך ער כשהטלפון מחובר לחשמל/USB), זמן כיבוי המסך מוארך "
    "זמנית, ונשלח wakeup תקופתי; בסוף הכול מוחזר למצב הקודם.",
    "אפליקציית ליווי בטלפון לא נדרשת לדרך הזו. היא תידרש רק "
    "אם רוצים העברה גם בלי מחשב דולק ובלי גיבוי ענן, או אחרי "
    "הפעלה מחדש בלי פתיחה ראשונה — אז צריך התקנה + הרשאות "
    "תמונות/התראות/סוללה בטלפון. לא נבנתה בגרסה זו.",
    "Wi-Fi ADB (אנדרואיד 11+): אפשרויות מפתחים → Wireless "
    "debugging → Pair device with pairing code. הזן כאן את "
    "כתובת הצימוד (IP:port) + קוד הצימוד, ואת כתובת החיבור "
    "(IP:port שמופיעה במסך Wireless debugging הראשי — "
    "פורט אחר מהצימוד), ולחץ חבר ב-Wi-Fi. הטלפון והמחשב "
    "חייבים להיות על אותה רשת Wi-Fi.",
]


def _phones_registry_path():
    return Path.home() / ".photo_sorter" / "phones.json"


def _phones_registry():
    try:
        import json as _json
        data = _json.loads(_phones_registry_path()
                           .read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def phone_label(serial):
    """Display label for adb:<serial> (model remembered locally)."""
    entry = _phones_registry().get(str(serial)) or {}
    label = entry.get("label") or entry.get("model") or ""
    return f"📱 {label}" if label else f"📱 טלפון {serial}"


def parse_adb_devices(output):
    """Parse `adb devices -l` into device dicts (pure, testable)."""
    devices = []
    for line in str(output or "").splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") \
                or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        props = {}
        for part in parts[2:]:
            if ":" in part:
                key, _, value = part.partition(":")
                props[key] = value
        model = (props.get("model") or "").replace("_", " ").strip()
        devices.append({
            "serial": serial,
            "state": state,
            "ready": state == "device",
            "model": model,
            "product": props.get("product", ""),
            "device_name": props.get("device", ""),
            "transport_id": props.get("transport_id", ""),
            "connection": ("Wi-Fi" if (":" in serial
                                       or "_adb-tls" in serial)
                           else "USB"),
            "source_id": f"adb:{serial}",
            "state_label": PHONE_STATE_LABELS.get(
                state, f"⚠️ מצב {state}"),
            "action": PHONE_STATE_ACTIONS.get(
                state, "נתק וחבר שוב את הטלפון, ואז לחץ בדוק שוב."),
        })
    return devices


_PHONES_CACHE = {"at": 0.0, "key": None, "value": None}


def phones_state(adb="adb", force_search=False):
    """Cached wrapper (2.2.2): UI polling must not spawn
    `adb devices` every second. 8s cache; force_search bypasses."""
    import copy as _copy
    import time as _time
    key = (str(adb), bool(os.environ.get("PHOTO_SORTER_ADB")))
    now = _time.time()
    if (not force_search and _PHONES_CACHE["value"] is not None
            and _PHONES_CACHE["key"] == key
            and now - _PHONES_CACHE["at"] < 8):
        return _copy.deepcopy(_PHONES_CACHE["value"])
    value = _phones_state_uncached(adb=adb, force_search=force_search)
    _PHONES_CACHE.update(at=now, key=key, value=_copy.deepcopy(value))
    return value


def _phones_state_uncached(adb="adb", force_search=False):
    """ADB + every connected phone, for the accounts screen.

    Existing ADB first (2.0.0 search); installing is offered only
    when truly missing. Ready model names are remembered locally
    (phones.json) so source labels stay readable when the phone
    is unplugged. No photo is touched here."""
    override = os.environ.get("PHOTO_SORTER_ADB") \
        if adb == "adb" else None
    if override or (adb and adb != "adb"):
        exe = find_adb(adb)
        status = {"found": bool(exe), "path": exe or "",
                  "source": "PHOTO_SORTER_ADB" if override else adb,
                  "searched": []}
    else:
        status = adb_status(force_search=force_search)
        exe = status["path"] or None
    devices, error = [], ""
    if exe:
        try:
            proc = run_hidden([exe, "devices", "-l"],
                                  capture_output=True, text=True,
                                  timeout=30)
            devices = parse_adb_devices(proc.stdout)
            if proc.returncode != 0 and not devices:
                error = (proc.stderr or proc.stdout or "").strip()[:300]
        except Exception as exc:
            error = f"ADB לא ענה: {exc}"
    registry = _phones_registry()
    changed = False
    for dev in devices:
        known = registry.get(dev["serial"]) or {}
        label = known.get("label") or dev["model"] or ""
        dev["label"] = label or f"טלפון {dev['serial']}"
        if dev["ready"] and dev["model"] and \
                known.get("model") != dev["model"]:
            registry[dev["serial"]] = {
                **known, "model": dev["model"],
                "label": known.get("label") or dev["model"]}
            changed = True
    if changed:
        try:
            import json as _json
            path = _phones_registry_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_json.dumps(registry,
                                        ensure_ascii=False,
                                        indent=2),
                            encoding="utf-8")
        except OSError:
            pass
    for dev in devices:
        if dev["ready"]:
            try:
                dev.update(phone_power_state(dev["serial"], adb=adb))
            except Exception:
                dev.update({"screen_on": None, "locked": None,
                            "charging": None, "battery_level": None,
                            "lock_label": "מצב מסך לא ידוע",
                            "lock_action": ""})
            if dev.get("locked"):
                dev["action"] = (
                    "🔐 המסך נעול, אבל אחרי אישור ראשון הסריקה "
                    "עובדת ברקע גם ככה. רק אם הטלפון הופעל מחדש "
                    "ועדיין לא נפתח פעם אחת צריך לפתוח נעילה. "
                    + dev["action"])
    ready = [d for d in devices if d["ready"]]
    if not status["found"]:
        summary = ("לא נמצא ADB בכל המחשב — אפשר להתקין בלחיצה "
                   "אחת למטה (רק באישורך), ואז לחבר טלפון.")
    elif ready:
        locked_n = sum(1 for d in ready if d.get("locked"))
        summary = (f"{len(ready)} טלפון/ים מוכנים לסריקה"
                   + (f" ({locked_n} עם מסך נעול — פתח נעילה "
                      " — סריקת רקע עדיין אפשרית)" if locked_n else "")
                   + (f", ועוד {len(devices) - len(ready)} "
                      "מחכים לאישור/חיבור" if len(devices) > len(ready)
                      else "") + ".")
    elif devices:
        summary = ("טלפון מחובר אבל עדיין לא מוכן — ראה מה לעשות "
                   "ליד כל טלפון, ואז לחץ בדוק שוב.")
    else:
        summary = ("ADB קיים במחשב, אבל לא מחובר טלפון. חבר USB "
                   "עם USB debugging ואשר RSA בטלפון, או חבר "
                   "ב-Wi-Fi ADB למטה.")
    return {"adb": status, "devices": devices,
            "ready_count": len(ready), "error": error,
            "summary": summary,
            "instructions": PHONE_INSTRUCTIONS}


def _valid_host_port(value):
    import re as _re
    return bool(_re.fullmatch(
        r"[A-Za-z0-9_.\-]+:\d{1,5}", str(value or "").strip()))


def adb_connect_wifi(address, pair_address="", pair_code="",
                     adb="adb"):
    """Wireless debugging connect (Android 11+ pair + connect).

    The pairing code is used once for `adb pair` and never stored
    or logged. Returns phones_state plus a Hebrew log."""
    address = str(address or "").strip()
    pair_address = str(pair_address or "").strip()
    pair_code = str(pair_code or "").strip()
    if not _valid_host_port(address):
        raise ValueError("כתובת חיבור Wi-Fi לא תקינה — צריך "
                         "IP:port מהמסך Wireless debugging "
                         "בטלפון, למשל 192.168.1.20:37123")
    if pair_code and not _valid_host_port(pair_address):
        raise ValueError("לצימוד צריך גם כתובת צימוד IP:port "
                         "(Pair device with pairing code) וגם קוד.")
    exe = find_adb(adb)
    if not exe:
        raise ValueError(ADB_MISSING_HE)
    log = []
    if pair_code:
        proc = run_hidden([exe, "pair", pair_address, pair_code],
                              capture_output=True, text=True,
                              timeout=60)
        out = (proc.stdout or proc.stderr or "").strip()
        if "Successfully paired" not in out and \
                proc.returncode != 0:
            raise ValueError("הצימוד נכשל: " + out[:200] +
                             " — בדוק שהקוד והכתובת מהמסך הנוכחי "
                             "בטלפון ושהרשת אותה רשת.")
        log.append("הצימוד עם הטלפון הצליח.")
    proc = run_hidden([exe, "connect", address],
                          capture_output=True, text=True, timeout=60)
    out = (proc.stdout or proc.stderr or "").strip()
    if "connected to" not in out.lower() and \
            "already connected" not in out.lower():
        raise ValueError("חיבור ה-Wi-Fi נכשל: " + out[:200] +
                         " — בדוק כתובת/פורט חיבור (לא פורט "
                         "הצימוד), אותה רשת Wi-Fi, ו-Wireless "
                         "debugging דולק בטלפון.")
    log.append(f"מחובר ב-Wi-Fi ADB: {address}")
    state = phones_state(adb=adb)
    state["log"] = log
    return state


def _adb(serial, args, adb="adb", timeout=120):
    exe = find_adb(adb)
    if not exe:
        raise FileNotFoundError(ADB_MISSING_HE)
    cmd = [exe] + (["-s", serial] if serial else []) + args
    return run_hidden(cmd, capture_output=True, text=True, timeout=timeout)


# ------------------------------------------------- screen lock 2.3.0
# A locked phone can make ADB inventory return 0 / hang. We never
# bypass PIN/biometrics: we detect lock/screen/charging, tell the
# user clearly, wait and auto-resume when unlocked. Keep-awake is
# opt-in only and always restored after the scan.
def parse_phone_power(power="", window="", battery="",
                      stay_on="", screen_timeout=""):
    """Pure parser for dumpsys power/window/battery (testable)."""
    text = "\n".join(str(x or "") for x in (power, window, battery))
    wake = re.search(r"mWakefulness=(\w+)", text)
    display = re.search(r"Display Power:\s*state=(\w+)", text)
    screen_on = None
    if display:
        screen_on = display.group(1).upper() == "ON"
    elif wake:
        screen_on = wake.group(1).lower() in ("awake", "dreaming")
    locked = None
    for pat in (r"mShowingLockscreen=(true|false)",
                r"mDreamingLockscreen=(true|false)",
                r"isStatusBarKeyguard=(true|false)",
                r"isKeyguardShowing=(true|false)",
                r"keyguardShowing=(true|false)"):
        m = re.search(pat, text, re.I)
        if m:
            locked = m.group(1).lower() == "true"
            if locked:
                break
    if locked is None and re.search(
            r"mCurrentFocus=.*(?:Keyguard|LockScreen)", text):
        locked = True
    charging = None
    powered = re.findall(r"(?:AC|USB|Wireless|Dock) powered:\s*"
                         r"(true|false)", text, re.I)
    if powered:
        charging = any(v.lower() == "true" for v in powered)
    level_m = re.search(r"^\s*level:\s*(\d+)", text, re.M)
    level = int(level_m.group(1)) if level_m else None
    def _int_or_none(v):
        try:
            return int(str(v).strip())
        except Exception:
            return None
    if locked:
        label = "🔐 מסך נעול"
        action = ("פתח את נעילת המסך בטלפון (PIN/טביעת אצבע/פנים). "
                  "הסריקה מחכה וממשיכה לבד כשנפתח — לא צריך "
                  "להתחיל מחדש.")
    elif locked is False:
        label = "🔓 מסך פתוח" + ("" if screen_on else " (כבוי)")
        action = ""
    else:
        label = "מצב מסך לא ידוע"
        action = ""
    return {"screen_on": screen_on, "locked": locked,
            "charging": charging, "battery_level": level,
            "stay_on_while_plugged_in": _int_or_none(stay_on),
            "screen_off_timeout": _int_or_none(screen_timeout),
            "lock_label": label, "lock_action": action}


def phone_power_state(serial, adb="adb"):
    """Screen on/off, locked, charging, battery for one phone."""
    cmd = ("dumpsys power; echo __PS_WINDOW__; "
           "dumpsys window policy; echo __PS_BATTERY__; "
           "dumpsys battery; echo __PS_SETTINGS__; "
           "settings get global stay_on_while_plugged_in; "
           "settings get system screen_off_timeout")
    r = _adb(serial, ["shell", cmd], adb=adb, timeout=30)
    out = r.stdout or ""
    parts = out.split("__PS_WINDOW__")
    power = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    parts = rest.split("__PS_BATTERY__")
    window = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    parts = rest.split("__PS_SETTINGS__")
    battery = parts[0] if parts else ""
    settings = (parts[1] if len(parts) > 1 else "").strip().splitlines()
    return parse_phone_power(
        power, window, battery,
        stay_on=settings[0] if settings else "",
        screen_timeout=settings[1] if len(settings) > 1 else "")


def wait_for_phone_unlock(serial, adb="adb", timeout_sec=600,
                          poll_sec=5, log=print, should_cancel=None,
                          sleep=None, power_fn=None):
    """Wait (auto-resume) until unlocked. Unknown lock = proceed.

    Returns (ok, power_state). Never tries to bypass the lock;
    wakeup only turns the lock screen on so the user can unlock.
    """
    import time as _time
    sleep = sleep or _time.sleep
    power_fn = power_fn or (lambda: phone_power_state(serial, adb=adb))
    deadline = _time.time() + max(0, timeout_sec)
    announced = False
    while True:
        try:
            power = power_fn()
        except Exception:
            return True, {"locked": None}
        if not power.get("locked"):
            if announced:
                log("🔓 הטלפון נפתח — ממשיך את הסריקה לבד.")
            return True, power
        if should_cancel and should_cancel():
            return False, power
        if _time.time() >= deadline:
            log("🔐 הטלפון עדיין נעול אחרי המתנה — הסריקה של "
                "הטלפון הזה דולגה. פתח נעילה וסרוק שוב; "
                "התמונות שכבר בגלריה לא נגעו.")
            return False, power
        if not announced:
            log("🔐 מסך הטלפון נעול. פתח את נעילת המסך בטלפון — "
                "אני מחכה כאן וממשיך לבד כשנפתח (עד 10 דקות). "
                "לא עוקף PIN/טביעת אצבע.")
            announced = True
            try:
                _adb(serial, ["shell", "input", "keyevent", "224"],
                     adb=adb, timeout=15)
            except Exception:
                pass
        sleep(poll_sec)


class PhoneKeepAwake:
    """Opt-in keep-awake during a scan, restored afterwards.

    svc power stayon (screen stays on while plugged in) + temporary
    long screen_off_timeout + periodic KEYCODE_WAKEUP (a shell
    wake-lock substitute; Android has no plain shell wake lock).
    Previous stay_on/timeout values are restored on exit, also on
    error. Does not unlock the phone.
    """

    def __init__(self, serial, adb="adb", enabled=False, log=print,
                 wake_interval=45):
        self.serial, self.adb = serial, adb
        self.enabled, self.log = bool(enabled), log
        self.wake_interval = wake_interval
        self._stop = None
        self._thread = None
        self._prev_stay_on = None
        self._prev_timeout = None

    def _shell(self, *args):
        try:
            return _adb(self.serial, ["shell", *args],
                        adb=self.adb, timeout=30)
        except Exception:
            return None

    def __enter__(self):
        if not self.enabled:
            return self
        try:
            power = phone_power_state(self.serial, adb=self.adb)
            self._prev_stay_on = power.get("stay_on_while_plugged_in")
            self._prev_timeout = power.get("screen_off_timeout")
        except Exception:
            pass
        self._shell("input", "keyevent", "224")  # WAKEUP
        self._shell("svc", "power", "stayon", "true")
        self._shell("settings", "put", "system",
                    "screen_off_timeout", "2147483647")
        self.log("☀️ Keep-awake פעיל באישורך בזמן הסריקה "
                 "(svc power stayon + wakeup תקופתי). "
                 "בסוף הסריקה הכול מוחזר למצב הקודם.")
        import threading as _threading
        self._stop = _threading.Event()
        def _wake_loop():
            while not self._stop.wait(self.wake_interval):
                self._shell("input", "keyevent", "224")
        self._thread = _threading.Thread(target=_wake_loop,
                                         daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        if not self.enabled:
            return False
        if self._stop:
            self._stop.set()
        # Restore stay_on_while_plugged_in bits: 1=AC 2=USB 4=wireless
        prev = self._prev_stay_on
        if prev:
            modes = [name for bit, name in
                     ((1, "ac"), (2, "usb"), (4, "wireless"))
                     if prev & bit]
            self._shell("svc", "power", "stayon",
                        modes[0] if len(modes) == 1 else "true")
            if len(modes) > 1:
                self._shell("settings", "put", "global",
                            "stay_on_while_plugged_in", str(prev))
        else:
            self._shell("svc", "power", "stayon", "false")
        if self._prev_timeout:
            self._shell("settings", "put", "system",
                        "screen_off_timeout",
                        str(self._prev_timeout))
        self.log("🌙 Keep-awake כובה והוחזר למצב הקודם.")
        return False


def parse_adb_mdns(output):
    """Parse `adb mdns services` -> [{name,address}] connectable."""
    out = []
    for line in str(output or "").splitlines():
        line = line.strip()
        if "_adb-tls-connect._tcp" not in line:
            continue
        parts = line.split()
        address = parts[-1] if parts else ""
        if _valid_host_port(address):
            out.append({"name": parts[0], "address": address})
    return out


def adb_mdns_connect(adb="adb", log=print):
    """Auto-connect paired Wi-Fi ADB phones seen on the home LAN.

    Pairing is one-time in the phone; after that the connect port
    changes, so mDNS rediscovery is how background Wi-Fi ADB keeps
    working without the user typing IP:port again. Screen can be
    off; Wireless debugging must stay on in the phone.
    """
    exe = find_adb(adb)
    if not exe:
        return {"connected": [], "error": ADB_MISSING_HE}
    try:
        proc = run_hidden([exe, "mdns", "services"],
                          capture_output=True, text=True, timeout=30)
    except Exception as e:
        return {"connected": [], "error": str(e)}
    connected = []
    for svc in parse_adb_mdns(proc.stdout):
        try:
            r = run_hidden([exe, "connect", svc["address"]],
                           capture_output=True, text=True, timeout=30)
            out = ((r.stdout or "") + (r.stderr or "")).lower()
            if "connected" in out:
                connected.append(svc["address"])
                log(f"📶 טלפון Wi-Fi ADB נמצא בבית וחובר לבד: "
                    f"{svc['address']}")
        except Exception:
            continue
    return {"connected": connected, "error": ""}


def background_sync_decision(dev, hour=None, night_only=False,
                             last_run=0, now=0, cooldown_sec=4 * 3600,
                             newly_seen=False):
    """Pure decision: auto-transfer this phone now? (2.3.0)

    Background means screen off/locked is fine (authorized ADB).
    Triggers: charging, or Wi-Fi ADB (= at home on the same LAN).
    night_only limits to 22:00-07:00. Cooldown per phone unless it
    just appeared (plugged in / came home).
    """
    if not dev.get("ready"):
        return False, "לא מוכן ב-ADB"
    charging = bool(dev.get("charging"))
    wifi = dev.get("connection") == "Wi-Fi"
    if not (charging or wifi):
        return False, "לא בטעינה ולא ב-Wi-Fi בבית"
    if night_only and hour is not None and not (hour >= 22 or hour < 7):
        return False, "מוגבל ללילה בלבד"
    if not newly_seen and now and last_run and \
            now - last_run < cooldown_sec:
        return False, "כבר סונכרן לאחרונה"
    why = "בטעינה" if charging else "בבית ב-Wi-Fi"
    return True, why


def adb_phone_inventory(serial, adb="adb", full=True, include_videos=False,
                        include_cache=False, log=print):
    """List every image on the phone. full=True scans all /sdcard.

    Returns list of remote paths. Uses `find` on-device; falls back to
    known dirs if find is unavailable.

    2.2.1: never silently return [] for a ready phone. /sdcard is a
    symlink on Samsung/Android (to /storage/emulated/0), and toybox
    find does not always descend a symlinked root without a trailing
    slash -- that made a ready SM phone discover 0 photos with an
    empty approval dialog. Now: trailing-slash root, parenthesised
    -iname group, stderr/returncode logged (not swallowed), extension
    filter re-checked in Python, and a plain-find fallback over the
    known photo dirs + /storage/emulated/0 when the first pass is 0.
    """
    exts = IMAGE_EXTS | (VIDEO_EXTS if include_videos else set())
    name_args = []
    for i, ext in enumerate(sorted(exts)):
        if i:
            name_args.append("-o")
        name_args += ["-iname", f"*{ext}"]

    def run_find(root_path, grouped=True):
        if grouped:
            grouped_args = " ".join(
                a if a in ("-o", "-iname") else f"'{a}'"
                for a in name_args)
            inner = "-type f \\(" + " " + grouped_args + " \\)"
        else:
            inner = "-type f"
        cmd = f"find {root_path} {inner}"
        r = _adb(serial, ["shell", cmd], adb=adb, timeout=1800)
        found = []
        for ln in r.stdout.splitlines():
            ln = ln.strip()
            if not ln.startswith("/"):
                continue
            ln = re.sub(r"/+", "/", ln)
            if Path(ln).suffix.lower() not in exts:
                continue
            if not include_cache and any(
                    part in ln for part in SKIP_PHONE_PARTS):
                continue
            found.append(ln)
        err = (r.stderr or "").strip().splitlines()
        if r.returncode != 0 or (not found and err):
            log(f"{root_path}: find החזיר {len(found)} תמונות"
                + (f" (שגיאה: {err[0][:160]})" if err else ""))
        return found

    roots = ["/sdcard/"] if full else [d + "/" for d in PHONE_KNOWN_DIRS]
    paths = []
    for root_path in roots:
        try:
            found = run_find(root_path)
        except Exception as e:
            log(f"{root_path}: שגיאה {e}")
            found = []
        paths.extend(found)
        log(f"{root_path}: {len(found)} תמונות")
    if not paths:
        # Fallback: plain find (no -iname grouping) over the real
        # storage path and known photo dirs, filtered in Python.
        log("האיתור הראשון בטלפון החזיר 0 — מנסה דרך חלופית "
            "(/storage/emulated/0 ותיקיות תמונות מוכרות)")
        fallback_roots = ["/storage/emulated/0/"] + \
            [d + "/" for d in PHONE_KNOWN_DIRS]
        for root_path in fallback_roots:
            try:
                found = run_find(root_path, grouped=False)
            except Exception as e:
                log(f"{root_path}: שגיאה {e}")
                continue
            if found:
                log(f"{root_path}: {len(found)} תמונות (דרך חלופית)")
            paths.extend(found)
            if paths and root_path.startswith("/storage/"):
                break
    # dedupe, keep order; /sdcard/X and /storage/emulated/0/X are
    # the same file -- keep the /sdcard spelling for pull/delete.
    seen, out = set(), []
    for pth in paths:
        key = pth
        for prefix in ("/storage/emulated/0/", "/storage/self/primary/"):
            if key.startswith(prefix):
                key = "/sdcard/" + key[len(prefix):]
        if key not in seen:
            seen.add(key)
            out.append(key)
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
    safe_serial = "".join(c if c.isalnum() or c in "._-" else "_"
                          for c in serial)
    base = dest / safe_serial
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
