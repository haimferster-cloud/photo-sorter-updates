"""Origin layer: understand WHERE every folder/photo really lives.

Haim's rule (1.7.0): it is not enough to see a photo - the app must
understand who it belongs to and where it spreads. So every folder
and photo gets an origin classification, from metadata only:

  local               plain folder on this PC -> scan locally
  synced_active       folder managed by a connected sync account
                      (OneDrive/Drive/Dropbox/iCloud) -> NEVER scan
                      via the PC (opening files downloads them);
                      scan only via the cloud API, separately
                      approved
  synced_disconnected folder NAMED like a sync folder (e.g. an old
                      "OneDrive" copy) but no connected account /
                      process / registry root points at it -> it is
                      just local files, scan it locally
  cloud_placeholder   Files On-Demand placeholder files inside:
                      metadata only, never opened, whatever the
                      folder is called
  app                 created/owned by an app (Claude, ChatGPT/
                      Codex, WhatsApp, Instagram, Telegram...):
                      local copy scans locally, but deleting it
                      does NOT delete the copy in the app/account
  phone / cloud_api / takeout: known from the index source

Active-vs-disconnected is decided WITHOUT opening any cloud file:
environment variables (OneDrive roots), Windows registry account
roots, sync-client config files (Dropbox info.json paths), running
sync processes, and placeholder attributes sampled via stat only.
Evidence is injectable so dry tests can simulate a connected or a
disconnected OneDrive folder on any OS.

For each photo, build_origin_map() lists every known copy (same
sha256 in the index), where each copy spreads (sync -> cloud +
other devices, app -> account/cloud chat, phone -> possible cloud
backup), and exactly what deleting each copy would and would not
do. Unknown copies outside the index are stated as unknown, never
guessed away.
"""
from __future__ import annotations

import json
import os
import subprocess
from .procutil import popen_hidden, run_hidden
import time
from pathlib import Path

# ---------------------------------------------------------------- labels
KIND_LABELS = {
    "local": "💻 מקומית על המחשב",
    "synced_active": "☁️ מסונכרנת פעילה (ענן)",
    "synced_disconnected": "📁 תיקיית ענן מנותקת (מקומית בפועל)",
    "cloud_placeholder": "☁️ קבצי ענן בלבד (placeholder)",
    "app": "🧩 של אפליקציה",
    "phone": "📱 טלפון",
    "cloud_api": "☁️ ענן (API)",
    "takeout": "🌈 עותק Takeout",
    "unknown": "❓ מקור לא ודאי",
}

PROVIDER_LABELS = {
    "onedrive": "OneDrive", "google-drive": "Google Drive",
    "dropbox": "Dropbox", "icloud": "iCloud", "samsung": "Samsung",
}

# Sync client process names (Windows) per provider.
PROCESSES = {
    "onedrive": ("onedrive.exe",),
    "google-drive": ("googledrivefs.exe", "google drive.exe"),
    "dropbox": ("dropbox.exe",),
    "icloud": ("iclouddrive.exe", "icloudphotos.exe", "applephotostreams.exe"),
    "samsung": ("samsungcloud.exe",),
}

# App ownership by path segment / package id. Deleting the local
# file does not delete the conversation/account copy.
APP_SEGMENTS = {
    "claude": ("Claude", "חשבון/שיחות Claude בענן"),
    "anthropic": ("Claude", "חשבון/שיחות Claude בענן"),
    "chatgpt": ("ChatGPT", "חשבון/שיחות ChatGPT בענן"),
    "openai": ("ChatGPT/OpenAI", "חשבון/שיחות ChatGPT בענן"),
    ".codex": ("Codex", "פרויקטי Codex (מקומי/חשבון OpenAI)"),
    "codex": ("Codex", "פרויקטי Codex (מקומי/חשבון OpenAI)"),
    "whatsapp": ("WhatsApp", "הטלפון + גיבוי WhatsApp"),
    "com.whatsapp": ("WhatsApp", "הטלפון + גיבוי WhatsApp"),
    "com.whatsapp.w4b": ("WhatsApp Business", "הטלפון + גיבוי WhatsApp"),
    "instagram": ("Instagram", "חשבון Instagram"),
    "com.instagram.android": ("Instagram", "חשבון Instagram"),
    "telegram": ("Telegram", "ענן Telegram"),
    "org.telegram.messenger": ("Telegram", "ענן Telegram"),
    "messenger": ("Messenger", "חשבון Messenger/Facebook"),
    "com.facebook.orca": ("Messenger", "חשבון Messenger/Facebook"),
    "facebook": ("Facebook", "חשבון Facebook"),
    "snapchat": ("Snapchat", "חשבון Snapchat"),
    "tiktok": ("TikTok", "חשבון TikTok"),
    "com.zhiliaoapp.musically": ("TikTok", "חשבון TikTok"),
    "cursor": ("Cursor", "פרויקטי Cursor"),
    ".cursor": ("Cursor", "פרויקטי Cursor"),
}


