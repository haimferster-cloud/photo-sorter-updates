"""Version / update channel.

One fixed channel, no pile of crash ZIPs:
- The installed version lives in ``version.json`` next to the program
  (and ``__version__`` as fallback) and is shown in the UI.
- Updates check the fixed GitHub channel by default; a custom
  URL can override it (saved in
  ``~/.photo_sorter/update.json`` — settings, never overwritten by an
  update). The URL points to a small ``version.json`` manifest:
      {"version": "1.2.0", "zip_url": "https://…/photo-sorter.zip",
       "changelog": "מה חדש…", "sha256": "<optional>"}
  A local folder path / file:// URL works too (folder containing
  version.json + the ZIP), for a synced "updates" folder.
- Applying an update replaces ONLY program files (photo_sorter/,
  *.bat, *.ps1, *.vbs, README/CHANGELOG, requirements.txt, version.json,
  icons). The index, settings, trash, mirrors and photos live in
  ``~/.photo_sorter`` and are never touched.
- Before replacing, the current program files are backed up to
  ``.backup-<old-version>-<timestamp>/`` inside the install folder;
  ``update-rollback`` restores the newest backup.
- Fallback with no server at all: a small update ZIP dragged onto
  ``update-from-zip.bat`` (or ``update --zip file.zip``) applies the
  same safe way.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from . import __version__

APP_ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home() / ".photo_sorter"
CONFIG_PATH = HOME / "update.json"
# Fixed update channel (GitHub) — no link to paste.
# GitHub API contents endpoint (raw media type) instead of
# raw.githubusercontent.com: the raw CDN can serve a stale
# version.json for minutes after a push, hiding new versions.
DEFAULT_UPDATE_URL = ("https://api.github.com/repos/"
                      "haimferster-cloud/photo-sorter-updates/"
                      "contents/version.json?ref=main")

# Only these paths inside an update ZIP may replace installed files.
ALLOWED_PREFIXES = ("photo_sorter/",)
ALLOWED_FILES = {"version.json", "README-HE.md", "CHANGELOG-HE.md",
                 "requirements.txt", "icon.ico", "icon.png",
                 "DEVELOPER-HE.md", "AGENTS.md"}
ALLOWED_SUFFIXES = (".bat", ".ps1", ".vbs")


def current_version() -> str:
    try:
        data = json.loads((APP_ROOT / "version.json").read_text("utf-8"))
        if data.get("version"):
            return str(data["version"])
    except Exception:
        pass
    return __version__


def _ver_tuple(v: str):
    parts = []
    for piece in str(v).strip().lstrip("v").split("."):
        digits = "".join(c for c in piece if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def get_update_url() -> str:
    """Saved URL wins only if it is a deliberate custom channel.

    An empty value, or an old saved http(s) link from before the
    fixed GitHub channel existed (e.g. an expiring file link that
    still serves an old version.json), is ignored in favour of
    DEFAULT_UPDATE_URL — otherwise the app reports "latest version"
    forever. Local folder / file:// channels stay honoured.
    """
    try:
        url = str(json.loads(CONFIG_PATH.read_text("utf-8"))
                  .get("url", "")).strip()
    except Exception:
        return DEFAULT_UPDATE_URL
    if not url or url == DEFAULT_UPDATE_URL:
        return DEFAULT_UPDATE_URL
    if url.startswith(("http://", "https://")):
        return DEFAULT_UPDATE_URL
    return url


def set_update_url(url: str) -> str:
    HOME.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps({"url": url.strip()},
                                      ensure_ascii=False), "utf-8")
    return url.strip()


def _read_bytes(source: str) -> bytes:
    """Read from https://, file://, or a plain local path/folder."""
    source = source.strip()
    if source.startswith(("http://", "https://")):
        # Cache-busting: raw.githubusercontent.com / CDNs cache
        # version.json, which made the app miss new versions.
        sep = "&" if "?" in source else "?"
        busted = f"{source}{sep}t={time.time_ns()}"
        req = urllib.request.Request(
            busted, headers={"User-Agent": "photo-sorter-updater",
                             "Cache-Control": "no-cache",
                             "Pragma": "no-cache",
                             "Accept": "application/vnd.github.raw+json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()
    path = Path(source[7:] if source.startswith("file://") else source)
    path = path.expanduser()
    if path.is_dir():                      # updates folder
        path = path / "version.json"
    return path.read_bytes()


def fetch_manifest(url: str = "") -> dict:
    url = (url or get_update_url()).strip()
    if not url:
        raise ValueError("לא הוגדר קישור עדכונים. הדבק קישור קבוע "
                         "ל-version.json (פעם אחת) או עדכן מ-ZIP.")
    # raw.githubusercontent.com CDN nodes can briefly disagree after
    # a push; fetch a few cache-busted copies and keep the newest.
    manifest = None
    attempts = 3 if url.startswith(("http://", "https://")) else 1
    for _ in range(attempts):
        candidate = json.loads(_read_bytes(url).decode("utf-8"))
        if manifest is None or _ver_tuple(candidate.get("version", "0")) \
                > _ver_tuple(manifest.get("version", "0")):
            manifest = candidate
    if not manifest.get("version"):
        raise ValueError("קובץ העדכונים לא תקין: חסר version")
    # Relative zip_url resolves against the manifest location.
    zip_url = str(manifest.get("zip_url", "")).strip()
    if zip_url and not zip_url.startswith(
            ("http://", "https://", "file://", "/", "\\")) \
            and ":" not in zip_url[:3]:
        if url.startswith(("http://", "https://")):
            zip_url = url.rsplit("/", 1)[0] + "/" + zip_url
        else:
            base = Path(url[7:] if url.startswith("file://") else url)
            if base.is_file():
                base = base.parent
            zip_url = str(base / zip_url)
        manifest["zip_url"] = zip_url
    return manifest


def check_update(url: str = "") -> dict:
    try:
        manifest = fetch_manifest(url)
    except Exception as exc:
        # Never report "latest version" when the check itself failed.
        raise ValueError(
            "בדיקת העדכונים נכשלה — לא הצלחתי להגיע לערוץ "
            f"העדכונים ב-GitHub. בדוק חיבור לאינטרנט ונסה שוב. ({exc})"
        ) from exc
    cur, new = current_version(), str(manifest["version"])
    return {"current": cur, "latest": new,
            "update_available": _ver_tuple(new) > _ver_tuple(cur),
            "changelog": manifest.get("changelog", ""),
            "zip_url": manifest.get("zip_url", ""),
            "sha256": manifest.get("sha256", "")}


def _allowed(name: str) -> bool:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        return False
    if p.parts[0].startswith(".backup"):
        return False
    rel = p.as_posix()
    if rel in ALLOWED_FILES:
        return True
    if len(p.parts) == 1 and rel.lower().endswith(ALLOWED_SUFFIXES):
        return True
    return rel.startswith(ALLOWED_PREFIXES) and "__pycache__" not in p.parts


def _program_files():
    for path in sorted(APP_ROOT.rglob("*")):
        if path.is_file():
            rel = path.relative_to(APP_ROOT).as_posix()
            if _allowed(rel):
                yield rel, path


def _backup() -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = APP_ROOT / f".backup-{current_version()}-{stamp}"
    for rel, path in _program_files():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return dest


def apply_zip(zip_path: Path, expected_sha256: str = "") -> dict:
    data = Path(zip_path).read_bytes()
    if expected_sha256:
        digest = hashlib.sha256(data).hexdigest()
        if digest.lower() != expected_sha256.strip().lower():
            raise ValueError("ה-ZIP לא תואם את החתימה (sha256) — "
                             "העדכון בוטל, שום דבר לא הוחלף.")
    with zipfile.ZipFile(Path(zip_path)) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        # Allow a single wrapping folder (photo-sorter/…) in the ZIP.
        roots = {PurePosixPath(n).parts[0] for n in names if n}
        strip = ""
        if len(roots) == 1 and not any(
                n.startswith("photo_sorter/") for n in names):
            strip = roots.pop() + "/"
        entries = []
        for name in names:
            rel = name[len(strip):] if strip and name.startswith(strip) \
                else name
            if _allowed(rel):
                entries.append((name, rel))
        if not any(rel == "version.json" for _, rel in entries) or \
                not any(rel.startswith("photo_sorter/")
                        for _, rel in entries):
            raise ValueError("זה לא ZIP עדכון של הגלריה "
                             "(חסר version.json או photo_sorter/).")
        backup = _backup()
        replaced = []
        for name, rel in entries:
            target = APP_ROOT / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(name))
            replaced.append(rel)
    return {"backup": str(backup), "replaced": replaced,
            "version": current_version()}


def apply_update(url: str = "") -> dict:
    info = check_update(url)
    if not info["update_available"]:
        return {"updated": False, **info}
    if not info["zip_url"]:
        raise ValueError("בקובץ העדכונים חסר zip_url")
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "update.zip"
        zip_path.write_bytes(_read_bytes(info["zip_url"]))
        result = apply_zip(zip_path, info.get("sha256", ""))
    return {"updated": True, "from": info["current"],
            "changelog": info["changelog"], **result}


def rollback() -> dict:
    backups = sorted(APP_ROOT.glob(".backup-*"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    if not backups:
        raise ValueError("אין גיבוי גרסה קודמת לשחזר ממנו.")
    backup = backups[0]
    restored = []
    for path in sorted(backup.rglob("*")):
        if path.is_file():
            rel = path.relative_to(backup).as_posix()
            if _allowed(rel):
                target = APP_ROOT / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
                restored.append(rel)
    return {"backup": str(backup), "restored": restored,
            "version": current_version()}
