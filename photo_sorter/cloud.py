"""Cloud accounts + sources: Google, Microsoft, Dropbox, manual.

2.2.0 multiple accounts per service: several Microsoft/OneDrive,
Google Drive and Dropbox accounts can be connected at once. Each
account is its own rclone remote (or its own advanced OAuth token),
its own index source and its own mirror folder; the first account
keeps the legacy remote/source/mirror names, so a connection made
in 2.1.x migrates automatically as the first account and is never
disconnected or renamed by the update.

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
from .procutil import popen_hidden, run_hidden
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
             "חיבור מתקדם. האיתור לא מוריד תמונות למחשב. "
             "אפשר לחבר כמה חשבונות Google במקביל, כל אחד בנפרד.",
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
             "האיתור לא מוריד תמונות למחשב. אפשר לחבר כמה "
             "חשבונות Microsoft/OneDrive במקביל, כל אחד בנפרד.",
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
             "rclone. האיתור לא מוריד תמונות למחשב. אפשר לחבר "
             "כמה חשבונות Dropbox במקביל, כל אחד בנפרד.",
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

# ------------------------------------------------- multiple accounts 2.2.0
# One registry (cloud_accounts.json, local only) + discovery from
# the isolated rclone.conf and tokens.json. A 2.1.x connection
# (legacy remote photo_gallery_* / flat token) is discovered and
# registered automatically as the FIRST account ("main") with its
# legacy source/mirror names -- the update never disconnects,
# renames or re-downloads it. Additional accounts get a fresh
# acct-xxxxxx id (never reused), their own remote, source
# ("onedrive:acct-xxxxxx"), mirror folder and cloud_id prefix.
MAIN_ACCOUNT = "main"
SERVICE_LABELS = {"google": "Google Drive",
                  "microsoft": "OneDrive / Microsoft",
                  "dropbox": "Dropbox"}
SERVICE_SOURCE_BASES = {"google": "google-drive",
                        "microsoft": "onedrive",
                        "dropbox": "dropbox"}
_MIRROR_BASES = {"google": "google-drive", "microsoft": "onedrive",
                 "dropbox": "dropbox"}
_ACCOUNT_ID_RE = re.compile(r"^acct-[0-9a-z]+$")
_label_cache = {"key": None, "labels": {}}


def _accounts_path():
    return HOME / "cloud_accounts.json"


def valid_account_id(account_id):
    return account_id == MAIN_ACCOUNT or \
        bool(_ACCOUNT_ID_RE.match(str(account_id or "")))


def source_id_for(service, account_id=MAIN_ACCOUNT):
    base = SERVICE_SOURCE_BASES[service]
    if not account_id or account_id == MAIN_ACCOUNT:
        return base
    return f"{base}:{account_id}"


def parse_source_id(source):
    """(service, account_id) or (None, '') -- see core.parse_cloud_source."""
    from .core import parse_cloud_source
    return parse_cloud_source(source)


def remote_name(service, account_id=MAIN_ACCOUNT):
    base = RCLONE_REMOTES[service]
    if not account_id or account_id == MAIN_ACCOUNT:
        return base
    return f"{base}_{account_id.replace('-', '_')}"


def mirror_base(service, account_id=MAIN_ACCOUNT):
    base = _MIRROR_BASES[service]
    if not account_id or account_id == MAIN_ACCOUNT:
        return MIRROR / base
    return MIRROR / f"{base}-{account_id}"


def _rclone_sections():
    """{remote_name: {key: value}} from our isolated rclone.conf."""
    sections, current = {}, None
    try:
        text = RCLONE_CONFIG.read_text(encoding="utf-8",
                                       errors="ignore")
    except OSError:
        return sections
    for line in text.splitlines():
        line = line.strip()
        match = re.match(r"^\[(.+)\]$", line)
        if match:
            current = match.group(1).strip()
            sections[current] = {}
        elif current and "=" in line:
            key, _, value = line.partition("=")
            sections[current][key.strip()] = value.strip()
    return sections


def _discovered_rclone_accounts():
    """{(service, account_id): remote} present in rclone.conf."""
    found = {}
    sections = _rclone_sections()
    for service, base in RCLONE_REMOTES.items():
        for name, values in sections.items():
            if values.get("type") != RCLONE_TYPES[service]:
                continue
            if name == base:
                found[(service, MAIN_ACCOUNT)] = name
            elif name.startswith(base + "_acct_"):
                account_id = "acct-" + name[len(base) + 6:]
                if valid_account_id(account_id):
                    found[(service, account_id)] = name
    return found


def _token_map():
    """{service: {account_id: token}}; migrates the 2.1.x flat
    {service: token} shape in memory as the first account."""
    raw = _tokens()
    out = {}
    for service in OAUTH_SERVICES:
        entry = raw.get(service)
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("accounts"), dict):
            out[service] = {aid: tok for aid, tok
                            in entry["accounts"].items()
                            if isinstance(tok, dict)
                            and valid_account_id(aid)}
        elif entry.get("access_token") or entry.get("refresh_token"):
            out[service] = {MAIN_ACCOUNT: entry}
    return out


def _save_token_map(token_map):
    data = {}
    for service, accounts in token_map.items():
        accounts = {aid: tok for aid, tok in accounts.items() if tok}
        if accounts:
            data[service] = {"accounts": accounts}
    _save_tokens(data)


def _load_registry():
    try:
        data = json.loads(_accounts_path().read_text(
            encoding="utf-8"))
        if isinstance(data, dict) and \
                isinstance(data.get("accounts"), list):
            return data
    except Exception:
        pass
    return {"version": 1, "accounts": []}


def _save_registry(registry):
    _write_private(_accounts_path(), registry)
    _label_cache["key"] = None


def _jwt_account_info(token_json):
    """Name/email from a Microsoft JWT access token, best effort.

    Local only: the token already lives in our rclone.conf; only
    the display name/email claims are read, never logged/sent."""
    try:
        token = json.loads(token_json or "{}")
        access = token.get("access_token") or ""
        payload = access.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        import base64
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return {"name": claims.get("name", ""),
                "email": claims.get("preferred_username")
                or claims.get("upn") or claims.get("email", "")}
    except Exception:
        return {}


def _rclone_account_info(service, account_id):
    section = _rclone_sections().get(
        remote_name(service, account_id)) or {}
    return _jwt_account_info(section.get("token", ""))


def _ensure_registry():
    """Merge registry + rclone remotes + tokens; persist migration.

    This is what turns a 2.1.x OneDrive connection into the first
    account automatically, without touching the remote itself."""
    registry = _load_registry()
    entries = {}
    for entry in registry.get("accounts", []):
        service, account_id = entry.get("service"), entry.get("id")
        if service in OAUTH_SERVICES and valid_account_id(account_id):
            entries[(service, account_id)] = dict(entry)
    remotes = _discovered_rclone_accounts()
    token_map = _token_map()
    keys = set(remotes) | {(s, aid) for s, accs in token_map.items()
                           for aid in accs}
    changed = False
    for service, account_id in sorted(keys):
        entry = entries.get((service, account_id))
        if entry is None:
            entry = {"id": account_id, "service": service,
                     "label": "", "name": "", "email": "",
                     "created_at": time.time()}
            entries[(service, account_id)] = entry
            changed = True
        info = {}
        token = (token_map.get(service) or {}).get(account_id) or {}
        if token.get("account"):
            info = token["account"]
        if (service, account_id) in remotes and not info.get("email"):
            info = {**_rclone_account_info(service, account_id),
                    **{k: v for k, v in info.items() if v}}
        for field in ("name", "email"):
            if info.get(field) and entry.get(field) != info[field]:
                entry[field] = info[field]
                changed = True
    # Drop stale entries with neither remote nor token (manual
    # cleanup); a disconnected account is removed by disconnect().
    for key in list(entries):
        if key not in keys:
            del entries[key]
            changed = True
    ordered = sorted(entries.values(),
                     key=lambda e: (e["service"],
                                    e["id"] != MAIN_ACCOUNT,
                                    e.get("created_at") or 0,
                                    e["id"]))
    if changed or registry.get("accounts") != ordered:
        registry = {"version": 1, "accounts": ordered}
        try:
            _save_registry(registry)
        except OSError:
            pass
    return registry


def list_accounts(service=None):
    """All connected accounts (optionally one service), enriched.

    Local files only. Each account: id, service, source_id,
    remote, label/name/email/display_name, method, connected."""
    registry = _ensure_registry()
    remotes = _discovered_rclone_accounts()
    token_map = _token_map()
    out, counters = [], {}
    for entry in registry["accounts"]:
        svc, account_id = entry["service"], entry["id"]
        if service and svc != service:
            continue
        counters[svc] = counters.get(svc, 0) + 1
        token = (token_map.get(svc) or {}).get(account_id)
        rclone_connected = (svc, account_id) in remotes
        advanced_connected = _token_connected(token)
        display = entry.get("label") or entry.get("name") or \
            entry.get("email") or f"חשבון {counters[svc]}"
        out.append({
            "id": account_id, "service": svc,
            "source_id": source_id_for(svc, account_id),
            "remote": remote_name(svc, account_id),
            "label": entry.get("label", ""),
            "name": entry.get("name", ""),
            "email": entry.get("email", ""),
            "display_name": display,
            "method": ("both" if rclone_connected
                       and advanced_connected else
                       "rclone" if rclone_connected else
                       "advanced" if advanced_connected else ""),
            "connected": bool(rclone_connected
                              or advanced_connected),
            "rclone_connected": rclone_connected,
            "advanced_connected": bool(advanced_connected),
            "is_first": account_id == MAIN_ACCOUNT,
        })
    return out


def connected_accounts(service):
    return [a for a in list_accounts(service) if a["connected"]]


def get_account(service, account_id):
    for account in list_accounts(service):
        if account["id"] == account_id:
            return account
    return None


def _new_account_id(service):
    existing = {a["id"] for a in list_accounts(service)}
    existing |= {aid for (svc, aid)
                 in _discovered_rclone_accounts() if svc == service}
    while True:
        account_id = "acct-" + secrets.token_hex(3)
        if account_id not in existing:
            return account_id


def _register_account(service, account_id, name="", email=""):
    registry = _ensure_registry()
    for entry in registry["accounts"]:
        if entry["service"] == service and entry["id"] == account_id:
            if name:
                entry["name"] = name
            if email:
                entry["email"] = email
            break
    else:
        registry["accounts"].append({
            "id": account_id, "service": service, "label": "",
            "name": name or "", "email": email or "",
            "created_at": time.time()})
    _save_registry(registry)
    return get_account(service, account_id)


def rename_account(service, account_id, label):
    """User display label, to tell two accounts apart when the
    service does not expose name/email to rclone."""
    if service not in OAUTH_SERVICES or \
            not valid_account_id(account_id):
        raise ValueError("חשבון לא מוכר")
    registry = _ensure_registry()
    for entry in registry["accounts"]:
        if entry["service"] == service and entry["id"] == account_id:
            entry["label"] = str(label or "").strip()[:80]
            _save_registry(registry)
            return get_account(service, account_id)
    raise ValueError("החשבון לא מחובר")


def account_display(service, account_id):
    account = get_account(service, account_id)
    return account["display_name"] if account else account_id


def source_label(source):
    """Hebrew label for a cloud source id, with the account name."""
    service, account_id = parse_source_id(source)
    if not service:
        return str(source or "")
    base = {"google": "☁️ Google Drive", "microsoft": "☁️ OneDrive",
            "dropbox": "📦 Dropbox"}[service]
    try:
        stamp = tuple(
            (str(path), path.stat().st_mtime if path.exists() else 0)
            for path in (_accounts_path(), RCLONE_CONFIG, TOKENS_PATH))
    except OSError:
        stamp = None
    if _label_cache["key"] != stamp:
        labels = {}
        try:
            for account in list_accounts():
                svc_base = {"google": "☁️ Google Drive",
                            "microsoft": "☁️ OneDrive",
                            "dropbox": "📦 Dropbox"}[account["service"]]
                labels[account["source_id"]] = \
                    f"{svc_base} · {account['display_name']}"
        except Exception:
            labels = {}
        _label_cache.update(key=stamp, labels=labels)
    if source in _label_cache["labels"]:
        return _label_cache["labels"][source]
    if account_id == MAIN_ACCOUNT:
        return base
    return f"{base} · חשבון {account_id}"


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
              "Chrome/131.0.0.0 Safari/537.36 PhotoGallery/2.2.0")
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
    proc = run_hidden(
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
    proc = popen_hidden(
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


def rclone_remote_exists(service, account_id=MAIN_ACCOUNT):
    if service not in RCLONE_REMOTES or \
            not valid_account_id(account_id):
        return False
    return (service, account_id) in _discovered_rclone_accounts()


def _rclone_connect(service, account_id=MAIN_ACCOUNT, log=print):
    """Regular browser OAuth via rclone's built-in client, for ONE
    account (its own remote). No Azure/card/manual registration.
    On failure the previous isolated config is restored, so other
    accounts -- and a reconnected account's old connection -- are
    untouched."""
    ensure_rclone(log=log)
    HOME.mkdir(parents=True, exist_ok=True)
    backup = (RCLONE_CONFIG.read_bytes()
              if RCLONE_CONFIG.exists() else None)
    remote = remote_name(service, account_id)
    options = {
        "google": ["scope=drive", "config_shared_client_id=true",
                   "config_is_local=true"],
        "microsoft": ["config_is_local=true", "region=global",
                      "access_scopes=Files.ReadWrite offline_access"],
        "dropbox": ["config_is_local=true"],
    }[service]
    try:
        if rclone_remote_exists(service, account_id):
            _run_rclone(["config", "delete", remote], timeout=60)
        log("נפתח דפדפן לאישור רגיל. מסך האישור יגיד rclone — "
            "זה הלקוח המובנה שמחבר בלי Azure ובלי Client ID שלך. "
            "אם הדפדפן מחובר לחשבון אחר, החלף חשבון במסך האישור "
            "כדי לחבר את החשבון הנוסף.")
        _run_rclone(["config", "create", remote,
                     RCLONE_TYPES[service], *options],
                    timeout=600, log=log)
        if not rclone_remote_exists(service, account_id):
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
    info = _rclone_account_info(service, account_id)
    return {"name": info.get("name") or "חיבור רגיל דרך rclone",
            "email": info.get("email", "")}


def _rclone_id(account_id, path):
    """cloud_id for a rclone copy. First account keeps the legacy
    "rclone:<path>"; additional accounts embed their id so a copy
    can never be deleted/downloaded through the wrong account."""
    if not account_id or account_id == MAIN_ACCOUNT:
        return RCLONE_ID_PREFIX + path
    return f"{RCLONE_ID_PREFIX}{account_id}:{path}"


def _parse_rclone_id(cloud_id):
    """(account_id, path) from a rclone cloud_id."""
    rest = str(cloud_id)[len(RCLONE_ID_PREFIX):]
    head, sep, tail = rest.partition(":")
    if sep and _ACCOUNT_ID_RE.match(head):
        return head, tail
    return MAIN_ACCOUNT, rest


def _rclone_list_images(service, account_id=MAIN_ACCOUNT,
                        log=print, limit=0):
    remote = remote_name(service, account_id)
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
                      "id": _rclone_id(account_id, path)})
        if limit and len(items) >= limit:
            break
    log(f"{remote}: {len(items)} תמונות (מטא-דאטה בלבד)")
    return items


def _rclone_download(service, cloud_id, dest: Path,
                     account_id=None):
    owner, path = _parse_rclone_id(cloud_id)
    if account_id and account_id != owner:
        raise RuntimeError("העותק שייך לחשבון אחר — לא מוריד "
                           "דרך החשבון הלא נכון.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run_rclone(["copyto",
                 f"{remote_name(service, owner)}:{path}",
                 str(dest)], timeout=1800)
    return dest


def _rclone_delete(service, cloud_id, account_id=None):
    owner, path = _parse_rclone_id(cloud_id)
    if account_id and account_id != owner:
        raise RuntimeError("העותק שייך לחשבון אחר — לא מוחק "
                           "דרך החשבון הלא נכון.")
    _run_rclone(["deletefile",
                 f"{remote_name(service, owner)}:{path}"],
                timeout=300)
    label = SERVICE_LABELS[service]
    who = account_display(service, owner)
    return (f"{label} ({who}) {path}: הועבר לפח/סל המחזור "
            "של השירות")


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


def disconnect(service, account_id=None):
    """Forget ONE account's local connection (remote + token +
    registry entry). Other accounts of the same service and all
    cloud photos are untouched. Default: the first account
    (legacy behaviour)."""
    if service not in OAUTH_SERVICES:
        raise ValueError(f"שירות לא מוכר: {service}")
    account_id = account_id or MAIN_ACCOUNT
    if not valid_account_id(account_id):
        raise ValueError(f"חשבון לא מוכר: {account_id}")
    existed = False
    token_map = _token_map()
    if (token_map.get(service) or {}).pop(account_id, None) \
            is not None:
        existed = True
        _save_token_map(token_map)
    if rclone_remote_exists(service, account_id):
        if find_rclone():
            _run_rclone(["config", "delete",
                         remote_name(service, account_id)],
                        timeout=60)
        else:
            # No rclone binary to delete with: remove just this
            # remote's section from our isolated config.
            sections = _rclone_sections()
            sections.pop(remote_name(service, account_id), None)
            lines = []
            for name, values in sections.items():
                lines.append(f"[{name}]")
                lines += [f"{k} = {v}" for k, v in values.items()]
                lines.append("")
            if lines:
                RCLONE_CONFIG.write_text("\n".join(lines),
                                         encoding="utf-8")
            else:
                try:
                    RCLONE_CONFIG.unlink()
                except OSError:
                    pass
        existed = True
    registry = _load_registry()
    before = len(registry.get("accounts", []))
    registry["accounts"] = [
        e for e in registry.get("accounts", [])
        if not (e.get("service") == service
                and e.get("id") == account_id)]
    if len(registry["accounts"]) != before:
        existed = True
        _save_registry(registry)
    _label_cache["key"] = None
    return {"service": service, "account_id": account_id,
            "disconnected": existed}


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
    id -> evidence string (synced folder / indexed copies / plan).
    Each provider carries its full accounts list (2.2.0)."""
    detected = detected or {}
    cfg = load_config()
    all_accounts = list_accounts()
    out = []
    for p in PROVIDERS:
        service = p["service"]
        accounts = [a for a in all_accounts
                    if a["service"] == service] if service else []
        connected_accounts_list = [a for a in accounts
                                   if a["connected"]]
        connected = bool(connected_accounts_list)
        advanced_configured = bool(
            service and (cfg.get(service) or {}).get("client_id"))
        configured = bool(service) or advanced_configured
        first = connected_accounts_list[0] if connected else None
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
            "connection_method": (first["method"] if first else
                                  "regular" if service else "manual"),
            "regular_available": bool(service),
            "has_secret": bool(service and
                               (cfg.get(service) or {}).get("client_secret")),
            "account_name": first["name"] if first else "",
            "account_email": first["email"] if first else "",
            "accounts": accounts,
            "accounts_count": len(connected_accounts_list),
            "can_add_account": bool(service)
            and not p.get("shares_service"),
            "detected": bool(evidence),
            "detected_evidence": evidence,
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


