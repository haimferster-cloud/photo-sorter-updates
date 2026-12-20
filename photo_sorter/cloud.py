"""Cloud accounts + sources: Google, Microsoft, Dropbox, manual.

2.1.0 regular cloud connection: OneDrive, Google Drive and
Dropbox connect in the browser through rclone's own built-in
OAuth client -- no Azure, no card and no manual app registration
by the user. The consent screen honestly says "rclone"; its
shared client can be rate-limited, and Google says the shared
Drive client is being retired during 2026. A user's own Client
ID remains an advanced option only. Connecting and discovery are
metadata-only: no cloud photo is downloaded to the PC. A deep
scan downloads only new/changed copies to the local mirror, and
only after separate per-source approval (existing pipeline rule).

Google Drive, OneDrive, Google Photos (+Takeout).

Honest API limits (checked Dec 2026):
- Google Photos Library API: since 31 Mar 2025 it can ONLY see media
  the app itself created/uploaded. It cannot list/search/delete the
  user's existing library. Existing library access = Google Takeout
  import (full copy) or the interactive Picker (user selects items).
  There is NO API delete for Google Photos.
- Google Drive / OneDrive / Dropbox: regular browser OAuth via
  rclone's built-in client, or advanced own-client OAuth. Direct
  Microsoft Graph still needs a registered client_id -- that is
  exactly why the regular route does not ask the user for one.

Tokens are stored locally in ~/.photo_sorter/tokens.json.
Downloads mirror into ~/.photo_sorter/cloud_mirror/<service>/ so the
same tagging/gallery/dedupe pipeline works on everything.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import time
import zipfile
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HOME = Path.home() / ".photo_sorter"
CONFIG_PATH = HOME / "cloud.json"
TOKENS_PATH = HOME / "tokens.json"
MIRROR = HOME / "cloud_mirror"
RCLONE_CONFIG = HOME / "rclone.conf"
RCLONE_DIR = HOME / "rclone"
# Regular one-click connection remotes, in our isolated config.
RCLONE_REMOTES = {"google": "photo_gallery_google_drive",
                  "microsoft": "photo_gallery_onedrive",
                  "dropbox": "photo_gallery_dropbox"}
RCLONE_TYPES = {"google": "drive", "microsoft": "onedrive",
                "dropbox": "dropbox"}
RCLONE_ID_PREFIX = "rclone:"

GOOGLE_SCOPES = ("openid email profile "
                 "https://www.googleapis.com/auth/drive "
                 "https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata")
MS_SCOPES = "offline_access Files.ReadWrite User.Read"
DROPBOX_SCOPES = ("account_info.read files.metadata.read "
                  "files.content.read files.content.write")

# Provider catalog for the accounts screen. `service` is the OAuth
# token/config key (None = no third-party API exists; honest manual
# route). Permissions are what the gallery can actually do.
PROVIDERS = [
    {"id": "google-drive", "service": "google", "icon": "☁️",
     "name": "Google Drive",
     "desc": "חיבור רגיל בלחיצה בדפדפן דרך rclone — בלי Google "
             "Cloud, בלי Client ID ובלי מפתחים. מסך האישור יגיד "
             "rclone. שים לב: Google הודיעה שהלקוח המשותף של "
             "rclone יפרוש במהלך 2026, אז ייתכן שבהמשך יידרש "
             "חיבור מתקדם. האיתור לא מוריד תמונות למחשב.",
     "can_read": True, "can_delete": True,
     "read_label": "קריאה: רשימת תמונות ומטא-דאטה",
     "delete_label": "מחיקה: לפח Drive, רק באישור שלך",
     "setup_url": "https://drive.google.com/",
     "setup_steps": [
         "לחץ חבר חשבון בדפדפן ואשר את rclone מול Google.",
         "זהו. בלי פרויקט, בלי Client ID ובלי כרטיס.",
         "Client ID אישי הוא אפשרות מתקדמת בלבד, למטה."],
     "needs_secret": True},
    {"id": "google-photos", "service": "google", "icon": "🌈",
     "name": "Google Photos",
     "desc": "מחובר דרך אותו חשבון Google. מגבלת API אמיתית: "
             "מ-31.3.2025 רואים רק תוכן שהאפליקציה יצרה, לא את "
             "הספרייה הקיימת. הספרייה המלאה נכנסת דרך Takeout.",
     "can_read": False, "can_delete": False,
     "read_label": "קריאה: רק תוכן שהאפליקציה יצרה (מגבלת Google)",
     "delete_label": "מחיקה: אין API — ידנית ב-photos.google.com",
     "setup_url": "https://takeout.google.com/",
     "setup_steps": [
         "חבר קודם את חשבון Google בכרטיס Google Drive.",
         "לספרייה המלאה: הורד Google Takeout (Google Photos).",
         "בגלריה: סריקה → Google Photos / Takeout, ובחר את ה-ZIP."],
     "needs_secret": True, "shares_service": "google-drive"},
    {"id": "onedrive", "service": "microsoft", "icon": "☁️",
     "name": "OneDrive / Microsoft",
     "desc": "חיבור רגיל בלחיצה בדפדפן דרך rclone — בלי Azure, "
             "בלי כרטיס ובלי App registration. מסך האישור של "
             "Microsoft יגיד rclone, כי זה הלקוח המובנה שלו. "
             "האיתור לא מוריד תמונות למחשב.",
     "can_read": True, "can_delete": True,
     "read_label": "קריאה: רשימת תמונות ומטא-דאטה",
     "delete_label": "מחיקה: לסל המחזור של OneDrive, רק באישור",
     "setup_url": "https://onedrive.live.com/",
     "setup_steps": [
         "לחץ חבר חשבון בדפדפן ואשר את rclone מול Microsoft.",
         "זהו. בלי Azure, בלי כרטיס ובלי Client ID.",
         "Client ID אישי הוא אפשרות מתקדמת בלבד, למטה."],
     "needs_secret": False},
    {"id": "dropbox", "service": "dropbox", "icon": "📦",
     "name": "Dropbox",
     "desc": "חיבור רגיל בלחיצה בדפדפן דרך rclone — בלי ליצור "
             "אפליקציית Dropbox ובלי App key. מסך האישור יגיד "
             "rclone. האיתור לא מוריד תמונות למחשב.",
     "can_read": True, "can_delete": True,
     "read_label": "קריאה: רשימת תמונות ומטא-דאטה",
     "delete_label": "מחיקה: לפח Dropbox, רק באישור שלך",
     "setup_url": "https://www.dropbox.com/home",
     "setup_steps": [
         "לחץ חבר חשבון בדפדפן ואשר את rclone מול Dropbox.",
         "זהו. בלי App Console ובלי App key.",
         "App key אישי הוא אפשרות מתקדמת בלבד, למטה."],
     "needs_secret": True},
    {"id": "icloud", "service": None, "icon": "🍎",
     "name": "iCloud",
     "desc": "ל-Apple אין API פתוח לתוכניות חיצוניות לספריית "
             "iCloud Photos/Drive. לא ממציאים חיבור: נכנסים "
             "ל-icloud.com, או מייצאים מהטלפון/מחשב. תיקיית "
             "iCloud מסונכרנת פעילה לא נסרקת דרך המחשב.",
     "can_read": False, "can_delete": False,
     "read_label": "קריאה: אין API חיצוני",
     "delete_label": "מחיקה: רק בתוך iCloud / מכשיר Apple",
     "setup_url": "https://www.icloud.com/photos/",
     "setup_steps": [
         "פתח iCloud Photos בדפדפן והתחבר שם.",
         "להכנסת תמונות לגלריה: הורד עותק לתיקייה רגילה וסרוק אותה, "
         "או ייצא מהטלפון.",
         "אל תסרוק תיקיית iCloud מסונכרנת דרך המחשב — זה מוריד הכול."],
     "needs_secret": False, "manual": True},
    {"id": "samsung", "service": None, "icon": "📱",
     "name": "Samsung Cloud / Gallery",
     "desc": "ל-Samsung Cloud אין API פתוח לתוכניות חיצוניות. "
             "הדרך האמיתית: סנכרון Samsung Gallery ל-OneDrive "
             "(ואז חיבור OneDrive כאן), או ייצוא מהטלפון.",
     "can_read": False, "can_delete": False,
     "read_label": "קריאה: אין API חיצוני",
     "delete_label": "מחיקה: רק בטלפון / בחשבון Samsung",
     "setup_url": "https://account.samsung.com/",
     "setup_steps": [
         "בטלפון: Gallery → הגדרות → סנכרון עם OneDrive.",
         "חבר כאן את OneDrive — התמונות יגיעו דרכו.",
         "או חבר את הטלפון ב-ADB וסרוק אותו ישירות."],
     "needs_secret": False, "manual": True},
]
PROVIDER_BY_ID = {p["id"]: p for p in PROVIDERS}
OAUTH_SERVICES = ("google", "microsoft", "dropbox")


# ------------------------------------------------- regular rclone route
# downloads.rclone.org sits behind a CDN that answers the default
# python-urllib User-Agent with HTTP 403 (seen on Haim's PC in
# 2.1.1: rclone missing -> official download 403 -> no Microsoft
# window ever opened). Every rclone download therefore sends a
# normal browser User-Agent, and there are three independent
# official routes before we give up: downloads.rclone.org, the
# rclone GitHub release assets, and WinGet (Rclone.Rclone).
_RCLONE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36 PhotoGallery/2.1.2")
_RCLONE_DL_HEADERS = {"User-Agent": _RCLONE_UA,
                      "Accept": "*/*",
                      "Accept-Language": "en-US,en;q=0.9"}
_RCLONE_DEEP_CACHE = {"checked_at": 0.0, "path": ""}


def _registry_path_entries():
    """PATH entries from the Windows registry (the running gallery
    may have inherited a stale PATH from before rclone was
    installed). Empty on non-Windows / any failure."""
    entries = []
    try:
        import winreg
    except ImportError:
        return entries
    for hive, sub in ((winreg.HKEY_CURRENT_USER, r"Environment"),
                      (winreg.HKEY_LOCAL_MACHINE,
                       r"SYSTEM\CurrentControlSet\Control\Session "
                       r"Manager\Environment")):
        try:
            with winreg.OpenKey(hive, sub) as key:
                value, _ = winreg.QueryValueEx(key, "Path")
            entries += [e for e in str(value).split(";") if e.strip()]
        except OSError:
            continue
    return entries


def _rclone_candidates():
    exe = "rclone.exe" if os.name == "nt" else "rclone"
    home = Path.home()
    out = []
    override = os.environ.get("PHOTO_SORTER_RCLONE")
    if override:
        p = Path(override).expanduser()
        out.append(p / exe if p.is_dir() else p)
    out.append(RCLONE_DIR / exe)
    found = shutil.which(exe) or shutil.which("rclone")
    if found:
        out.append(Path(found))
    for entry in _registry_path_entries():
        out.append(Path(os.path.expandvars(entry.strip())) / exe)
    local = Path(os.environ.get("LOCALAPPDATA")
                 or home / "AppData" / "Local")
    program_data = Path(os.environ.get("ProgramData")
                        or "C:/ProgramData")
    out += [home / "rclone" / exe,
            home / "tools" / "rclone" / exe,
            home / "bin" / exe,
            home / "scoop" / "apps" / "rclone" / "current" / exe,
            home / "scoop" / "shims" / exe,
            local / "Microsoft" / "WinGet" / "Links" / exe,
            local / "Programs" / "rclone" / exe,
            program_data / "chocolatey" / "bin" / exe,
            program_data / "chocolatey" / "lib" / "rclone" /
            "tools" / exe,
            Path("C:/Program Files/rclone") / exe,
            Path("C:/Program Files (x86)/rclone") / exe,
            Path("C:/rclone") / exe,
            Path("/usr/local/bin/rclone"), Path("/usr/bin/rclone"),
            Path("/opt/homebrew/bin/rclone")]
    # WinGet portable packages land in a versioned folder:
    # ...\WinGet\Packages\Rclone.Rclone_...\rclone-v...\rclone.exe
    packages = local / "Microsoft" / "WinGet" / "Packages"
    try:
        out += sorted(packages.glob("Rclone.Rclone*/**/" + exe))
    except OSError:
        pass
    seen, unique = set(), []
    for path in out:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def find_rclone():
    """Existing rclone first; never downloads. Returns path or ''."""
    for path in _rclone_candidates():
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return ""


def _rclone_deep_search(deadline_sec=15):
    """Bounded last look for an existing rclone.exe in user folders
    (Downloads/Desktop/tools...). Names only, synced folders and
    dot-dirs skipped, time-boxed; negative result cached 10 min so
    connect retries do not re-walk the disk. Never downloads."""
    now = time.time()
    if _RCLONE_DEEP_CACHE["path"]:
        if Path(_RCLONE_DEEP_CACHE["path"]).is_file():
            return _RCLONE_DEEP_CACHE["path"]
        _RCLONE_DEEP_CACHE["path"] = ""
    if now - _RCLONE_DEEP_CACHE["checked_at"] < 600 and \
            _RCLONE_DEEP_CACHE["checked_at"]:
        return ""
    exe = "rclone.exe" if os.name == "nt" else "rclone"
    home = Path.home()
    roots = [home / name for name in
             ("Downloads", "Desktop", "tools", "bin", "Documents")]
    roots = [r for r in roots if r.is_dir()] or [home]
    skip = {"onedrive", "google drive", "dropbox", "icloud",
            "appdata", "node_modules", ".git", "__pycache__"}
    deadline = now + deadline_sec
    for root in roots:
        queue = [(root, 0)]
        while queue and time.time() <= deadline:
            folder, depth = queue.pop(0)
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False):
                        if entry.name.lower() == exe:
                            _RCLONE_DEEP_CACHE.update(
                                checked_at=time.time(),
                                path=entry.path)
                            return entry.path
                    elif depth < 4 and entry.is_dir(
                            follow_symlinks=False):
                        name = entry.name.lower()
                        if name not in skip and \
                                not name.startswith("."):
                            queue.append((Path(entry.path),
                                          depth + 1))
                except OSError:
                    continue
    _RCLONE_DEEP_CACHE.update(checked_at=time.time(), path="")
    return ""


def rclone_status():
    path = find_rclone()
    return {"found": bool(path), "path": path,
            "source": ("התקנת הגלריה" if path and
                       str(RCLONE_DIR).lower() in path.lower()
                       else "קיים במחשב" if path else "")}


def _verify_rclone_zip(raw, filename, sums_raw):
    """SHA256 against the official checksum list when we have it.
    A mismatch is fatal; a missing list is not (TLS + official
    host already checked by the caller)."""
    if not sums_raw:
        return
    for line in sums_raw.decode("utf-8", "ignore").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == filename:
            if hashlib.sha256(raw).hexdigest() != parts[0].lower():
                raise RuntimeError(
                    "הורדת rclone לא עברה בדיקת SHA256; "
                    "לא הותקן כלום. נסה שוב.")
            return


def _install_rclone_zip(raw, exe_name, log):
    import io
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        members = [n for n in z.namelist()
                   if Path(n).name == exe_name
                   and not n.endswith("/")]
        if not members:
            raise RuntimeError("חבילת rclone הרשמית לא הכילה את "
                               "הקובץ הצפוי; לא הותקן כלום.")
        data = z.read(members[0])
    if len(data) < 1_000_000:
        raise RuntimeError("קובץ rclone שהורד קטן מדי ולא תקין; "
                           "לא הותקן כלום.")
    RCLONE_DIR.mkdir(parents=True, exist_ok=True)
    dest = RCLONE_DIR / exe_name
    dest.write_bytes(data)
    try:
        os.chmod(dest, 0o755)
    except OSError:
        pass
    log(f"rclone הותקן מקומית: {dest}")
    return str(dest)


def _download_rclone_official(os_name, arch, exe_name, log):
    filename = f"rclone-current-{os_name}-{arch}.zip"
    url = f"https://downloads.rclone.org/{filename}"
    log("מוריד rclone רשמי מ-downloads.rclone.org...")
    _, raw = _http("GET", url, headers=_RCLONE_DL_HEADERS,
                   timeout=300)
    sums = b""
    try:
        _, sums = _http("GET", "https://downloads.rclone.org/"
                               "SHA256SUMS",
                        headers=_RCLONE_DL_HEADERS, timeout=60)
    except Exception:
        pass
    _verify_rclone_zip(raw, filename, sums)
    return _install_rclone_zip(raw, exe_name, log)


def _download_rclone_github(os_name, arch, exe_name, log):
    """Official mirror: latest rclone/rclone GitHub release."""
    log("מנסה את מראת GitHub הרשמית של rclone...")
    _, raw = _http(
        "GET",
        "https://api.github.com/repos/rclone/rclone/releases/latest",
        headers={**_RCLONE_DL_HEADERS,
                 "Accept": "application/vnd.github+json"},
        timeout=60)
    release = json.loads(raw.decode("utf-8"))
    suffix = f"-{os_name}-{arch}.zip"
    asset = sums_asset = None
    for item in release.get("assets") or []:
        name = item.get("name") or ""
        if name.startswith("rclone-v") and name.endswith(suffix):
            asset = item
        elif name == "SHA256SUMS":
            sums_asset = item
    if not asset:
        raise RuntimeError("לא נמצאה חבילת rclone מתאימה ב-GitHub.")
    _, raw = _http("GET", asset["browser_download_url"],
                   headers=_RCLONE_DL_HEADERS, timeout=300)
    sums = b""
    if sums_asset:
        try:
            _, sums = _http("GET", sums_asset["browser_download_url"],
                            headers=_RCLONE_DL_HEADERS, timeout=60)
        except Exception:
            pass
    _verify_rclone_zip(raw, asset["name"], sums)
    return _install_rclone_zip(raw, exe_name, log)


def _install_rclone_winget(log):
    """Windows fallback: WinGet's Rclone.Rclone package (the
    install route rclone.org itself documents for Windows)."""
    winget = shutil.which("winget") or shutil.which("winget.exe")
    if not winget:
        raise RuntimeError("WinGet לא נמצא במחשב.")
    log("מתקין rclone דרך WinGet (Rclone.Rclone)...")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess,
                                          "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [winget, "install", "--id", "Rclone.Rclone", "--exact",
         "--silent", "--accept-package-agreements",
         "--accept-source-agreements", "--disable-interactivity"],
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=900, **kwargs)
    _RCLONE_DEEP_CACHE.update(checked_at=0.0, path="")
    path = find_rclone() or _rclone_deep_search()
    if path:
        log(f"rclone הותקן דרך WinGet: {path}")
        return path
    tail = "\n".join((proc.stdout or proc.stderr or "")
                     .splitlines()[-5:])
    raise RuntimeError("התקנת WinGet לא הביאה rclone. " + tail)


def _download_rclone(log=print):
    """Official rclone, only called from an approved connect job.

    Three independent official routes, in order, so one CDN 403
    no longer kills the whole cloud connection."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    os_name = {"windows": "windows", "linux": "linux",
               "darwin": "osx"}.get(system)
    arch = {"amd64": "amd64", "x86_64": "amd64", "arm64": "arm64",
            "aarch64": "arm64", "x86": "386", "i386": "386",
            "i686": "386"}.get(machine)
    if not os_name or not arch:
        raise RuntimeError(
            "לא נמצא rclone במחשב, ואין הורדה רשמית מוכרת למערכת "
            f"הזו ({system}/{machine}). התקן rclone מהאתר הרשמי "
            "rclone.org/downloads ולחץ חבר שוב — לא צריך Client ID.")
    exe_name = "rclone.exe" if os_name == "windows" else "rclone"
    log("לא נמצא rclone במחשב — מתקין rclone רשמי (פעם אחת, "
        "באישורך) כדי לחבר בלי Azure/מפתחים...")
    routes = [("האתר הרשמי של rclone",
               lambda: _download_rclone_official(
                   os_name, arch, exe_name, log)),
              ("GitHub הרשמי של rclone",
               lambda: _download_rclone_github(
                   os_name, arch, exe_name, log))]
    if os_name == "windows":
        routes.append(("WinGet", lambda: _install_rclone_winget(log)))
    failures = []
    for label, route in routes:
        try:
            return route()
        except Exception as exc:  # try the next official route
            failures.append(f"{label}: {exc}")
            log(f"ההורדה מ{label} לא הצליחה ({exc}) — "
                "מנסה דרך רשמית נוספת...")
    raise RuntimeError(
        "לא הצלחתי להתקין rclone באף דרך רשמית, אז חלון האישור "
        "של Microsoft/Google/Dropbox עוד לא נפתח. ניסיתי: "
        + " | ".join(failures)
        + ". בדוק אינטרנט ולחץ חבר שוב; אם זה חוזר, התקן rclone "
          "ידנית מ-rclone.org/downloads (או winget install "
          "Rclone.Rclone) ולחץ חבר שוב — הגלריה תמצא אותו לבד, "
          "בלי Client ID ובלי Azure.")