def _parts(path):
    return [p for p in str(path).replace("\\", "/").lower().split("/")
            if p]


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path))).rstrip("\\/")


def _under(path, root):
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r + os.sep) or p.startswith(r + "/")


def provider_for_path(path):
    """Sync provider suggested by the folder NAME only ("" if none).

    A name is a hint, not proof: classify_folder decides whether
    that provider is actually connected to this folder."""
    from .core import synced_source_for_path
    return synced_source_for_path(path)


def app_for_path(path):
    """(app_label, where_it_also_lives) or ("", "")."""
    for part in _parts(path):
        if part in APP_SEGMENTS:
            return APP_SEGMENTS[part]
    return "", ""


# ------------------------------------------------------------ evidence
def _running_processes():
    """Lowercased process names; metadata only, best effort."""
    if os.name != "nt":
        return set()
    try:
        out = run_hidden(["tasklist", "/fo", "csv", "/nh"],
                             capture_output=True, text=True,
                             timeout=20).stdout
        names = set()
        for line in out.splitlines():
            first = line.split('","')[0].strip('"').lower()
            if first:
                names.add(first)
        return names
    except Exception:
        return set()


def _registry_onedrive_roots():
    roots = []
    if os.name != "nt":
        return roots
    try:
        import winreg
        base = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Microsoft\OneDrive\Accounts")
        i = 0
        while True:
            try:
                name = winreg.EnumKey(base, i); i += 1
            except OSError:
                break
            try:
                sub = winreg.OpenKey(base, name)
                value, _ = winreg.QueryValueEx(sub, "UserFolder")
                if value:
                    roots.append(str(value))
            except OSError:
                continue
    except Exception:
        pass
    return roots


def _dropbox_roots(home):
    roots = []
    for cfg in (home / "AppData" / "Local" / "Dropbox" / "info.json",
                home / "AppData" / "Roaming" / "Dropbox" / "info.json",
                home / ".dropbox" / "info.json"):
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            for account in data.values():
                if isinstance(account, dict) and account.get("path"):
                    roots.append(str(account["path"]))
        except Exception:
            continue
    return roots


def collect_evidence(home=None):
    """Snapshot of sync evidence on this machine (no file opens
    of photos; only env/registry/process/config metadata)."""
    home = Path(home or Path.home())
    env = os.environ
    roots = {"onedrive": [], "google-drive": [], "dropbox": [],
             "icloud": [], "samsung": []}
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if env.get(var):
            roots["onedrive"].append(env[var])
    roots["onedrive"] += _registry_onedrive_roots()
    roots["dropbox"] += _dropbox_roots(home)
    # Google Drive for desktop: mounted "My Drive" drive letter
    if os.name == "nt":
        for letter in "GHIJKLMNOPQRSTUVWXYZ":
            p = Path(f"{letter}:/My Drive")
            try:
                if p.exists():
                    roots["google-drive"].append(str(p))
            except OSError:
                pass
    config_dirs = {
        "onedrive": [home / "AppData" / "Local" / "Microsoft" / "OneDrive"],
        "google-drive": [home / "AppData" / "Local" / "Google" / "DriveFS"],
        "dropbox": [home / "AppData" / "Local" / "Dropbox"],
        "icloud": [home / "AppData" / "Local" / "Apple Inc" / "iCloudDrive",
                   home / "AppData" / "Roaming" / "Apple Computer"],
        "samsung": [],
    }
    return {
        "roots": roots,
        "processes": _running_processes(),
        "config_dirs": {k: [str(p) for p in v if p.exists()]
                        for k, v in config_dirs.items()},
        "home": str(home),
    }


_EVIDENCE_CACHE = {"at": 0.0, "value": None}


def evidence_cached(ttl=60):
    now = time.time()
    if _EVIDENCE_CACHE["value"] is None or \
            now - _EVIDENCE_CACHE["at"] > ttl:
        _EVIDENCE_CACHE["value"] = collect_evidence()
        _EVIDENCE_CACHE["at"] = now
    return _EVIDENCE_CACHE["value"]