def _finish_auth(service, token, account_id=MAIN_ACCOUNT):
    token["account"] = _fetch_account(
        service, token.get("access_token", ""))
    token_map = _token_map()
    accounts = token_map.setdefault(service, {})
    # Keep a previous refresh token if the provider omitted one.
    old = accounts.get(account_id) or {}
    if not token.get("refresh_token") and old.get("refresh_token"):
        token["refresh_token"] = old["refresh_token"]
    accounts[account_id] = token
    _save_token_map(token_map)
    return token


def google_auth(account_id=MAIN_ACCOUNT):
    cfg = _require_config("google", "Google")
    token = _oauth_loopback(
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        cfg["client_id"], cfg.get("client_secret", ""), GOOGLE_SCOPES,
        extra={"prompt": "select_account consent"})
    return _finish_auth("google", token, account_id)


def microsoft_auth(account_id=MAIN_ACCOUNT):
    cfg = _require_config("microsoft", "Microsoft / OneDrive")
    token = _oauth_loopback(
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        cfg["client_id"], cfg.get("client_secret", ""), MS_SCOPES,
        extra={"prompt": "select_account"})
    return _finish_auth("microsoft", token, account_id)


def dropbox_auth(account_id=MAIN_ACCOUNT):
    cfg = _require_config("dropbox", "Dropbox")
    token = _oauth_loopback(
        "https://www.dropbox.com/oauth2/authorize",
        "https://api.dropboxapi.com/oauth2/token",
        cfg["client_id"], cfg.get("client_secret", ""), DROPBOX_SCOPES,
        extra={"token_access_type": "offline",
               "force_reapprove": "true"})
    return _finish_auth("dropbox", token, account_id)