def ensure_rclone(log=print):
    path = find_rclone()
    if path:
        return path
    path = _rclone_deep_search()
    if path:
        log(f"נמצא rclone קיים במחשב: {path} — לא מוריד כלום.")
        return path
    return _download_rclone(log=log)


def _rclone_env():
    env = dict(os.environ)
    env["RCLONE_CONFIG"] = str(RCLONE_CONFIG)
    return env


def _sanitize_rclone_line(line):
    # Config-create can echo the remote section incl. token JSON.
    if re.search(r"(access_token|refresh_token|client_secret|"
                 r"^\s*token\s*=)", line, re.I):
        return "[פרטי חיבור נשמרו מקומית]"
    return line.rstrip()


def _run_rclone(args, timeout=300, log=None, check=True):
    exe = find_rclone()
    if not exe:
        raise RuntimeError("rclone לא מותקן עדיין. לחץ חבר חשבון "
                           "בדפדפן — הגלריה תתקין אותו באישורך.")
    HOME.mkdir(parents=True, exist_ok=True)
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess,
                                          "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [exe, "--config", str(RCLONE_CONFIG), *args],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
        errors="replace", env=_rclone_env(), **kwargs)
    lines = []
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=10)
        except Exception:
            pass
        raise RuntimeError("החיבור לא הושלם בזמן. לחץ חבר שוב "
                           "ואשר בדפדפן שנפתח.")
    for line in (out or "").splitlines():
        clean = _sanitize_rclone_line(line)
        lines.append(clean)
        if log and clean.strip():
            log(clean)
    if check and proc.returncode != 0:
        tail = "\n".join(lines[-8:])
        raise RuntimeError("rclone לא הצליח להשלים את הפעולה. "
                           + (tail or f"קוד {proc.returncode}"))
    return proc.returncode, "\n".join(lines)