def _placeholder_sample(folder, limit=300):
    """(placeholder_count, real_count) from stat metadata only.

    Walks at most `limit` files; never opens a file."""
    from .core import IMAGE_EXTS, VIDEO_EXTS, is_cloud_placeholder
    exts = IMAGE_EXTS | VIDEO_EXTS
    placeholders = real = 0
    visited = 0
    stack = [Path(folder)]
    while stack and placeholders + real < limit and visited < 2000:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            visited += 1
            if placeholders + real >= limit or visited >= 2000:
                break
            try:
                if entry.is_dir(follow_symlinks=False):
                    if not entry.is_symlink():
                        stack.append(Path(entry.path))
                elif Path(entry.name).suffix.lower() in exts:
                    st = entry.stat(follow_symlinks=False)
                    if is_cloud_placeholder(entry.path, st):
                        placeholders += 1
                    else:
                        real += 1
            except OSError:
                continue
    return placeholders, real


# -------------------------------------------------------- classification
def classify_folder(path, evidence=None, sample=True):
    """Origin of one folder. Returns a dict (see module docstring).

    scan_route: "local" (safe to scan on the PC),
    "cloud_api" (only via the provider API, separately approved),
    "metadata_only" (placeholders: list, never open).
    """
    path = Path(path)
    ev = evidence if evidence is not None else evidence_cached()
    # Registered roots outrank naming hints, including custom root names
    # and nested roots belonging to a different provider.
    matches = [(len(_norm(root)), service, root)
               for service, roots in (ev.get("roots") or {}).items()
               if service in PROVIDER_LABELS
               for root in roots if root and _under(path, root)]
    registered = max(matches, default=None)
    provider = provider_for_path(path)
    if registered:
        provider = registered[1]
    app, app_elsewhere = app_for_path(path)
    placeholders = real = 0
    if sample and path.is_dir():
        placeholders, real = _placeholder_sample(path)
    result = {
        "path": str(path), "provider": provider, "app": app,
        "app_elsewhere": app_elsewhere,
        "placeholder_sample": placeholders, "real_sample": real,
        "evidence": [], "warnings": [], "confidence": "high",
    }
    if not provider:
        if placeholders and not real:
            result.update(kind="cloud_placeholder",
                          scan_route="metadata_only",
                          delete_propagation="הקבצים בענן בלבד; "
                          "מחיקה מקומית לא אפשרית/לא בטוחה — "
                          "מוחקים דרך שירות הענן")
            result["warnings"].append(
                "כל הקבצים שנדגמו הם placeholder מהענן — לא נפתחים")
        elif app:
            result.update(kind="app", scan_route="local",
                          delete_propagation=(
                              f"מחיקת הקובץ המקומי לא מוחקת את "
                              f"העותק ב-{app_elsewhere}; למחיקה מלאה "
                              f"צריך למחוק גם בתוך {app}"))
            if placeholders:
                result["warnings"].append(
                    f"{placeholders} קבצי placeholder בדגימה — "
                    "יידלגו, לא ייפתחו")
        else:
            result.update(kind="local", scan_route="local",
                          delete_propagation="מחיקה כאן מוחקת רק "
                          "את העותק הזה במחשב")
            if placeholders:
                result["warnings"].append(
                    f"{placeholders} קבצי placeholder בדגימה — "
                    "יידלגו, לא ייפתחו")
        result["label"] = KIND_LABELS[result["kind"]] + \
            (f" · {app}" if app and result["kind"] == "app" else "")
        return result

    # Folder named like a sync folder: is the account connected?
    roots = (ev.get("roots") or {}).get(provider, [])
    processes = ev.get("processes") or set()
    config_dirs = (ev.get("config_dirs") or {}).get(provider, [])
    matched_root = next((r for r in roots if _under(path, r)), "")
    process_running = any(p in processes
                          for p in PROCESSES.get(provider, ()))
    if matched_root:
        result["evidence"].append(
            f"שורש סנכרון רשום של {PROVIDER_LABELS[provider]}: "
            f"{matched_root}")
    if process_running:
        result["evidence"].append(
            f"תהליך הסנכרון של {PROVIDER_LABELS[provider]} רץ")
    if config_dirs:
        result["evidence"].append(
            f"קיימת תצורת חשבון {PROVIDER_LABELS[provider]} במחשב")
    if placeholders:
        result["evidence"].append(
            f"{placeholders} קבצי placeholder בדגימה (ענן בלבד)")

    # The folder IS (or is inside) a registered sync root, or holds
    # placeholders: connected. A same-named folder elsewhere with no
    # registered root pointing at it is a disconnected local copy,
    # even if the provider app runs for a different account/folder.
    connected = bool(matched_root or placeholders)
    if connected:
        result.update(
            kind="synced_active", scan_route="cloud_api",
            delete_propagation=(
                f"מחיקה כאן מתפשטת דרך הסנכרון ל-{PROVIDER_LABELS[provider]} "
                "בענן ולמכשירים המסונכרנים (אחרי שהסנכרון רץ); "
                "בדרך כלל יש פח/שחזור בענן לזמן מוגבל"))
        result["warnings"].append(
            "לא נסרקת דרך המחשב — פתיחת קבצים עלולה להוריד "
            "אותם מהענן. סריקה רק דרך ה-API, באישור נפרד")
        if not process_running:
            result["warnings"].append(
                "תהליך הסנכרון לא רץ כרגע — שינויים/מחיקות "
                "יתפשטו כשהוא יופעל")
    else:
        result.update(
            kind="synced_disconnected", scan_route="local",
            confidence="medium" if (process_running or config_dirs)
            else "high",
            delete_propagation=(
                f"התיקייה מנותקת מ-{PROVIDER_LABELS[provider]}: "
                "מחיקה כאן מוחקת רק את העותק המקומי ולא נוגעת "
                "בשום חשבון ענן"))
        result["evidence"].append(
            f"אין שורש סנכרון רשום של {PROVIDER_LABELS[provider]} "
            "שמצביע על התיקייה הזו, ואין קבצי placeholder")
        if process_running or config_dirs:
            result["warnings"].append(
                f"{PROVIDER_LABELS[provider]} מחובר במחשב אבל "
                "לתיקייה אחרת — זו נראית עותק מקומי מנותק; "
                "אם תחבר אותה מחדש, מחיקות עלולות להתפשט אז")
    result["label"] = (f"{KIND_LABELS[result['kind']]} · "
                       f"{PROVIDER_LABELS[provider]}")
    return result