def connect(service, mode="regular", account_id=None, add=False,
            log=print):
    """Connect in the browser, one account at a time.

    Regular (default) uses rclone's built-in client: no Azure/
    card/manual registration, each account its own remote.
    Advanced uses the user's own Client ID, each account its own
    token. account_id reconnects that account; add=True creates a
    NEW additional account; neither reconnects/creates the first
    account (legacy behaviour, existing connection preserved)."""
    if service not in OAUTH_SERVICES:
        raise ValueError(f"לשירות {service} אין חיבור OAuth חיצוני")
    if add:
        account_id = _new_account_id(service)
    account_id = account_id or MAIN_ACCOUNT
    if not valid_account_id(account_id):
        raise ValueError(f"חשבון לא מוכר: {account_id}")
    if mode != "advanced":
        info = _rclone_connect(service, account_id, log=log)
    else:
        fn = {"google": google_auth, "microsoft": microsoft_auth,
              "dropbox": dropbox_auth}[service]
        token = fn(account_id)
        info = token.get("account") or {}
    account = _register_account(
        service, account_id,
        name="" if info.get("name") == "חיבור רגיל דרך rclone"
        else info.get("name", ""),
        email=info.get("email", ""))
    return {**(info or {}), "account_id": account_id,
            "source_id": source_id_for(service, account_id),
            "display_name": (account or {}).get("display_name", "")}