def rclone_remote_exists(service):
    remote = RCLONE_REMOTES.get(service, "")
    if not remote or not RCLONE_CONFIG.exists():
        return False
    try:
        text = RCLONE_CONFIG.read_text(encoding="utf-8",
                                       errors="ignore")
    except OSError:
        return False
    match = re.search(rf"(?ms)^\[{re.escape(remote)}\]\s*(.*?)(?=^\[|\Z)",
                      text)
    if not match:
        return False
    section = match.group(1)
    return bool(re.search(r"(?m)^\s*type\s*=\s*" +
                          re.escape(RCLONE_TYPES[service]) + r"\s*$",
                          section))


def _rclone_connect(service, log=print):
    """Regular browser OAuth via rclone's built-in client.

    No Azure/card/manual registration. On reconnect the previous
    isolated config is restored if authorization fails."""
    ensure_rclone(log=log)
    HOME.mkdir(parents=True, exist_ok=True)
    backup = (RCLONE_CONFIG.read_bytes()
              if RCLONE_CONFIG.exists() else None)
    remote = RCLONE_REMOTES[service]
    options = {
        "google": ["scope=drive", "config_shared_client_id=true",
                   "config_is_local=true"],
        "microsoft": ["config_is_local=true", "region=global",
                      "access_scopes=Files.ReadWrite offline_access"],
        "dropbox": ["config_is_local=true"],
    }[service]
    try:
        if rclone_remote_exists(service):
            _run_rclone(["config", "delete", remote], timeout=60)
        log("נפתח דפדפן לאישור רגיל. מסך האישור יגיד rclone — "
            "זה הלקוח המובנה שמחבר בלי Azure ובלי Client ID שלך.")
        _run_rclone(["config", "create", remote,
                     RCLONE_TYPES[service], *options],
                    timeout=600, log=log)
        if not rclone_remote_exists(service):
            raise RuntimeError("האישור בדפדפן לא יצר חיבור. "
                               "לחץ חבר שוב ואשר עד הסוף.")
        # Metadata-only proof the remote answers; downloads nothing.
        _run_rclone(["lsf", f"{remote}:", "--max-depth", "1"],
                    timeout=120)
    except Exception:
        if backup is None:
            try:
                RCLONE_CONFIG.unlink()
            except OSError:
                pass
        else:
            RCLONE_CONFIG.write_bytes(backup)
        raise
    try:
        os.chmod(RCLONE_CONFIG, 0o600)
    except OSError:
        pass
    return {"name": "חיבור רגיל דרך rclone", "email": ""}


