"""Cloud sources: Google Drive, OneDrive, Google Photos (+Takeout).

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

GOOGLE_SCOPES = ("https://www.googleapis.com/auth/drive "
                 "https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata")
MS_SCOPES = "offline_access Files.ReadWrite User.Read"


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


def _save_tokens(tokens):
    HOME.mkdir(parents=True, exist_ok=True)
    TOKENS_PATH.write_text(json.dumps(tokens, indent=2), encoding="utf-8")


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


def _http_json(method, url, token="", data=None, headers=None):
    status, raw = _http(method, url, token=token, data=data, headers=headers)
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

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            code_holder["code"] = (qs.get("code") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("אפשר לסגור את החלון ולחזור לתוכנית.".encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    redirect = f"http://127.0.0.1:{port}/"
    params = {"client_id": client_id, "redirect_uri": redirect,
              "response_type": "code", "scope": scope,
              "access_type": "offline", "prompt": "consent"}
    params.update(extra or {})
    url = auth_url_template + "?" + urllib.parse.urlencode(params)
    print("פותח דפדפן לאישור החשבון...")
    webbrowser.open(url)
    server.handle_request()
    server.server_close()
    code = code_holder.get("code")
    if not code:
        raise RuntimeError("לא התקבל קוד אישור מהדפדפן")
    data = {"code": code, "client_id": client_id, "redirect_uri": redirect,
            "grant_type": "authorization_code", "scope": scope}
    if client_secret:
        data["client_secret"] = client_secret
    token = _http_json("POST", token_url, data=data)
    token["obtained_at"] = time.time()
    return token


def google_auth():
    cfg = load_config().get("google", {})
    if not cfg.get("client_id"):
        raise RuntimeError(
            "חסר client_id של Google. צור OAuth client (Desktop) ב-"
            "console.cloud.google.com, הפעל Drive API + Photos Library API, "
            f"ושמור ב-{CONFIG_PATH}: "
            '{"google":{"client_id":"...","client_secret":"..."}}')
    token = _oauth_loopback(
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        cfg["client_id"], cfg.get("client_secret", ""), GOOGLE_SCOPES)
    tokens = _tokens()
    tokens["google"] = token
    _save_tokens(tokens)
    return token


def microsoft_auth():
    cfg = load_config().get("microsoft", {})
    if not cfg.get("client_id"):
        raise RuntimeError(
            "חסר client_id של Microsoft. רשום אפליקציה ב-"
            "entra.microsoft.com (redirect: http://127.0.0.1, "
            "הרשאות Files.ReadWrite + offline_access), ושמור ב-"
            f'{CONFIG_PATH}: {{"microsoft":{{"client_id":"..."}}}}')
    token = _oauth_loopback(
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        cfg["client_id"], cfg.get("client_secret", ""), MS_SCOPES)
    tokens = _tokens()
    tokens["microsoft"] = token
    _save_tokens(tokens)
    return token


def _access_token(service):
    tokens = _tokens()
    token = tokens.get(service)
    if not token:
        raise RuntimeError(f"לא מחובר ל-{service}. הרץ: cloud-auth {service}")
    expires = token.get("obtained_at", 0) + token.get("expires_in", 3600)
    if time.time() < expires - 120:
        return token["access_token"]
    # refresh
    cfg = load_config()
    if service == "google":
        data = {"client_id": cfg["google"]["client_id"],
                "client_secret": cfg["google"].get("client_secret", ""),
                "refresh_token": token["refresh_token"],
                "grant_type": "refresh_token"}
        url = "https://oauth2.googleapis.com/token"
    else:
        data = {"client_id": cfg["microsoft"]["client_id"],
                "refresh_token": token["refresh_token"],
                "grant_type": "refresh_token", "scope": MS_SCOPES}
        url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    fresh = _http_json("POST", url, data=data)
    fresh.setdefault("refresh_token", token.get("refresh_token"))
    fresh["obtained_at"] = time.time()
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