def _access_token(service, account_id=MAIN_ACCOUNT):
    token_map = _token_map()
    token = (token_map.get(service) or {}).get(account_id)
    if not token:
        label = SERVICE_LABELS.get(service, service)
        raise RuntimeError(
            f"החשבון הזה לא מחובר ל-{label}. פתח ☁️ חיבור "
            "חשבונות ענן ולחץ חבר ליד החשבון.")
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
    token_map.setdefault(service, {})[account_id] = fresh
    _save_token_map(token_map)
    return fresh["access_token"]


def _require_account_connection(service, account_id):
    """Raise unless THIS account is connected (never fall back to
    another account of the same service)."""
    if rclone_remote_exists(service, account_id):
        return "rclone"
    token = (_token_map().get(service) or {}).get(account_id)
    if _token_connected(token):
        return "advanced"
    raise RuntimeError(
        f"החשבון הזה ({account_display(service, account_id)}) "
        f"לא מחובר ל-{SERVICE_LABELS[service]}. פתח ☁️ חיבור "
        "חשבונות ענן וחבר אותו שם — חשבון אחר של אותו שירות "
        "לא נסרק במקומו.")


def mirror_filename(service, item_id, name, discover=False,
                    account_id=MAIN_ACCOUNT):
    """Local mirror filename. First account keeps the exact 2.1.x
    names (discover and mirror historically differ for Drive/
    OneDrive); additional accounts hash the full account-scoped
    cloud_id, so identical paths in two accounts never collide."""
    item_id = str(item_id)
    if service == "google":
        safe = item_id[:12] if discover and \
            account_id == MAIN_ACCOUNT else \
            hashlib.sha256(item_id.encode()).hexdigest()[:12]
    elif service == "microsoft":
        safe = item_id[:16] if discover and \
            account_id == MAIN_ACCOUNT else \
            hashlib.sha256(item_id.encode()).hexdigest()[:16]
    else:  # dropbox
        safe = "".join(c for c in item_id if c.isalnum())[:16] \
            or hashlib.sha256(item_id.encode()).hexdigest()[:16]
        if account_id != MAIN_ACCOUNT:
            safe = hashlib.sha256(item_id.encode()).hexdigest()[:16]
    return f"{safe}_{name or 'photo'}"