def _rclone_list_images(service, log=print, limit=0):
    remote = RCLONE_REMOTES[service]
    _, out = _run_rclone(
        ["lsjson", "-R", "--files-only", f"{remote}:"],
        timeout=1800)
    # rclone may print notices before the JSON array.
    start = out.find("[")
    if start < 0:
        raise RuntimeError("rclone לא החזיר רשימת תמונות תקינה.")
    entries = json.loads(out[start:])
    from .core import IMAGE_EXTS
    items = []
    for entry in entries:
        name = entry.get("Name") or Path(entry.get("Path", "")).name
        mime = entry.get("MimeType") or ""
        if Path(name).suffix.lower() not in IMAGE_EXTS and \
                not mime.startswith("image/"):
            continue
        path = entry.get("Path") or name
        items.append({"name": name, "path": path,
                      "size": entry.get("Size"),
                      "modified": entry.get("ModTime", ""),
                      "id": RCLONE_ID_PREFIX + path})
        if limit and len(items) >= limit:
            break
    log(f"{remote}: {len(items)} תמונות (מטא-דאטה בלבד)")
    return items


def _rclone_download(service, cloud_id, dest: Path):
    path = cloud_id[len(RCLONE_ID_PREFIX):]
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run_rclone(["copyto", f"{RCLONE_REMOTES[service]}:{path}",
                 str(dest)], timeout=1800)
    return dest