_CLASSIFY_CACHE = {}


def classify_path(path, evidence=None):
    """Classify the folder containing `path` (cached per folder)."""
    folder = str(Path(path).parent)
    if evidence is not None:
        return classify_folder(folder, evidence=evidence)
    now = time.time()
    hit = _CLASSIFY_CACHE.get(folder)
    if hit and now - hit[0] < 60:
        return hit[1]
    value = classify_folder(folder)
    _CLASSIFY_CACHE[folder] = (now, value)
    return value


def is_active_synced_path(path, evidence=None):
    """True only for a CONNECTED sync folder (never scan locally).

    A disconnected folder that merely shares the name (old OneDrive
    copy) returns False and is scanned like any local folder."""
    # Check registered roots before any name hint or directory sampling.
    # Callers also pass the root directory itself, not just file paths.
    ev = evidence if evidence is not None else evidence_cached()
    if any(root and _under(path, root)
           for service, roots in (ev.get("roots") or {}).items()
           if service in PROVIDER_LABELS for root in roots):
        return True
    if not provider_for_path(path):
        return False
    if Path(path).is_dir():
        return classify_folder(path, evidence=ev)["kind"] == "synced_active"
    return classify_path(path, evidence=ev)["kind"] == "synced_active"


# ------------------------------------------------------------ photo map
def _copy_node(photo, evidence=None):
    """One known copy: where it is, where it spreads, delete effect."""
    source = photo.source or "folder"
    node = {"path": photo.path, "source": source,
            "remote_path": photo.remote_path or "",
            "cloud_id": photo.cloud_id or "",
            "missing": bool(photo.missing), "spreads_to": [],
            "delete_effect": "", "warnings": []}
    if source.startswith("adb:"):
        serial = source.split(":", 1)[1]
        try:
            from .sources import phone_label
            phone_name = phone_label(serial)
        except Exception:
            phone_name = f"📱 טלפון {serial}"
        node.update(kind="phone",
                    label=f"{phone_name} ({serial})",
                    delete_effect="מחיקה מהטלפון מוחקת את הקובץ "
                    "בטלפון; המראה במחשב והגיבוי בענן (אם פעיל) "
                    "לא נמחקים מזה לבד")
        node["spreads_to"] = ["מראה במחשב (של הגלריה)",
                              "גיבוי ענן של הטלפון — אם פעיל "
                              "(Google Photos/OneDrive/Samsung)"]
        node["warnings"].append(
            "לא ידוע מהאינדקס אם גיבוי הענן של הטלפון פעיל — "
            "בדוק באפליקציית הגיבוי לפני מחיקה מלאה")
        return node
    from .core import parse_cloud_source
    _service, _account = parse_cloud_source(source)
    if _service and photo.cloud_id:
        label = PROVIDER_LABELS[source.split(":")[0]]
        try:
            from . import cloud as _cloud
            account_label = _cloud.source_label(source)
        except Exception:
            account_label = label
        node.update(kind="cloud_api",
                    label=f"{KIND_LABELS['cloud_api']} · {account_label}",
                    delete_effect=f"מחיקה דרך ה-API מעבירה לפח "
                    f"ב-{label} ומתפשטת למכשירים מסונכרנים; "
                    "המראה המקומית של הגלריה נמחקת בנפרד")
        node["spreads_to"] = [f"{label} בענן",
                              "מכשירים/תיקיות מסונכרנות של אותו חשבון בלבד",
                              "מראה מקומית של הגלריה"]
        return node
    if source == "google-photos-takeout":
        node.update(kind="takeout", label=KIND_LABELS["takeout"],
                    delete_effect="מחיקת עותק ה-Takeout לא מוחקת "
                    "כלום מ-Google Photos; למחיקה שם נכנסים ידנית "
                    "ל-photos.google.com (אין API מחיקה)")
        node["spreads_to"] = ["Google Photos (המקור, לא נמחק מכאן)"]
        return node
    origin = classify_path(photo.path, evidence=evidence)
    node.update(kind=origin["kind"], label=origin["label"],
                provider=origin["provider"], app=origin["app"],
                origin=origin,
                delete_effect=origin["delete_propagation"])
    node["warnings"] += origin["warnings"]
    if origin["kind"] == "synced_active":
        node["spreads_to"] = [
            f"{PROVIDER_LABELS[origin['provider']]} בענן",
            "כל המכשירים שמסונכרנים לאותו חשבון"]
    elif origin["kind"] == "app":
        node["spreads_to"] = [origin["app_elsewhere"]]
        node["warnings"].append(
            f"למחיקה מלאה: מחק גם בתוך {origin['app']} "
            "(שיחה/חשבון), אחרת העותק שם נשאר")
    elif origin["kind"] == "synced_disconnected":
        node["spreads_to"] = []
    return node