def discover_local_path(service, account_id, item_id, name):
    return mirror_base(service, account_id) / mirror_filename(
        service, item_id, name, discover=True, account_id=account_id)


# ---------------------------------------------------------------- Google Drive
def drive_list_images(log=print, limit=0, account_id=MAIN_ACCOUNT):
    """All image files in ONE Google account (metadata only)."""
    _require_account_connection("google", account_id)
    if rclone_remote_exists("google", account_id):
        return [{"id": it["id"], "name": it["name"],
                 "size": it["size"], "modifiedTime": it["modified"]}
                for it in _rclone_list_images("google", account_id,
                                              log, limit)]
    token = _access_token("google", account_id)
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


def drive_download(file_id, dest: Path, account_id=None):
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_download("google", file_id, dest,
                                account_id=account_id)
    token = _access_token("google", account_id or MAIN_ACCOUNT)
    dest.parent.mkdir(parents=True, exist_ok=True)
    status, raw = _http(
        "GET", f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media",
        token=token, timeout=1800)
    dest.write_bytes(raw)
    return dest


def drive_delete(file_id, approved=False, permanent=False,
                 account_id=None):
    """Trash (default) or permanently delete a Drive file. Approval only."""
    if not approved:
        return "לא נמחק: חסר אישור"
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_delete("google", file_id,
                              account_id=account_id)
    token = _access_token("google", account_id or MAIN_ACCOUNT)
    if permanent:
        _http("DELETE", f"https://www.googleapis.com/drive/v3/files/{file_id}",
              token=token)
        return f"Drive {file_id}: נמחק לצמיתות"
    _http_json("PATCH", f"https://www.googleapis.com/drive/v3/files/{file_id}",
               token=token, data=json.dumps({"trashed": True}).encode(),
               headers={"Content-Type": "application/json"})
    return f"Drive {file_id}: הועבר לפח Drive"