def _rclone_delete(service, cloud_id):
    path = cloud_id[len(RCLONE_ID_PREFIX):]
    _run_rclone(["deletefile", f"{RCLONE_REMOTES[service]}:{path}"],
                timeout=300)
    label = {"google": "Google Drive", "microsoft": "OneDrive",
             "dropbox": "Dropbox"}[service]
    return f"{label} {path}: הועבר לפח/סל המחזור של השירות"



def load_config():
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _tokens():
    if TOKENS_PATH.exists():
        try:
            return json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _write_private(path, data):
    HOME.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                    encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _save_tokens(tokens):
    _write_private(TOKENS_PATH, tokens)


def save_config(service, client_id, client_secret=""):
    """Store one-time OAuth app credentials locally (cloud.json).

    Never returned to the UI and never logged. Empty secret keeps
    the previously saved secret (so re-saving an ID is safe)."""
    if service not in OAUTH_SERVICES:
        raise ValueError(f"שירות לא מוכר: {service}")
    client_id = str(client_id or "").strip()
    if not client_id:
        raise ValueError("חסר Client ID / App key")
    cfg = load_config()
    entry = dict(cfg.get(service) or {})
    entry["client_id"] = client_id
    if str(client_secret or "").strip():
        entry["client_secret"] = str(client_secret).strip()
    cfg[service] = entry
    _write_private(CONFIG_PATH, cfg)
    return {"service": service, "configured": True,
            "has_secret": bool(entry.get("client_secret"))}


def disconnect(service):
    """Forget the local token. Cloud photos are untouched."""
    if service not in OAUTH_SERVICES:
        raise ValueError(f"שירות לא מוכר: {service}")
    tokens = _tokens()
    existed = tokens.pop(service, None) is not None
    _save_tokens(tokens)
    if rclone_remote_exists(service):
        if find_rclone():
            _run_rclone(["config", "delete", RCLONE_REMOTES[service]],
                        timeout=60)
        existed = True
    return {"service": service, "disconnected": existed}


def _token_connected(token):
    if not token:
        return False
    if token.get("refresh_token"):
        return True
    expires = token.get("obtained_at", 0) + token.get("expires_in", 0)
    return bool(token.get("access_token")) and time.time() < expires - 60


def accounts_state(detected=None):
    """Accounts-screen state. Local files only: no network, and
    absolutely no cloud photo download. `detected` maps provider
    id -> evidence string (synced folder / indexed copies / plan)."""
    detected = detected or {}
    cfg, tokens = load_config(), _tokens()
    out = []
    for p in PROVIDERS:
        service = p["service"]
        token = tokens.get(service) if service else None
        legacy_connected = _token_connected(token)
        rclone_connected = bool(service and
                                rclone_remote_exists(service))
        connected = legacy_connected or rclone_connected
        advanced_configured = bool(
            service and (cfg.get(service) or {}).get("client_id"))
        # Regular route needs no user configuration at all.
        configured = bool(service) or advanced_configured
        account = (token or {}).get("account") or {}
        if rclone_connected and not account:
            account = {"name": "חיבור רגיל דרך rclone", "email": ""}
        evidence = detected.get(p["id"], "")
        out.append({
            **{k: p[k] for k in ("id", "service", "icon", "name", "desc",
                                 "can_read", "can_delete", "read_label",
                                 "delete_label", "setup_url",
                                 "setup_steps", "needs_secret")},
            "manual": bool(p.get("manual")),
            "shares_service": p.get("shares_service", ""),
            "connected": connected,
            "configured": configured,
            "advanced_configured": advanced_configured,
            "connection_method": ("rclone" if rclone_connected else
                                  "advanced" if legacy_connected else
                                  "regular" if service else "manual"),
            "regular_available": bool(service),
            "has_secret": bool(service and
                               (cfg.get(service) or {}).get("client_secret")),
            "account_name": account.get("name", ""),
            "account_email": account.get("email", ""),
            "detected": bool(evidence),
            "detected_evidence": evidence,
            # Attention = we can see this cloud exists here, but the
            # gallery has no API connection to it. Manual providers
            # still count: the user should see the honest route.
            "needs_attention": bool(evidence) and not connected,
        })
    return {"providers": out,
            "attention": [p["id"] for p in out if p["needs_attention"]],
            "rclone": rclone_status()}


def _http(method, url, token="", data=None, headers=None, timeout=120):
    req = urllib.request.Request(url, method=method)
    # Some CDNs (downloads.rclone.org) 403 the default
    # python-urllib User-Agent; always identify normally.
    if not any(k.lower() == "user-agent" for k in (headers or {})):
        req.add_header("User-Agent", _RCLONE_UA)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    body = None
    if data is not None:
        if isinstance(data, dict):
            body = urllib.parse.urlencode(data).encode()
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        else:
            body = data
    with urllib.request.urlopen(req, data=body, timeout=timeout) as r:
        raw = r.read()
        return r.status, raw


def _http_json(method, url, token="", data=None, headers=None,
               timeout=120):
    status, raw = _http(method, url, token=token, data=data,
                        headers=headers, timeout=timeout)
    return json.loads(raw.decode("utf-8")) if raw else {}


def _iso_epoch(value):
    """ISO-8601 cloud timestamp -> epoch seconds (0 if unknown)."""
    if not value:
        return 0.0
    try:
        from datetime import datetime, timezone
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _mirror_unchanged(local: Path, size, modified_epoch) -> bool:
    if not local.exists() or local.stat().st_size == 0:
        return False
    st = local.stat()
    if size is not None and str(st.st_size) != str(size):
        return False
    if modified_epoch and st.st_mtime < modified_epoch - 2:
        return False
    return True