def build_origin_map(photo, all_photos, evidence=None):
    """Full origin/spread map for one photo and all known copies."""
    copies = [photo]
    if photo.sha256:
        copies = [p for p in all_photos
                  if p.sha256 == photo.sha256] or [photo]
    nodes = [_copy_node(p, evidence=evidence) for p in copies]
    warnings = []
    for node in nodes:
        warnings += node["warnings"]
    if len(nodes) == 1:
        warnings.append("זה העותק היחיד שהאינדקס מכיר; עותקים "
                        "מחוץ למקורות שנסרקו (אפליקציות, עננים "
                        "לא מחוברים, מכשירים אחרים) לא ידועים")
    else:
        warnings.append(f"יש {len(nodes)} עותקים ידועים באינדקס — "
                        "מחיקת אחד לא מוחקת את השאר, אלא אם "
                        "המחיקה מתפשטת דרך סנכרון/ענן כמפורט")
    return {"path": photo.path, "sha256": photo.sha256,
            "copies": nodes, "copy_count": len(nodes),
            "warnings": sorted(set(warnings))}


def deletion_preview(paths, all_photos, everywhere=False,
                     evidence=None):
    """What deleting these photos would do, per copy, before approval.

    Never deletes. Returns consequences + warnings so the confirm
    dialog can show exactly where deletion spreads and where a
    copy would survive (app account, Google Photos, phone backup).
    """
    by_path = {p.path: p for p in all_photos}
    targets = [by_path[p] for p in paths if p in by_path]
    if everywhere:
        hashes = {p.sha256 for p in targets if p.sha256}
        copies = [p for p in all_photos if p.sha256 in hashes] \
            or targets
    else:
        copies = targets
    nodes = [_copy_node(p, evidence=evidence) for p in copies]
    survives, spreads = [], []
    for node in nodes:
        if node["kind"] in ("app", "takeout", "phone"):
            survives.append(
                f"{node['label']}: {node['path']} — "
                + ("; ".join(node["spreads_to"]) or "עותק חיצוני")
                + " לא יימחק מהמחיקה המקומית לבדה")
        if node["kind"] in ("synced_active", "cloud_api"):
            spreads.append(
                f"{node['label']}: {node['path']} — המחיקה "
                "תתפשט לענן ולמכשירים מסונכרנים")
    warnings = sorted({w for n in nodes for w in n["warnings"]})
    return {"copies": nodes, "copy_count": len(nodes),
            "everywhere": bool(everywhere),
            "spreads": spreads, "survives": survives,
            "warnings": warnings}