def drive_mirror(log=print, limit=0, progress=None, stats_out=None,
                 account_id=MAIN_ACCOUNT):
    """Incremental Drive mirror: list metadata, download only
    new/changed (size or modifiedTime differs from local mirror).
    Returns (local_paths, id_map). stats_out: total/downloaded/
    skipped_unchanged/failed/complete (complete=False when limited,
    so the caller must not mark unlisted files missing)."""
    items = drive_list_images(log=log, limit=limit,
                              account_id=account_id)
    base = mirror_base("google", account_id)
    paths, id_map = [], {}
    downloaded = skipped = failed = 0
    for i, item in enumerate(items, 1):
        name = item.get("name") or item["id"]
        local = base / mirror_filename("google", item["id"], name,
                                       account_id=account_id)
        id_map[str(local)] = item["id"]
        paths.append(str(local))
        modified = _iso_epoch(item.get("modifiedTime"))
        if _mirror_unchanged(local, item.get("size"), modified):
            skipped += 1
        else:
            try:
                drive_download(item["id"], local,
                               account_id=account_id)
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
def photos_list_app_created(log=print, account_id=MAIN_ACCOUNT):
    """ONLY media this app created (API limit since Mar 2025)."""
    token = _access_token("google", account_id)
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
def onedrive_list_images(log=print, limit=0,
                         account_id=MAIN_ACCOUNT):
    """Recursive image list of ONE Microsoft account, metadata."""
    _require_account_connection("microsoft", account_id)
    if rclone_remote_exists("microsoft", account_id):
        return [{"id": it["id"], "name": it["name"],
                 "size": it["size"],
                 "lastModifiedDateTime": it["modified"]}
                for it in _rclone_list_images("microsoft",
                                              account_id, log,
                                              limit)]
    token = _access_token("microsoft", account_id)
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