def _oauth_loopback(auth_url_template, token_url, client_id, client_secret,
                    scope, extra=None):
    """Browser OAuth with a localhost redirect. Returns token dict."""
    code_holder = {}
    state = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if (qs.get("state") or [""])[0] == state:
                code_holder["code"] = (qs.get("code") or [""])[0]
                code_holder["error"] = (qs.get("error") or [""])[0]
            else:
                code_holder["error"] = "state_mismatch"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                "<!doctype html><html lang=he dir=rtl><meta charset=utf-8>"
                "<title>חיבור חשבון ענן</title>"
                "<body style='font-family:sans-serif;text-align:center;"
                "padding:48px'><h1>👑 החיבור התקבל</h1>"
                "<p>אפשר לסגור את החלון ולחזור לגלריית התמונות.</p>"
                "</body></html>".encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 5
    port = server.server_address[1]
    redirect = f"http://127.0.0.1:{port}/"
    params = {"client_id": client_id, "redirect_uri": redirect,
              "response_type": "code", "scope": scope, "state": state,
              "access_type": "offline", "prompt": "consent"}
    params.update(extra or {})
    url = auth_url_template + "?" + urllib.parse.urlencode(params)
    print("פותח דפדפן לאישור חיבור החשבון...")
    webbrowser.open(url)
    deadline = time.time() + 600
    try:
        while not code_holder and time.time() < deadline:
            try:
                server.handle_request()
            except (TimeoutError, OSError):
                continue
    finally:
        server.server_close()
    if code_holder.get("error"):
        raise RuntimeError("החיבור לא אושר בדפדפן "
                           f"({code_holder['error']}). נסה שוב ממסך "
                           "חיבור החשבונות.")
    code = code_holder.get("code")
    if not code:
        raise RuntimeError("לא התקבל אישור מהדפדפן תוך 10 דקות. "
                           "לחץ חבר שוב במסך חיבור החשבונות.")
    data = {"code": code, "client_id": client_id, "redirect_uri": redirect,
            "grant_type": "authorization_code", "scope": scope}
    if client_secret:
        data["client_secret"] = client_secret
    token = _http_json("POST", token_url, data=data)
    token["obtained_at"] = time.time()
    return token


def _fetch_account(service, access_token):
    """Best-effort account name/email for the accounts screen.
    Metadata only; failure never breaks a successful connection."""
    try:
        if service == "google":
            data = _http_json(
                "GET", "https://www.googleapis.com/drive/v3/about"
                       "?fields=user(displayName,emailAddress)",
                token=access_token, timeout=30)
            user = data.get("user") or {}
            return {"name": user.get("displayName", ""),
                    "email": user.get("emailAddress", "")}
        if service == "microsoft":
            data = _http_json(
                "GET", "https://graph.microsoft.com/v1.0/me"
                       "?$select=displayName,mail,userPrincipalName",
                token=access_token, timeout=30)
            return {"name": data.get("displayName", ""),
                    "email": data.get("mail") or
                             data.get("userPrincipalName", "")}
        if service == "dropbox":
            data = _http_json(
                "POST", "https://api.dropboxapi.com/2/users/"
                        "get_current_account",
                token=access_token, data=b"null",
                headers={"Content-Type": "application/json"},
                timeout=30)
            name = (data.get("name") or {}).get("display_name", "")
            return {"name": name, "email": data.get("email", "")}
    except Exception:
        pass
    return {}


def _require_config(service, label):
    cfg = load_config().get(service, {})
    if not cfg.get("client_id"):
        raise RuntimeError(
            f"עוד לא הוגדר חיבור {label}. פתח את מסך "
            "☁️ חיבור חשבונות ענן, עקוב אחרי השלבים בכרטיס "
            f"{label}, הדבק Client ID, שמור ולחץ חבר.")
    return cfg


def _finish_auth(service, token):
    token["account"] = _fetch_account(
        service, token.get("access_token", ""))
    tokens = _tokens()
    # Keep a previous refresh token if the provider omitted one.
    old = tokens.get(service) or {}
    if not token.get("refresh_token") and old.get("refresh_token"):
        token["refresh_token"] = old["refresh_token"]
    tokens[service] = token
    _save_tokens(tokens)
    return token


def google_auth():
    cfg = _require_config("google", "Google")
    token = _oauth_loopback(
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        cfg["client_id"], cfg.get("client_secret", ""), GOOGLE_SCOPES)
    return _finish_auth("google", token)


def microsoft_auth():
    cfg = _require_config("microsoft", "Microsoft / OneDrive")
    token = _oauth_loopback(
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        cfg["client_id"], cfg.get("client_secret", ""), MS_SCOPES)
    return _finish_auth("microsoft", token)


def dropbox_auth():
    cfg = _require_config("dropbox", "Dropbox")
    token = _oauth_loopback(
        "https://www.dropbox.com/oauth2/authorize",
        "https://api.dropboxapi.com/oauth2/token",
        cfg["client_id"], cfg.get("client_secret", ""), DROPBOX_SCOPES,
        extra={"token_access_type": "offline"})
    return _finish_auth("dropbox", token)


def connect(service, mode="regular", log=print):
    """Connect in the browser. Regular (default) uses rclone's
    built-in client: no Azure/card/manual registration. Advanced
    uses the user's own Client ID from cloud.json."""
    if service not in OAUTH_SERVICES:
        raise ValueError(f"לשירות {service} אין חיבור OAuth חיצוני")
    if mode != "advanced":
        return _rclone_connect(service, log=log)
    fn = {"google": google_auth, "microsoft": microsoft_auth,
          "dropbox": dropbox_auth}[service]
    token = fn()
    return token.get("account") or {}


def _access_token(service):
    tokens = _tokens()
    token = tokens.get(service)
    if not token:
        label = {"google": "Google", "microsoft": "Microsoft / OneDrive",
                 "dropbox": "Dropbox"}.get(service, service)
        raise RuntimeError(
            f"לא מחובר ל-{label}. פתח ☁️ חיבור חשבונות ענן ולחץ חבר.")
    expires = token.get("obtained_at", 0) + token.get("expires_in", 3600)
    if time.time() < expires - 120 and token.get("access_token"):
        return token["access_token"]
    if not token.get("refresh_token"):
        raise RuntimeError(
            "החיבור פג ואין טוקן רענון. חבר שוב ממסך חיבור החשבונות.")
    cfg = load_config()
    entry = cfg.get(service) or {}
    if not entry.get("client_id"):
        raise RuntimeError(
            "חסרה הגדרת החיבור. פתח ☁️ חיבור חשבונות ענן והשלם "
            "את ההגדרה בכרטיס השירות.")
    if service == "google":
        data = {"client_id": entry["client_id"],
                "client_secret": entry.get("client_secret", ""),
                "refresh_token": token["refresh_token"],
                "grant_type": "refresh_token"}
        url = "https://oauth2.googleapis.com/token"
    elif service == "dropbox":
        data = {"client_id": entry["client_id"],
                "client_secret": entry.get("client_secret", ""),
                "refresh_token": token["refresh_token"],
                "grant_type": "refresh_token"}
        url = "https://api.dropboxapi.com/oauth2/token"
    else:
        data = {"client_id": entry["client_id"],
                "refresh_token": token["refresh_token"],
                "grant_type": "refresh_token", "scope": MS_SCOPES}
        url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    fresh = _http_json("POST", url, data=data)
    fresh.setdefault("refresh_token", token.get("refresh_token"))
    fresh["obtained_at"] = time.time()
    if token.get("account"):
        fresh["account"] = token["account"]
    tokens[service] = fresh
    _save_tokens(tokens)
    return fresh["access_token"]


