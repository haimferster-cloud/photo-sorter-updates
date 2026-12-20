"""Cloud accounts + sources: Google, Microsoft, Dropbox, manual.

2.0.0 accounts screen: prominent per-provider cards (status,
account, read/delete permissions, connect in browser, disconnect).
Connecting and discovery are metadata-only: no cloud photo is
downloaded to the PC. A deep scan downloads only new/changed
copies to the local mirror, and only after separate per-source
approval (existing pipeline rule).

Google Drive, OneDrive, Google Photos (+Takeout).

Honest API limits (checked Dec 2026):
- Google Photos Library API: since 31 Mar 2025 it can ONLY see media
  the app itself created/uploaded. It cannot list/search/delete the
  user's existing library. Existing library access = Google Takeout
  import (full copy) or the interactive Picker (user selects items).
  There is NO API delete for Google Photos.
- Google Drive API v3: full list/download; delete = trash (or
  permanent) with user approval. Needs OAuth client the user creates
  once in Google Cloud Console (free), stored in cloud.json.
- OneDrive via Microsoft Graph: full list/download; delete goes to
  the OneDrive recycle bin. Needs an Entra app registration client_id.

Tokens are stored locally in ~/.photo_sorter/tokens.json.
Downloads mirror into ~/.photo_sorter/cloud_mirror/<service>/ so the
same tagging/gallery/dedupe pipeline works on everything.
"""
from __future__ import annotations

import json
import os
import secrets
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HOME = Path.home() / ".photo_sorter"
CONFIG_PATH = HOME / "cloud.json"
TOKENS_PATH = HOME / "tokens.json"
MIRROR = HOME / "cloud_mirror"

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
     "desc": "כל התמונות ב-Drive דרך ה-API הרשמי, בלי לסרוק "
             "תיקייה מסונכרנת ובלי להוריד מהענן באיתור.",
     "can_read": True, "can_delete": True,
     "read_label": "קריאה: רשימת תמונות ומטא-דאטה",
     "delete_label": "מחיקה: לפח Drive, רק באישור שלך",
     "setup_url": "https://console.cloud.google.com/apis/credentials",
     "setup_steps": [
         "פתח Google Cloud Console וצור פרויקט (חינם).",
         "הפעל Drive API ו-Photos Library API.",
         "צור OAuth client מסוג Desktop app.",
         "הדבק כאן Client ID ו-Client Secret, שמור, ולחץ חבר."],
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
     "desc": "כל התמונות ב-OneDrive דרך Microsoft Graph, בלי "
             "לסרוק את תיקיית OneDrive במחשב ובלי להוריד באיתור.",
     "can_read": True, "can_delete": True,
     "read_label": "קריאה: רשימת תמונות ומטא-דאטה",
     "delete_label": "מחיקה: לסל המחזור של OneDrive, רק באישור",
     "setup_url": "https://entra.microsoft.com/",
     "setup_steps": [
         "פתח Microsoft Entra וצור App registration.",
         "Redirect URI מסוג Web: http://127.0.0.1",
         "הרשאות: Files.ReadWrite, User.Read, offline_access.",
         "הדבק כאן Application (client) ID, שמור, ולחץ חבר."],
     "needs_secret": False},
    {"id": "dropbox", "service": "dropbox", "icon": "📦",
     "name": "Dropbox",
     "desc": "כל התמונות ב-Dropbox דרך ה-API הרשמי, בלי לסרוק "
             "את תיקיית Dropbox במחשב ובלי להוריד באיתור.",
     "can_read": True, "can_delete": True,
     "read_label": "קריאה: רשימת תמונות ומטא-דאטה",
     "delete_label": "מחיקה: לפח Dropbox, רק באישור שלך",
     "setup_url": "https://www.dropbox.com/developers/apps",
     "setup_steps": [
         "פתח Dropbox App Console וצור אפליקציה (Scoped access, Full Dropbox).",
         "הרשאות: account_info.read, files.metadata.read, "
         "files.content.read, files.content.write.",
         "Redirect URI: http://127.0.0.1/ (הגלריה מוסיפה פורט מקומי; "
         "אם Dropbox דורש כתובת מדויקת, השתמש באפליקציית Desktop).",
         "הדבק כאן App key ו-App secret, שמור, ולחץ חבר."],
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
        connected = _token_connected(token)
        configured = bool(service and
                          (cfg.get(service) or {}).get("client_id"))
        account = (token or {}).get("account") or {}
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
            "attention": [p["id"] for p in out if p["needs_attention"]]}


def _http(method, url, token="", data=None, headers=None, timeout=120):
    req = urllib.request.Request(url, method=method)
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


def connect(service):
    """Connect one OAuth service in the browser. Returns account."""
    fn = {"google": google_auth, "microsoft": microsoft_auth,
          "dropbox": dropbox_auth}.get(service)
    if fn is None:
        raise ValueError(f"לשירות {service} אין חיבור OAuth חיצוני")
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
        local = base / f"{item['id'][:12]}_{name}"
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
    """Recursive image list via Graph delta/children walk."""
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
        local = base / f"{item['id'][:16]}_{item.get('name') or item['id']}"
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
    """Metadata-only recursive image list via Dropbox API."""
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