def onedrive_download(item_id, dest: Path, account_id=None):
    if str(item_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_download("microsoft", item_id, dest,
                                account_id=account_id)
    token = _access_token("microsoft", account_id or MAIN_ACCOUNT)
    dest.parent.mkdir(parents=True, exist_ok=True)
    status, raw = _http(
        "GET", f"https://graph.microsoft.com/v1.0/me/drive/items/{item_id}/content",
        token=token, timeout=1800)
    dest.write_bytes(raw)
    return dest


def onedrive_delete(item_id, approved=False, account_id=None):
    """Delete = OneDrive recycle bin. Approval only."""
    if not approved:
        return "לא נמחק: חסר אישור"
    if str(item_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_delete("microsoft", item_id,
                              account_id=account_id)
    token = _access_token("microsoft", account_id or MAIN_ACCOUNT)
    _http("DELETE", f"https://graph.microsoft.com/v1.0/me/drive/items/{item_id}",
          token=token)
    return f"OneDrive {item_id}: הועבר לסל המחזור של OneDrive"


def onedrive_mirror(log=print, limit=0, progress=None,
                    stats_out=None, account_id=MAIN_ACCOUNT):
    """Incremental OneDrive mirror: metadata list, download only
    new/changed. Same stats contract as drive_mirror."""
    items = onedrive_list_images(log=log, limit=limit,
                                 account_id=account_id)
    base = mirror_base("microsoft", account_id)
    paths, id_map = [], {}
    downloaded = skipped = failed = 0
    for i, item in enumerate(items, 1):
        local = base / mirror_filename(
            "microsoft", item["id"], item.get("name") or "photo",
            account_id=account_id)
        id_map[str(local)] = item["id"]
        paths.append(str(local))
        modified = _iso_epoch(item.get("lastModifiedDateTime"))
        if _mirror_unchanged(local, item.get("size"), modified):
            skipped += 1
        else:
            try:
                onedrive_download(item["id"], local,
                                  account_id=account_id)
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
def _dropbox_rpc(path, payload, account_id=MAIN_ACCOUNT):
    token = _access_token("dropbox", account_id)
    return _http_json(
        "POST", f"https://api.dropboxapi.com/2/{path}", token=token,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, timeout=180)


def dropbox_list_images(log=print, limit=0,
                        account_id=MAIN_ACCOUNT):
    """Metadata-only image list of ONE Dropbox account."""
    _require_account_connection("dropbox", account_id)
    if rclone_remote_exists("dropbox", account_id):
        return [{"id": it["id"], "name": it["name"],
                 "path_lower": it["path"], "size": it["size"],
                 "server_modified": it["modified"]}
                for it in _rclone_list_images("dropbox", account_id,
                                              log, limit)]
    from .core import IMAGE_EXTS
    items, cursor = [], None
    while True:
        if cursor:
            data = _dropbox_rpc("files/list_folder/continue",
                                {"cursor": cursor},
                                account_id=account_id)
        else:
            data = _dropbox_rpc("files/list_folder", {
                "path": "", "recursive": True,
                "include_deleted": False, "limit": 2000},
                account_id=account_id)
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


def dropbox_download(file_id, dest: Path, account_id=None):
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_download("dropbox", file_id, dest,
                                account_id=account_id)
    token = _access_token("dropbox", account_id or MAIN_ACCOUNT)
    dest.parent.mkdir(parents=True, exist_ok=True)
    status, raw = _http(
        "POST", "https://content.dropboxapi.com/2/files/download",
        token=token, data=b"",
        headers={"Dropbox-API-Arg": json.dumps({"path": file_id})},
        timeout=1800)
    dest.write_bytes(raw)
    return dest


def dropbox_delete(file_id, approved=False, account_id=None):
    """Delete = Dropbox trash (recoverable). Approval only."""
    if not approved:
        return "לא נמחק: חסר אישור"
    if str(file_id).startswith(RCLONE_ID_PREFIX):
        return _rclone_delete("dropbox", file_id,
                              account_id=account_id)
    _dropbox_rpc("files/delete_v2", {"path": file_id},
                 account_id=account_id or MAIN_ACCOUNT)
    return f"Dropbox {file_id}: הועבר לפח Dropbox"


def dropbox_mirror(log=print, limit=0, progress=None,
                   stats_out=None, account_id=MAIN_ACCOUNT):
    """Incremental Dropbox mirror; same stats contract as Drive.
    Called only from an approved deep scan: downloads new/changed
    copies to the local mirror for tagging. Discovery never calls
    this (metadata only, nothing downloaded)."""
    items = dropbox_list_images(log=log, limit=limit,
                                account_id=account_id)
    base = mirror_base("dropbox", account_id)
    paths, id_map = [], {}
    downloaded = skipped = failed = 0
    for i, item in enumerate(items, 1):
        file_id = item.get("id") or item.get("path_lower", "")
        local = base / mirror_filename(
            "dropbox", file_id, item.get("name") or "photo",
            account_id=account_id)
        id_map[str(local)] = file_id
        paths.append(str(local))
        modified = _iso_epoch(item.get("server_modified") or
                              item.get("client_modified"))
        if _mirror_unchanged(local, item.get("size"), modified):
            skipped += 1
        else:
            try:
                dropbox_download(file_id, local,
                                 account_id=account_id)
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


# ------------------------------------------------- per-account dispatch
_LISTERS = {"google": drive_list_images,
            "microsoft": onedrive_list_images,
            "dropbox": dropbox_list_images}
_MIRRORS = {"google": drive_mirror, "microsoft": onedrive_mirror,
            "dropbox": dropbox_mirror}
_DOWNLOADERS = {"google": drive_download,
                "microsoft": onedrive_download,
                "dropbox": dropbox_download}
_DELETERS = {"google": drive_delete, "microsoft": onedrive_delete,
             "dropbox": dropbox_delete}


def list_images(service, account_id=MAIN_ACCOUNT, log=print,
                limit=0):
    return _LISTERS[service](log=log, limit=limit,
                             account_id=account_id)


def mirror_account(service, account_id=MAIN_ACCOUNT, log=print,
                   limit=0, progress=None, stats_out=None):
    return _MIRRORS[service](log=log, limit=limit,
                             progress=progress,
                             stats_out=stats_out,
                             account_id=account_id)


def download_copy(service, cloud_id, dest, account_id=None):
    return _DOWNLOADERS[service](cloud_id, dest,
                                 account_id=account_id)


def delete_copy(service, cloud_id, approved=False, account_id=None,
                permanent=False):
    if service == "google":
        return drive_delete(cloud_id, approved=approved,
                            permanent=permanent,
                            account_id=account_id)
    return _DELETERS[service](cloud_id, approved=approved,
                              account_id=account_id)