# ---------------------------------------------------------------- Google Drive
def drive_list_images(log=print, limit=0):
    """All image files in Google Drive (id, name, size, md5, modified)."""
    if rclone_remote_exists("google"):
        return [{"id": it["id"], "name": it["name"],
                 "size": it["size"], "modifiedTime": it["modified"]}
                for it in _rclone_list_images("google", log, limit)]
    token = _access_token("google")
    items, page = [], ""
    while True:
        q = urllib.parse.quote("mimeType contains 'image/' and trashed=false")
        url = ("https://www.googleapis.com/drive/v3/files"
               f"?q={q}&pageSize=1000&fields=nextPageToken,files(id,name,size,"
               "md5Checksum,modifiedTime,mimeType,parents)"
               + (f"&pageToken={page}" if page else ""))
        data = _http_json("GET", url, token=token)
        items.extend(data.get("files", []))
        log(f"Drive: {len(items)} תמונות עד כה")
        page = data.get("nextPageToken", "")
        if not page or (limit and len(items) >= limit):
            break
    return items[:limit] if limit else items


def drive_download(file_id, dest: Path):
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_download("google", file_id, dest)
    token = _access_token("google")
    dest.parent.mkdir(parents=True, exist_ok=True)
    status, raw = _http(
        "GET", f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media",
        token=token, timeout=1800)
    dest.write_bytes(raw)
    return dest


def drive_delete(file_id, approved=False, permanent=False):
    """Trash (default) or permanently delete a Drive file. Approval only."""
    if not approved:
        return "לא נמחק: חסר אישור"
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_delete("google", file_id)
    token = _access_token("google")
    if permanent:
        _http("DELETE", f"https://www.googleapis.com/drive/v3/files/{file_id}",
              token=token)
        return f"Drive {file_id}: נמחק לצמיתות"
    _http_json("PATCH", f"https://www.googleapis.com/drive/v3/files/{file_id}",
               token=token, data=json.dumps({"trashed": True}).encode(),
               headers={"Content-Type": "application/json"})
    return f"Drive {file_id}: הועבר לפח Drive"


def drive_mirror(log=print, limit=0, progress=None, stats_out=None):
    """Incremental Drive mirror: list metadata, download only
    new/changed (size or modifiedTime differs from local mirror).
    Returns (local_paths, id_map). stats_out: total/downloaded/
    skipped_unchanged/failed/complete (complete=False when limited,
    so the caller must not mark unlisted files missing)."""
    items = drive_list_images(log=log, limit=limit)
    base = MIRROR / "google-drive"
    paths, id_map = [], {}
    downloaded = skipped = failed = 0
    for i, item in enumerate(items, 1):
        name = item.get("name") or item["id"]
        safe = hashlib.sha256(str(item["id"]).encode()).hexdigest()[:12]
        local = base / f"{safe}_{name}"
        id_map[str(local)] = item["id"]
        paths.append(str(local))
        modified = _iso_epoch(item.get("modifiedTime"))
        if _mirror_unchanged(local, item.get("size"), modified):
            skipped += 1
        else:
            try:
                drive_download(item["id"], local)
                downloaded += 1
                if modified:
                    try:
                        os.utime(local, (modified, modified))
                    except OSError:
                        pass
            except Exception as e:
                failed += 1
                log(f"Drive הורדה נכשלה {name}: {e}")
        if progress:
            progress(i, len(items))
        if i % 100 == 0:
            log(f"Drive: {i}/{len(items)}")
    log(f"Drive: {len(paths)} תמונות ({downloaded} הורדו חדשות/שונות, "
        f"{skipped} ללא שינוי, {failed} נכשלו)")
    if stats_out is not None:
        stats_out.update({"total": len(items), "downloaded": downloaded,
                          "skipped_unchanged": skipped, "failed": failed,
                          "complete": not limit and failed == 0})
    return paths, id_map


# ---------------------------------------------------------------- Google Photos
def photos_list_app_created(log=print):
    """ONLY media this app created (API limit since Mar 2025)."""
    token = _access_token("google")
    items, page = [], ""
    while True:
        url = ("https://photoslibrary.googleapis.com/v1/mediaItems"
               "?pageSize=100" + (f"&pageToken={page}" if page else ""))
        data = _http_json("GET", url, token=token)
        items.extend(data.get("mediaItems", []))
        page = data.get("nextPageToken", "")
        if not page:
            break
    log(f"Google Photos (רק תוכן שהאפליקציה יצרה): {len(items)} פריטים. "
        "הספרייה הקיימת לא נגישה ב-API - השתמש ב-Takeout.")
    return items


def takeout_import(source: Path, log=print):
    """Import a Google Takeout export (folder or .zip) into the mirror.

    Takeout is the only full-library copy Google allows. JSON sidecars
    (description, people names, dates) are read when present.
    Returns (local_paths, sidecar_info_by_path).
    """
    import zipfile
    base = MIRROR / "google-photos-takeout"
    base.mkdir(parents=True, exist_ok=True)
    source = Path(source)
    if source.suffix.lower() == ".zip":
        log(f"מחלץ Takeout: {source}")
        with zipfile.ZipFile(source) as z:
            z.extractall(base)
        root = base
    else:
        root = source
    from .core import IMAGE_EXTS
    paths, info = [], {}
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            paths.append(str(p))
            sidecar = p.with_name(p.name + ".json")
            if not sidecar.exists():
                sidecar = p.with_suffix(".json")
            if sidecar.exists():
                try:
                    data = json.loads(sidecar.read_text(encoding="utf-8"))
                    people = [x.get("name") for x in data.get("people", [])
                              if isinstance(x, dict) and x.get("name")]
                    info[str(p)] = {
                        "description": data.get("description", ""),
                        "people": people,
                        "taken": (data.get("photoTakenTime") or {}).get("timestamp", ""),
                    }
                except Exception:
                    pass
    log(f"Takeout: {len(paths)} תמונות, {len(info)} עם מטא-דאטה")
    return paths, info


# ---------------------------------------------------------------- OneDrive
def onedrive_list_images(log=print, limit=0):
    """Recursive image list via regular rclone or Graph walk."""
    if rclone_remote_exists("microsoft"):
        return [{"id": it["id"], "name": it["name"],
                 "size": it["size"],
                 "lastModifiedDateTime": it["modified"]}
                for it in _rclone_list_images("microsoft", log, limit)]
    token = _access_token("microsoft")
    items = []
    stack = ["root"]
    while stack:
        folder = stack.pop()
        url = (f"https://graph.microsoft.com/v1.0/me/drive/items/{folder}/children"
               "?$top=200&$select=id,name,size,lastModifiedDateTime,file,folder,"
               "parentReference")
        while url:
            data = _http_json("GET", url, token=token)
            for item in data.get("value", []):
                if item.get("folder"):
                    stack.append(item["id"])
                elif (item.get("file") or {}).get("mimeType", "").startswith("image/"):
                    items.append(item)
            url = data.get("@odata.nextLink", "")
        if limit and len(items) >= limit:
            break
    log(f"OneDrive: {len(items)} תמונות")
    return items[:limit] if limit else items


def onedrive_download(item_id, dest: Path):
    if str(item_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_download("microsoft", item_id, dest)
    token = _access_token("microsoft")
    dest.parent.mkdir(parents=True, exist_ok=True)
    status, raw = _http(
        "GET", f"https://graph.microsoft.com/v1.0/me/drive/items/{item_id}/content",
        token=token, timeout=1800)
    dest.write_bytes(raw)
    return dest


def onedrive_delete(item_id, approved=False):
    """Delete = OneDrive recycle bin. Approval only."""
    if not approved:
        return "לא נמחק: חסר אישור"
    if str(item_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_delete("microsoft", item_id)
    token = _access_token("microsoft")
    _http("DELETE", f"https://graph.microsoft.com/v1.0/me/drive/items/{item_id}",
          token=token)
    return f"OneDrive {item_id}: הועבר לסל המחזור של OneDrive"


def onedrive_mirror(log=print, limit=0, progress=None, stats_out=None):
    """Incremental OneDrive mirror: metadata list, download only
    new/changed. Same stats contract as drive_mirror."""
    items = onedrive_list_images(log=log, limit=limit)
    base = MIRROR / "onedrive"
    paths, id_map = [], {}
    downloaded = skipped = failed = 0
    for i, item in enumerate(items, 1):
        safe = hashlib.sha256(str(item["id"]).encode()).hexdigest()[:16]
        local = base / f"{safe}_{item.get('name') or 'photo'}"
        id_map[str(local)] = item["id"]
        paths.append(str(local))
        modified = _iso_epoch(item.get("lastModifiedDateTime"))
        if _mirror_unchanged(local, item.get("size"), modified):
            skipped += 1
        else:
            try:
                onedrive_download(item["id"], local)
                downloaded += 1
                if modified:
                    try:
                        os.utime(local, (modified, modified))
                    except OSError:
                        pass
            except Exception as e:
                failed += 1
                log(f"OneDrive הורדה נכשלה {item.get('name')}: {e}")
        if progress:
            progress(i, len(items))
        if i % 100 == 0:
            log(f"OneDrive: {i}/{len(items)}")
    log(f"OneDrive: {len(paths)} תמונות ({downloaded} הורדו חדשות/שונות, "
        f"{skipped} ללא שינוי, {failed} נכשלו)")
    if stats_out is not None:
        stats_out.update({"total": len(items), "downloaded": downloaded,
                          "skipped_unchanged": skipped, "failed": failed,
                          "complete": not limit and failed == 0})
    return paths, id_map


# ---------------------------------------------------------------- Dropbox
def _dropbox_rpc(path, payload):
    token = _access_token("dropbox")
    return _http_json(
        "POST", f"https://api.dropboxapi.com/2/{path}", token=token,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, timeout=180)


def dropbox_list_images(log=print, limit=0):
    """Metadata-only recursive image list via rclone or Dropbox API."""
    if rclone_remote_exists("dropbox"):
        return [{"id": it["id"], "name": it["name"],
                 "path_lower": it["path"], "size": it["size"],
                 "server_modified": it["modified"]}
                for it in _rclone_list_images("dropbox", log, limit)]
    from .core import IMAGE_EXTS
    items, cursor = [], None
    while True:
        if cursor:
            data = _dropbox_rpc("files/list_folder/continue",
                                {"cursor": cursor})
        else:
            data = _dropbox_rpc("files/list_folder", {
                "path": "", "recursive": True,
                "include_deleted": False, "limit": 2000})
        for entry in data.get("entries", []):
            if entry.get(".tag") != "file":
                continue
            name = entry.get("name") or ""
            if Path(name).suffix.lower() in IMAGE_EXTS:
                items.append(entry)
        log(f"Dropbox: {len(items)} תמונות עד כה (מטא-דאטה בלבד)")
        if not data.get("has_more") or (limit and len(items) >= limit):
            break
        cursor = data.get("cursor")
        if not cursor:
            break
    return items[:limit] if limit else items


def dropbox_download(file_id, dest: Path):
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_download("dropbox", file_id, dest)
    token = _access_token("dropbox")
    dest.parent.mkdir(parents=True, exist_ok=True)
    status, raw = _http(
        "POST", "https://content.dropboxapi.com/2/files/download",
        token=token, data=b"",
        headers={"Dropbox-API-Arg": json.dumps({"path": file_id})},
        timeout=1800)
    dest.write_bytes(raw)
    return dest


def dropbox_delete(file_id, approved=False):
    """Delete = Dropbox trash (recoverable). Approval only."""
    if not approved:
        return "לא נמחק: חסר אישור"
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_delete("dropbox", file_id)
    _dropbox_rpc("files/delete_v2", {"path": file_id})
    return f"Dropbox {file_id}: הועבר לפח Dropbox"


def dropbox_mirror(log=print, limit=0, progress=None, stats_out=None):
    """Incremental Dropbox mirror; same stats contract as Drive.
    Called only from an approved deep scan: downloads new/changed
    copies to the local mirror for tagging. Discovery never calls
    this (metadata only, nothing downloaded)."""
    items = dropbox_list_images(log=log, limit=limit)
    base = MIRROR / "dropbox"
    paths, id_map = [], {}
    downloaded = skipped = failed = 0
    for i, item in enumerate(items, 1):
        file_id = item.get("id") or item.get("path_lower", "")
        safe = "".join(c for c in file_id if c.isalnum())[:16]
        local = base / f"{safe}_{item.get('name') or 'photo'}"
        id_map[str(local)] = file_id
        paths.append(str(local))
        modified = _iso_epoch(item.get("server_modified") or
                              item.get("client_modified"))
        if _mirror_unchanged(local, item.get("size"), modified):
            skipped += 1
        else:
            try:
                dropbox_download(file_id, local)
                downloaded += 1
                if modified:
                    try:
                        os.utime(local, (modified, modified))
                    except OSError:
                        pass
            except Exception as e:
                failed += 1
                log(f"Dropbox הורדה נכשלה {item.get('name')}: {e}")
        if progress:
            progress(i, len(items))
        if i % 100 == 0:
            log(f"Dropbox: {i}/{len(items)}")
    log(f"Dropbox: {len(paths)} תמונות ({downloaded} הורדו "
        f"חדשות/שונות, {skipped} ללא שינוי, {failed} נכשלו)")
    if stats_out is not None:
        stats_out.update({"total": len(items), "downloaded": downloaded,
                          "skipped_unchanged": skipped, "failed": failed,
                          "complete": not limit and failed == 0})
    return paths, id_map
