"""Core: scanning, hashing, duplicates, blur, tagging, search, safe delete.

Everything runs locally. No network calls are made anywhere in this file.
Deletion NEVER happens without an explicit approval flag from the user,
and by default files are moved to a local trash folder with a manifest
so a mistake can be undone.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from .procutil import popen_hidden, run_hidden
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .categories import CATEGORIES, PATH_HINTS

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}

SOFTWARE_TAG = "תמונות תוכנה/פרויקטים"
# Local folders that are really an online backup/sync copy. A photo
# under one of these is labelled with the cloud source (not plain
# "pc"), and deleting the local file lets the sync client propagate
# the deletion online instead of the photo "coming back".
SYNCED_SOURCE_IDS = ("onedrive", "google-drive", "dropbox",
                     "icloud", "samsung")
SYNCED_SOURCE_LABELS = {
    "onedrive": "☁️ OneDrive (מסונכרן)",
    "google-drive": "☁️ Google Drive (מסונכרן)",
    "dropbox": "☁️ Dropbox (מסונכרן)",
    "icloud": "☁️ iCloud (מסונכרן)",
    "samsung": "☁️ Samsung (מסונכרן)",
}

# 2.2.0 multi-account cloud sources. The FIRST account of each
# service keeps the legacy source id ("onedrive" / "google-drive" /
# "dropbox") so an existing index, mirror and connection migrate
# untouched; every additional account is its own source
# ("onedrive:acct-xxxxxx"), so copies, approval, missing-marking
# and deletion never mix between accounts of the same service.
CLOUD_SOURCE_BASES = {"google": "google-drive",
                      "microsoft": "onedrive",
                      "dropbox": "dropbox"}
CLOUD_SERVICE_BY_SOURCE = {v: k for k, v in CLOUD_SOURCE_BASES.items()}
MAIN_CLOUD_ACCOUNT = "main"


def cloud_source_id(service, account_id=MAIN_CLOUD_ACCOUNT):
    base = CLOUD_SOURCE_BASES[service]
    if not account_id or account_id == MAIN_CLOUD_ACCOUNT:
        return base
    return f"{base}:{account_id}"


def parse_cloud_source(source):
    """(service, account_id) for a cloud-API source, else (None, '').

    "onedrive" -> ("microsoft", "main")  (legacy first account)
    "onedrive:acct-a1b2c3" -> ("microsoft", "acct-a1b2c3")"""
    source = str(source or "")
    if source in CLOUD_SERVICE_BY_SOURCE:
        return CLOUD_SERVICE_BY_SOURCE[source], MAIN_CLOUD_ACCOUNT
    base, sep, account_id = source.partition(":")
    if sep and base in CLOUD_SERVICE_BY_SOURCE and account_id:
        return CLOUD_SERVICE_BY_SOURCE[base], account_id
    return None, ""


def is_cloud_source(source):
    return parse_cloud_source(source)[0] is not None


def _path_parts(path) -> list:
    """Lowercased path segments, Windows or POSIX separators."""
    return [p for p in str(path).replace("\\", "/").lower().split("/")
            if p]


def synced_source_for_path(path) -> str:
    """Cloud source id when a local path lives in a synced folder.

    OneDrive / Google Drive / Dropbox / iCloud / Samsung, by folder
    name anywhere in the path (e.g. C:\\Users\\User\\OneDrive\\Pictures).
    Returns "" for a plain local path.
    """
    for part in _path_parts(path):
        if part == "onedrive" or part.startswith(("onedrive - ",
                                                  "onedrive_")) \
                or part in ("onedriveconsumer", "onedrivecommercial"):
            return "onedrive"
        if part in ("google drive", "my drive", "הכונן שלי",
                    "googledrive", "drivefs"):
            return "google-drive"
        if part == "dropbox" or part.startswith("dropbox ("):
            return "dropbox"
        if part in ("iclouddrive", "icloud drive", "icloud photos",
                    "icloud"):
            return "icloud"
        if part in ("samsung cloud", "samsung gallery", "samsung"):
            return "samsung"
    return ""


# Windows cloud placeholder attributes (Files On-Demand). Opening
# such a file downloads it from the cloud - NEVER open one during a
# local scan. Detected from stat metadata only, without opening.
_PLACEHOLDER_ATTRS = (
    0x00400000   # FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    | 0x00040000  # FILE_ATTRIBUTE_RECALL_ON_OPEN
    | 0x00001000  # FILE_ATTRIBUTE_OFFLINE
)


def is_cloud_placeholder(path, st=None) -> bool:
    """True for OneDrive/Drive/etc Files On-Demand placeholders.

    Uses Windows file attributes from stat (no file open). A file
    inside a synced folder without placeholder attributes is a real
    local copy, but local PC scans still exclude synced folders
    entirely (see computer.py) - cloud sources are scanned only
    via their API with separate per-source approval.
    """
    try:
        st = st or os.stat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0) or 0
    return bool(attrs & _PLACEHOLDER_ATTRS)


# Path segments that mark software/project images (SDK icons, skills,
# website/app assets, dev screenshots). These flood a personal
# gallery, so they are a separate category, hidden by default and
# handled last. Detection is by path/size only - no model, no delete.
_SOFTWARE_SEGMENTS = {
    ".codex", ".cursor", ".vscode", ".idea", "node_modules", "sdk",
    "sdks", "android-sdk", "site-packages", "dist-packages", ".venv",
    "venv", "bower_components", "assets", "drawable", "mipmap",
    "favicon", "favicons", "sprites", "sprite",
}
_SOFTWARE_SEGMENT_PREFIXES = ("drawable-", "mipmap-", "sdk-")
_PROJECT_SEGMENTS = {
    "projects", "project", "repos", "repo", "repositories", "github",
    "website", "websites", "webapp", "webapps", "src", "sourcecode",
    "dev", "development", "code",
}
_SCREENSHOT_WORDS = ("screenshot", "screen shot", "screen_", "capture",
                     "צילום מסך")
_ICON_WORDS = ("icon", "favicon", "logo", "ic_", "sprite",
               "placeholder")


def software_reason(photo) -> str:
    """Why this looks like a software/project image, or "" if personal.

    Strong path markers (sdk/drawable/.codex/node_modules/assets...)
    always count. Project folders and dev screenshots count together.
    A tiny icon/logo-sized file counts by size+name. A normal camera
    photo (DCIM/Camera Roll/Pictures) with no marker stays personal.
    """
    parts = _path_parts(photo.path)
    if not parts:
        return ""
    name = parts[-1]
    folders = parts[:-1]
    for part in folders:
        if part in _SOFTWARE_SEGMENTS or \
                part.startswith(_SOFTWARE_SEGMENT_PREFIXES):
            return f"תיקיית תוכנה/פרויקט ({part})"
    if any(part in _PROJECT_SEGMENTS for part in folders):
        if any(w in name or w in part
               for w in _SCREENSHOT_WORDS for part in folders + [name]):
            return "צילום מסך של פיתוח/פרויקט"
        return "בתוך תיקיית פרויקט/קוד"
    if any(w in name for w in _ICON_WORDS) and photo.width \
            and max(photo.width, photo.height) <= 512:
        return "אייקון/לוגו קטן"
    if photo.width and photo.height \
            and max(photo.width, photo.height) <= 128:
        return "תמונה זעירה (אייקון)"
    return ""


def is_software_photo(photo) -> bool:
    return bool(software_reason(photo))


@dataclass
class Photo:
    path: str
    size: int = 0
    mtime: float = 0.0
    sha256: str = ""
    ahash: str = ""          # perceptual average-hash (needs Pillow)
    width: int = 0
    height: int = 0
    blur_score: float = -1.0  # lower = blurrier; -1 = unknown
    tags: list = field(default_factory=list)       # [{"tag":..,"score":..,"source":..}]
    source: str = "folder"   # folder | adb:<serial> | onedrive[:acct-..] | google-drive[:..] | dropbox[:..] | takeout
    remote_path: str = ""    # path on phone (ADB) for delete-everywhere
    cloud_id: str = ""       # Drive / OneDrive file id
    caption: str = ""        # local VLM description (searchable)
    people: list = field(default_factory=list)  # names the user tagged
    missing: bool = False    # disappeared from its source (kept in index)
    last_seen: float = 0.0   # last scan that saw this file

    def tag_names(self):
        names = [t["tag"] for t in self.tags]
        # Derived from path/size, so an existing index classifies
        # correctly with no rescan and no schema change.
        if SOFTWARE_TAG not in names and is_software_photo(self):
            names.append(SOFTWARE_TAG)
        return names

    def synced_source(self) -> str:
        """Cloud id only if in a CONNECTED sync folder (1.7.0).

        A disconnected folder merely named OneDrive/Drive is a
        local copy: origin.classify decides from registry/env/
        process/placeholder evidence, never from the name alone."""
        if self.source in ("pc", "folder", "") or \
                self.source in SYNCED_SOURCE_IDS:
            provider = synced_source_for_path(self.path)
            if not provider:
                return ""
            from .origin import is_active_synced_path
            return provider if is_active_synced_path(self.path) else ""
        return ""

    def effective_source(self) -> str:
        """Source for display/filter/delete: a synced-folder copy is
        its cloud (OneDrive/...), not plain pc, even in an old index
        that stored it as pc/folder."""
        return self.synced_source() or self.source or "folder"

    def is_software(self) -> bool:
        return is_software_photo(self)


# ---------------------------------------------------------------- hashing
def sha256_file(path: Path, chunk=1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            data = f.read(chunk)
            if not data:
                break
            h.update(data)
    return h.hexdigest()


def image_info(path: Path):
    """(width, height, ahash, blur_score). All optional via Pillow."""
    try:
        from PIL import Image, ImageFilter
    except Exception:
        return 0, 0, "", -1.0
    try:
        with Image.open(path) as im:
            w, h = im.size
            gray = im.convert("L")
            # average hash 8x8
            small = gray.resize((8, 8))
            pixels = list(small.getdata())
            avg = sum(pixels) / len(pixels)
            bits = "".join("1" if p > avg else "0" for p in pixels)
            ahash = f"{int(bits, 2):016x}"
            # blur: variance of Laplacian approximation via edge filter
            edges = gray.resize((min(w, 256), max(1, int(h * min(w, 256) / max(w, 1)))))
            lap = edges.filter(ImageFilter.FIND_EDGES)
            # crop borders: FIND_EDGES creates strong border artifacts
            ew, eh = lap.size
            if ew > 8 and eh > 8:
                lap = lap.crop((4, 4, ew - 4, eh - 4))
            vals = list(lap.getdata())
            mean = sum(vals) / len(vals)
            var = sum((v - mean) ** 2 for v in vals) / len(vals)
            return w, h, ahash, round(var, 2)
    except Exception:
        return 0, 0, "", -1.0


def hamming_hex(a: str, b: str) -> int:
    if not a or not b or len(a) != len(b):
        return 999
    return bin(int(a, 16) ^ int(b, 16)).count("1")


# ---------------------------------------------------------------- scanning
def _norm_path(path) -> str:
    return os.path.normcase(os.path.abspath(str(path))).rstrip("\\/")


def _path_is_under(path, root) -> bool:
    p, r = _norm_path(path), _norm_path(root)
    return p == r or p.startswith(r + os.sep) or p.startswith(r + "/")


def new_scan_stats():
    return {"total": 0, "new": 0, "changed": 0, "unchanged": 0,
            "returned": 0, "missing": 0, "errors": 0,
            "changed_paths": [], "missing_paths": [], "seen_paths": []}


def _finish_stats(stats, existing, missing_candidates):
    stats["missing_paths"] = sorted(set(missing_candidates))
    stats["missing"] = len(stats["missing_paths"])
    stats["total"] = len(stats["seen_paths"])
    return stats


def _scan_one(p: Path, st, source, existing_norm, stats,
              remote_path="", cloud_id=""):
    """Reuse index memory when size+mtime are unchanged.

    Only new/changed files are hashed, measured and rule-tagged.
    Returns Photo or None on read error.
    """
    if is_cloud_placeholder(p, st):
        # Opening it would download it from the cloud. Metadata only.
        stats["placeholder_skipped"] = \
            stats.get("placeholder_skipped", 0) + 1
        return None
    stats["seen_paths"].append(str(p))
    # A synced folder (OneDrive/Drive/...) is an online backup copy:
    # store the cloud source, not plain pc/folder.
    if source in ("pc", "folder", ""):
        from .origin import is_active_synced_path
        if is_active_synced_path(p):
            source = synced_source_for_path(p) or source
    old = existing_norm.get(_norm_path(p))
    if old is not None and old.sha256 and old.size == st.st_size \
            and abs((old.mtime or 0) - st.st_mtime) < 0.01:
        was_missing = old.missing
        old.path = str(p)
        old.source = source
        old.missing = False
        old.last_seen = time.time()
        if remote_path:
            old.remote_path = remote_path
        if cloud_id:
            old.cloud_id = cloud_id
        stats["returned" if was_missing else "unchanged"] += 1
        return old
    photo = Photo(path=str(p), size=st.st_size, mtime=st.st_mtime,
                  source=source, remote_path=remote_path or
                  (old.remote_path if old else ""),
                  cloud_id=cloud_id or (old.cloud_id if old else ""),
                  people=list(old.people) if old else [],
                  missing=False, last_seen=time.time())
    try:
        photo.sha256 = sha256_file(p)
    except OSError:
        stats["errors"] += 1
        return None
    if p.suffix.lower() in IMAGE_EXTS:
        photo.width, photo.height, photo.ahash, photo.blur_score = image_info(p)
    photo.tags = rule_tags(photo)
    stats["changed" if old is not None else "new"] += 1
    stats["changed_paths"].append(photo.path)
    return photo


def scan_folder(root: Path, source="folder", include_videos=False,
                progress=None, on_found=None, on_total=None,
                existing=None, stats_out=None, complete=True, on_batch=None):
    """Incremental folder scan with index memory.

    The filesystem walk only reads names/sizes/mtimes. Files whose
    size+mtime match the index are reused with their hash/tags and
    are NOT hashed or tagged again. stats_out (optional dict) gets
    new/changed/unchanged/returned/missing/errors + changed_paths.
    Missing = previously indexed under this root, absent now; the
    caller marks them missing in the index (never deletes files).
    """
    root = Path(root)
    exts = IMAGE_EXTS | (VIDEO_EXTS if include_videos else set())
    skip_names = {".photo_sorter_trash", ".photo_sorter", "appdata",
                  "node_modules", ".git", "__pycache__", ".cache",
                  "$recycle.bin", "system volume information"}
    candidates = []  # (path, stat) from scandir: metadata only
    stats_holder = {}

    def walk(folder: Path):
        # Synced cloud folders are NEVER scanned locally: opening
        # their files downloads them. They are scanned only via
        # the cloud API with separate per-source approval.
        from .origin import is_active_synced_path
        if is_active_synced_path(folder):
            stats_holder["synced_skipped"] = \
                stats_holder.get("synced_skipped", 0) + 1
            stats_holder.setdefault("synced_folders_skipped", [])
            if str(folder) not in stats_holder["synced_folders_skipped"]:
                stats_holder["synced_folders_skipped"].append(str(folder))
            return
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if is_active_synced_path(entry.path):
                        stats_holder["synced_skipped"] = \
                            stats_holder.get("synced_skipped", 0) + 1
                        stats_holder.setdefault(
                            "synced_folders_skipped", [])
                        if entry.path not in stats_holder[
                                "synced_folders_skipped"]:
                            stats_holder["synced_folders_skipped"].append(
                                entry.path)
                    elif entry.name.lower() not in skip_names:
                        walk(Path(entry.path))
                elif Path(entry.name).suffix.lower() in exts:
                    candidates.append((Path(entry.path),
                                       entry.stat(follow_symlinks=False)))
                    if on_found and len(candidates) % 200 == 0:
                        on_found(len(candidates))
            except OSError:
                continue

    walk(root)
    if on_found:
        on_found(len(candidates))
    if on_total:
        on_total(len(candidates))
    existing = existing or {}
    existing_norm = {_norm_path(k): v for k, v in existing.items()}
    stats = new_scan_stats()
    photos = []
    batch = []
    for done, (p, st) in enumerate(candidates, 1):
        photo = _scan_one(p, st, source, existing_norm, stats)
        if photo is not None:
            photos.append(photo)
            batch.append(photo)
            if on_batch and len(batch) >= 500:
                on_batch(batch); batch = []
        if progress:
            progress(done, str(p))
    if on_batch and batch:
        on_batch(batch)
    missing = []
    if complete:
        seen = {_norm_path(p) for p in stats["seen_paths"]}
        for old in existing.values():
            if _norm_path(old.path) in seen or old.missing:
                continue
            if old.effective_source() in SYNCED_SOURCE_IDS:
                continue  # synced folders excluded locally: not missing
            if old.source not in (source, "folder", "pc"):
                continue
            if not _path_is_under(old.path, root):
                continue
            try:
                rel_parts = {part.lower() for part in
                             Path(old.path).relative_to(root).parts}
            except ValueError:
                rel_parts = set()
            if rel_parts & skip_names:
                continue
            missing.append(old.path)
    _finish_stats(stats, existing, missing)
    stats.update(stats_holder)
    if stats_out is not None:
        stats_out.update(stats)
    return photos


def scan_files(paths, source="folder", remote_map=None, cloud_map=None,
               progress=None, existing=None, stats_out=None,
               complete=True, on_batch=None):
    """Incrementally index an explicit list (phone/cloud mirror).

    Unchanged local mirror files (same size+mtime as index) keep
    hash/tags. When complete=True the list is authoritative for this
    source: indexed entries whose remote_path/cloud_id/path is no
    longer listed are reported missing (caller marks, never deletes).
    Pass complete=False for partial imports (Takeout, limited cloud).
    """
    existing = existing or {}
    existing_norm = {_norm_path(k): v for k, v in existing.items()}
    stats = new_scan_stats()
    photos = []
    batch = []
    usable = []
    for raw in paths:
        p = Path(raw)
        if p.suffix.lower() in IMAGE_EXTS:
            usable.append(p)
    for i, p in enumerate(usable, 1):
        try:
            st = p.stat()
        except OSError:
            stats["errors"] += 1
            if progress:
                progress(i, len(usable))
            continue
        photo = _scan_one(
            p, st, source, existing_norm, stats,
            remote_path=(remote_map or {}).get(str(p), ""),
            cloud_id=(cloud_map or {}).get(str(p), ""))
        if photo is not None:
            photos.append(photo)
            batch.append(photo)
            if on_batch and len(batch) >= 500:
                on_batch(batch); batch = []
        if progress:
            progress(i, len(usable))
    if on_batch and batch:
        on_batch(batch)
    missing = []
    if complete:
        seen_paths = {_norm_path(p) for p in stats["seen_paths"]}
        seen_remote = set((remote_map or {}).values())
        seen_cloud = set((cloud_map or {}).values())
        for old in existing.values():
            if old.source != source or old.missing:
                continue
            if seen_remote:
                if old.remote_path and old.remote_path not in seen_remote:
                    missing.append(old.path)
            elif seen_cloud:
                if old.cloud_id and old.cloud_id not in seen_cloud:
                    missing.append(old.path)
            elif _norm_path(old.path) not in seen_paths:
                missing.append(old.path)
    _finish_stats(stats, existing, missing)
    if stats_out is not None:
        stats_out.update(stats)
    return photos


def rule_tags(photo: Photo):
    """Fallback tagging without any model: path hints + blur + size."""
    tags = []
    low = photo.path.lower()
    for tag, hints in PATH_HINTS.items():
        if any(hint.lower() in low for hint in hints):
            tags.append({"tag": tag, "score": 0.6, "source": "path"})
    if 0 <= photo.blur_score < 60:
        tags.append({"tag": "מטושטשות", "score": 0.8, "source": "blur"})
    # phone screenshots are usually exact screen resolutions, PNG, no EXIF-ish ratio
    if photo.path.lower().endswith(".png") and photo.width in (720, 1080, 1170, 1242, 1440):
        if "צילומי מסך" not in [t["tag"] for t in tags]:
            tags.append({"tag": "צילומי מסך", "score": 0.5, "source": "size"})
    reason = software_reason(photo)
    if reason:
        tags.append({"tag": SOFTWARE_TAG, "score": 0.9,
                     "source": "path", "reason": reason})
    return tags


# ---------------------------------------------------------------- CLIP (optional, local)
class LocalClipTagger:
    """Zero-shot tagging with a LOCAL CLIP model, accuracy first.

    Presets (see models.py): max=ViT-bigG-14, large=ViT-H-14,
    balanced=ViT-L-14-336, small=ViT-B-32. "auto" tries max first and
    falls back to smaller models on load failure / OOM, then rules.
    GPU (CUDA/MPS) is used automatically. Weights are cached under
    ~/.photo_sorter/models and downloaded ONLY when allow_download=True
    (first run, explicit user approval). No image leaves the computer.
    """

    def __init__(self, preset="auto", threshold=0.22, allow_download=False,
                 device="auto", log=print):
        from .models import CACHE_DIR, CLIP_PRESETS, FALLBACK_CHAIN, cache_has_model, pick_device
        self.threshold = threshold
        self.available = False
        self.backend = None
        self.error = ""
        self.preset_used = ""
        self.device = pick_device(device)
        self._prompts = []
        for cat, prompts in CATEGORIES.items():
            for prompt in prompts:
                self._prompts.append((cat, prompt))
        if not allow_download and not cache_has_model():
            self.error = ("מודל לא במטמון המקומי ולא אושרה הורדה. "
                          "להרצה ראשונה הוסף --allow-download")
            log(self.error)
            return
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        chain = FALLBACK_CHAIN if preset == "auto" else [preset] + [
            p for p in FALLBACK_CHAIN if p != preset]
        for name in chain:
            model_name, pretrained, disk, note = CLIP_PRESETS[name]
            try:
                import open_clip
                import torch
                self._torch = torch
                log(f"טוען מודל מקומי {name}: {model_name}/{pretrained} ({disk}), מכשיר={self.device}")
                self.model, _, self.preprocess = open_clip.create_model_and_transforms(
                    model_name, pretrained=pretrained, cache_dir=str(CACHE_DIR))
                self.model = self.model.to(self.device)
                if self.device == "cuda":
                    self.model = self.model.half()
                self.model.eval()
                tokenizer = open_clip.get_tokenizer(model_name)
                with torch.no_grad():
                    text = tokenizer([p for _, p in self._prompts]).to(self.device)
                    self.text_features = self.model.encode_text(text)
                    self.text_features = self.text_features.float()
                    self.text_features /= self.text_features.norm(dim=-1, keepdim=True)
                self.available = True
                self.backend = "open_clip"
                self._model_name = model_name
                self.preset_used = name
                log(f"מודל פעיל: {name} על {self.device}")
                return
            except Exception as e:
                self.error += f" | {name}: {e}"
                log(f"מודל {name} נכשל ({e}), מנסה קטן יותר...")
                try:
                    import torch
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:
                    pass
        # transformers fallback (small, local cache / approved download)
        try:
            import torch
            from transformers import CLIPModel, CLIPProcessor
            from .models import CACHE_DIR as CD
            self._torch = torch
            name = "openai/clip-vit-large-patch14-336"
            self.model = CLIPModel.from_pretrained(
                name, cache_dir=str(CD), local_files_only=not allow_download).to(self.device)
            self.processor = CLIPProcessor.from_pretrained(
                name, cache_dir=str(CD), local_files_only=not allow_download)
            self.model.eval()
            self.available = True
            self.backend = "transformers"
            self.preset_used = "transformers-large"
        except Exception as e:
            self.error += f" | transformers: {e}"

    def embed(self, photo: Photo):
        """Image embedding (list of floats) for free-text semantic search."""
        if not self.available:
            return None
        try:
            from PIL import Image
            image = Image.open(photo.path).convert("RGB")
        except Exception:
            return None
        torch = self._torch
        with torch.no_grad():
            if self.backend == "open_clip":
                img = self.preprocess(image).unsqueeze(0).to(self.device)
                if self.device == "cuda":
                    img = img.half()
                feats = self.model.encode_image(img).float()
            else:
                inputs = self.processor(images=image, return_tensors="pt").to(self.device)
                feats = self.model.get_image_features(**inputs).float()
            feats /= feats.norm(dim=-1, keepdim=True)
            return feats[0].cpu().tolist()

    def embed_text(self, text: str):
        """Text embedding for a free query like 'blonde woman'."""
        if not self.available:
            return None
        torch = self._torch
        with torch.no_grad():
            if self.backend == "open_clip":
                import open_clip
                tokenizer = open_clip.get_tokenizer(
                    self.model.__class__.__name__ and
                    getattr(self, "_model_name", "ViT-B-32"))
                tokens = tokenizer([text]).to(self.device)
                feats = self.model.encode_text(tokens).float()
            else:
                inputs = self.processor(text=[text], return_tensors="pt",
                                        padding=True).to(self.device)
                feats = self.model.get_text_features(**inputs).float()
            feats /= feats.norm(dim=-1, keepdim=True)
            return feats[0].cpu().tolist()

    def tag(self, photo: Photo):
        if not self.available:
            return photo.tags
        try:
            from PIL import Image
            image = Image.open(photo.path).convert("RGB")
        except Exception:
            return photo.tags
        torch = self._torch
        scores = {}
        with torch.no_grad():
            if self.backend == "open_clip":
                img = self.preprocess(image).unsqueeze(0).to(self.device)
                if self.device == "cuda":
                    img = img.half()
                feats = self.model.encode_image(img).float()
                feats /= feats.norm(dim=-1, keepdim=True)
                sims = (feats @ self.text_features.T)[0].cpu().tolist()
            else:
                inputs = self.processor(
                    text=[p for _, p in self._prompts], images=image,
                    return_tensors="pt", padding=True).to(self.device)
                out = self.model(**inputs)
                sims = out.logits_per_image[0].softmax(dim=0).cpu().tolist()
                sims = [min(1.0, s * len(sims) / 4) for s in sims]
        for (cat, _), sim in zip(self._prompts, sims):
            if sim > scores.get(cat, 0):
                scores[cat] = sim
        tags = [t for t in photo.tags if t["source"] != "clip"]
        for cat, score in sorted(scores.items(), key=lambda kv: -kv[1]):
            if score >= self.threshold:
                tags.append({"tag": cat, "score": round(float(score), 3), "source": "clip"})
        photo.tags = tags
        return tags


# ---------------------------------------------------------------- index (sqlite)
class Index:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(db_path), timeout=60)
        # WAL (2.4.0): background workers write while the UI reads,
        # without locking each other out.
        for pragma in ("PRAGMA journal_mode=WAL",
                       "PRAGMA synchronous=NORMAL",
                       "PRAGMA busy_timeout=60000"):
            try:
                self.db.execute(pragma)
            except Exception:
                pass
        self.db.execute("""CREATE TABLE IF NOT EXISTS photos(
            path TEXT PRIMARY KEY, size INTEGER, mtime REAL, sha256 TEXT,
            ahash TEXT, width INTEGER, height INTEGER, blur REAL,
            tags TEXT, source TEXT)""")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(photos)")}
        for col, typ, default in (("remote_path", "TEXT", "''"),
                                  ("cloud_id", "TEXT", "''"),
                                  ("caption", "TEXT", "''"),
                                  ("people", "TEXT", "'[]'"),
                                  ("missing", "INTEGER", "0"),
                                  ("last_seen", "REAL", "0")):
            if col not in cols:
                self.db.execute(
                    f"ALTER TABLE photos ADD COLUMN {col} {typ} "
                    f"DEFAULT {default}")
        # normalize rows migrated by older builds ('' in numeric cols)
        self.db.execute("UPDATE photos SET missing=0 "
                        "WHERE missing IS NULL OR missing=''")
        self.db.execute("UPDATE photos SET last_seen=0 "
                        "WHERE last_seen IS NULL OR last_seen=''")
        self.db.execute("""CREATE TABLE IF NOT EXISTS embeddings(
            path TEXT PRIMARY KEY, vector TEXT)""")
        self.db.commit()

    def upsert_many(self, photos):
        # preserve caption/people/remote/cloud already stored if new scan lacks them
        existing = {}
        try:
            # Only the batch's paths (2.4.0), not the whole index
            # on every flush.
            paths = [p.path for p in photos]
            for i in range(0, len(paths), 500):
                part = paths[i:i + 500]
                q = ("SELECT path, remote_path, cloud_id, caption,"
                     " people FROM photos WHERE path IN (%s)"
                     % ",".join("?" * len(part)))
                for r in self.db.execute(q, part):
                    existing[r[0]] = r[1:]
        except Exception:
            pass
        rows = []
        for p in photos:
            old = existing.get(p.path, ("", "", "", ""))
            rows.append((p.path, p.size, p.mtime, p.sha256, p.ahash, p.width,
                         p.height, p.blur_score,
                         json.dumps(p.tags, ensure_ascii=False), p.source,
                         p.remote_path or old[0] or "", p.cloud_id or old[1] or "",
                         p.caption or old[2] or "",
                         json.dumps(p.people, ensure_ascii=False)
                         if p.people else (old[3] or "[]"),
                         1 if p.missing else 0,
                         p.last_seen or time.time()))
        self.db.executemany(
            "INSERT OR REPLACE INTO photos(path,size,mtime,sha256,ahash,"
            "width,height,blur,tags,source,remote_path,cloud_id,caption,"
            "people,missing,last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows)
        self.db.commit()

    def set_embedding(self, path, vector):
        self.db.execute("INSERT OR REPLACE INTO embeddings VALUES(?,?)",
                        (path, json.dumps(vector)))
        self.db.commit()

    def embeddings(self):
        return {r[0]: json.loads(r[1]) for r in
                self.db.execute("SELECT path, vector FROM embeddings")}

    def set_caption_people(self, path, caption=None, people=None):
        if caption is not None:
            self.db.execute("UPDATE photos SET caption=? WHERE path=?",
                            (caption, path))
        if people is not None:
            self.db.execute("UPDATE photos SET people=? WHERE path=?",
                            (json.dumps(people, ensure_ascii=False), path))
        self.db.commit()

    def all(self, include_missing=False):
        where = "" if include_missing else "WHERE COALESCE(missing,0)=0 "
        rows = self.db.execute(
            "SELECT path,size,mtime,sha256,ahash,width,height,blur,tags,source,"
            "remote_path,cloud_id,caption,people,missing,last_seen FROM photos "
            + where + "ORDER BY mtime DESC").fetchall()
        return [Photo(path=r[0], size=r[1], mtime=r[2], sha256=r[3], ahash=r[4],
                      width=r[5], height=r[6], blur_score=r[7],
                      tags=json.loads(r[8] or "[]"), source=r[9] or "folder",
                      remote_path=r[10] or "", cloud_id=r[11] or "",
                      caption=r[12] or "",
                      people=json.loads(r[13] or "[]"),
                      missing=bool(r[14]), last_seen=r[15] or 0.0)
                for r in rows]

    def existing_map(self):
        """Full index memory for incremental scans, incl. missing."""
        return {p.path: p for p in self.all(include_missing=True)}

    def mark_missing(self, paths):
        """Files that disappeared from their source: hide from the
        gallery but keep hash/tags/people, so if they come back the
        next scan restores them without re-hashing/re-tagging.
        Never deletes any file."""
        paths = [str(p) for p in (paths or [])]
        if paths:
            self.db.executemany(
                "UPDATE photos SET missing=1 WHERE path=?",
                [(p,) for p in paths])
            self.db.commit()
        return len(paths)

    def remove(self, paths):
        self.db.executemany("DELETE FROM photos WHERE path=?", [(p,) for p in paths])
        self.db.executemany("DELETE FROM embeddings WHERE path=?",
                            [(p,) for p in paths])
        self.db.commit()

    def count(self, include_missing=False):
        if include_missing:
            return self.db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        return self.db.execute(
            "SELECT COUNT(*) FROM photos WHERE COALESCE(missing,0)=0"
        ).fetchone()[0]


# ---------------------------------------------------------------- duplicates & recommendations
def duplicate_groups(photos, near_threshold=5):
    """Exact duplicates by sha256 + near duplicates by perceptual hash."""
    by_hash = {}
    for p in photos:
        if p.sha256:
            by_hash.setdefault(p.sha256, []).append(p)
    groups = [g for g in by_hash.values() if len(g) > 1]
    grouped = {p.path for g in groups for p in g}
    # near-duplicates (same scene, re-encoded / resized)
    # exclude trivial hashes (solid-color images all hash to 0 / all-ones)
    rest = [p for p in photos if p.path not in grouped and p.ahash
            and p.ahash not in ("0000000000000000", "ffffffffffffffff")]
    used = set()
    for i, a in enumerate(rest):
        if a.path in used:
            continue
        group = [a]
        for b in rest[i + 1:]:
            same_shape = (a.width and b.width and a.height and b.height and
                          abs((a.width / a.height) - (b.width / b.height)) < 0.05)
            if (b.path not in used and same_shape
                    and hamming_hex(a.ahash, b.ahash) <= near_threshold):
                group.append(b)
        if len(group) > 1:
            groups.append(group)
            used.update(p.path for p in group)
    return groups


def delete_recommendations(photos, screenshot_days=180, now=None):
    """Returns [{photo, reason, keep}] - suggestions only, user approves."""
    now = now or time.time()
    recs = []
    seen = set()
    for group in duplicate_groups(photos):
        # keep a personal copy over a software/project copy, then
        # the largest / highest-resolution one
        keep = max(group, key=lambda p: (not is_software_photo(p),
                                         p.width * p.height, p.size))
        for p in group:
            if p.path != keep.path and p.path not in seen:
                recs.append({"photo": p, "reason": f"כפולה של {keep.path}", "keep": keep.path})
                seen.add(p.path)
    for p in photos:
        if p.path in seen:
            continue
        names = p.tag_names()
        age_days = (now - p.mtime) / 86400 if p.mtime else 0
        if "מטושטשות" in names and 0 <= p.blur_score < 30:
            recs.append({"photo": p, "reason": f"מטושטשת מאוד (ציון {p.blur_score})", "keep": ""})
            seen.add(p.path)
        elif "צילומי מסך" in names and age_days > screenshot_days:
            recs.append({"photo": p, "reason": f"צילום מסך ישן ({int(age_days)} ימים)", "keep": ""})
            seen.add(p.path)
        elif p.size == 0:
            recs.append({"photo": p, "reason": "קובץ ריק / פגום", "keep": ""})
            seen.add(p.path)
    # Personal photos first; software/project images are handled
    # last and are never recommended just for being software.
    recs.sort(key=lambda r: is_software_photo(r["photo"]))
    return recs


# Hebrew free-text -> English concepts (captions/CLIP are English)
HE_SYNONYMS = {
    "בלונדינית": "blonde", "בלונדיני": "blonde", "שחורה": "black hair",
    "אדמונית": "redhead", "בחורה": "woman", "אישה": "woman", "גבר": "man",
    "ים": "sea beach", "חוף": "beach", "בריכה": "pool", "שמלה": "dress",
    "ביקיני": "bikini swimwear", "משקפיים": "glasses", "זקן": "beard",
    "חיוך": "smiling", "ילדים": "children", "כלב": "dog", "חתול": "cat",
    "עוגה": "cake", "אפייה": "baking", "מסעדה": "restaurant",
    "קפה": "coffee cafe", "יין": "wine", "בירה": "beer", "מסיבה": "party",
    "פסטיבל": "festival", "חתונה": "wedding", "שלג": "snow",
    "הרים": "mountains", "עיר": "city", "לילה": "night", "שקיעה": "sunset",
    "רכב": "car", "אופנוע": "motorcycle", "ספר": "book",
    "צנוע": "modest clothing", "לא צנוע": "swimwear revealing",
    "חיות": "חיות", "חיה": "חיות", "גוף": "גוף",
    "טקסט": "טקסט בתמונה", "אובייקטים": "אדם",
    "תוכנה": SOFTWARE_TAG, "פרויקטים": SOFTWARE_TAG,
    "פרויקט": SOFTWARE_TAG, "software": SOFTWARE_TAG,
}


def translate_query(query):
    """Hebrew free query -> English concept text for CLIP/caption search."""
    out = []
    for word in query.replace("+", " ").split():
        out.append(HE_SYNONYMS.get(word, word))
    return " ".join(out)


def search(photos, query, people_map=None, _free=False):
    """Free search: category, tag, person name, caption, filename.

    Examples: 'אני+בחורה', 'בחורה בלונדינית', 'טאטי',
    'תמונות שלי עם טאטי', 'blonde woman beach'.
    '+' or spaces between known terms mean AND; a person name matches
    photos the user tagged with that name.
    """
    q = query.strip()
    if not q:
        return photos
    if q in CATEGORIES and not _free:
        tagged = [p for p in photos if q in p.tag_names()]
        # also free-text matches (caption/people/path), e.g. a Takeout
        # caption "blonde woman" for the category בחורה בלונדינית
        rest = [p for p in photos if p not in tagged]
        return tagged + search(rest, q.replace("+", " "),
                               people_map=people_map, _free=True)
    # strip filler: "תמונות שלי עם X" / "photos with X"
    for prefix in ("תמונות שלי עם ", "תמונות עם ", "photos with ", "עם "):
        if q.startswith(prefix):
            q = q[len(prefix):].strip()
            break
    parts = [part.strip() for part in q.replace("+", " ").split() if part.strip()]
    people_map = people_map or {}
    out = []
    for p in photos:
        names = p.tag_names()
        people = list(p.people) + people_map.get(p.path, [])
        hay = (" ".join(names) + " " + " ".join(people) + " " +
               (p.caption or "") + " " + p.path.lower() + " " +
               (p.remote_path or "").lower())
        hay_low = hay.lower()
        ok = True
        for part in parts:
            if part in ("אני", "שלי", "me", "my"):
                continue
            english = HE_SYNONYMS.get(part, part).lower()
            if HE_SYNONYMS.get(part) == SOFTWARE_TAG:
                if SOFTWARE_TAG not in names:
                    ok = False
                    break
                continue
            if not (part in names or part in people or part.lower() in hay_low
                    or any(w in hay_low for w in english.split())):
                ok = False
                break
        if ok:
            out.append(p)
    return out


def semantic_search(photos, embeddings, query_vector, top=100, min_score=0.18):
    """Rank photos by CLIP text-image similarity for a free query."""
    scored = []
    for p in photos:
        vec = embeddings.get(p.path)
        if not vec or len(vec) != len(query_vector):
            continue
        score = sum(a * b for a, b in zip(vec, query_vector))
        if score >= min_score:
            scored.append((score, p))
    scored.sort(key=lambda x: -x[0])
    return [p for _, p in scored[:top]]


# ---------------------------------------------------------------- ADB
def adb_devices(adb="adb"):
    """([ready serials], clear Hebrew reason) for ALL phones.

    2.2.0: several phones at once, each its own adb:<serial>
    source. Only state "device" is ready; unauthorized/offline
    phones are reported with what to do (sources.phones_state),
    never silently hidden. Missing ADB must never crash or stop
    a scan (1.9.1)."""
    from .sources import ADB_MISSING_HE, phones_state
    try:
        state = phones_state(adb=adb)
    except Exception:
        return [], ADB_MISSING_HE
    if not state["adb"]["found"]:
        return [], ADB_MISSING_HE
    ready = [d["serial"] for d in state["devices"] if d["ready"]]
    if ready:
        return ready, ""
    waiting = [d for d in state["devices"] if not d["ready"]]
    if waiting:
        return [], " · ".join(
            f"{d['label']}: {d['state_label']} — {d['action']}"
            for d in waiting)
    return [], ""


def adb_pull(serial, remote_dirs, dest: Path, adb="adb"):
    """Pull phone photos into a local mirror folder. Returns (files, log)."""
    dest.mkdir(parents=True, exist_ok=True)
    log = []
    for remote in remote_dirs:
        target = dest / serial / remote.strip("/").replace("/", "_")
        target.mkdir(parents=True, exist_ok=True)
        from .sources import find_adb
        exe = find_adb(adb)
        if not exe:
            from .sources import ADB_MISSING_HE
            return [], [ADB_MISSING_HE]
        cmd = [exe, "-s", serial, "pull", "-a", remote, str(target)]
        try:
            r = run_hidden(cmd, capture_output=True, text=True, timeout=3600)
            log.append(f"{remote}: {(r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else 'ok'}")
        except Exception as e:
            log.append(f"{remote}: שגיאה {e}")
    files = [str(p) for p in dest.rglob("*") if p.is_file()]
    return files, log


def adb_delete(serial, remote_paths, adb="adb", approved=False):
    """Delete files ON THE PHONE. Only with approved=True."""
    if not approved:
        return ["לא נמחק: חסר אישור משתמש"]
    log = []
    for rp in remote_paths:
        # single-quote for the device shell; refuse quotes in path
        if "'" in rp:
            log.append(f"דולג (נתיב בעייתי): {rp}")
            continue
        from .sources import ADB_MISSING_HE, find_adb
        exe = find_adb(adb)
        if not exe:
            return [ADB_MISSING_HE]
        try:
            r = run_hidden([exe, "-s", serial, "shell", f"rm -f '{rp}'"],
                               capture_output=True, text=True, timeout=60)
        except Exception:
            return [ADB_MISSING_HE]
        log.append(f"טלפון {serial} · {rp}: {'נמחק' if r.returncode == 0 else r.stderr.strip()}")
    return log


# ---------------------------------------------------------------- safe delete
def delete_files(paths, trash_dir: Path, approved=False, permanent=False):
    """Move approved files to trash_dir with a manifest (undoable),
    or permanently delete if permanent=True. Requires approved=True."""
    if not approved:
        return {"deleted": [], "log": ["לא נמחק כלום: חסר אישור משתמש (--yes)"]}
    trash_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = trash_dir / "manifest.json"
    manifest = []
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = []
    deleted, log = [], []
    for raw in paths:
        p = Path(raw)
        if is_cloud_placeholder(p):
            # Moving/deleting a placeholder would download it.
            log.append(f"⚠️ לא נמחק (placeholder בענן, לא נפתח): {p} — "
                       "מחק דרך שירות הענן/API")
            continue
        if not p.exists():
            log.append(f"לא קיים: {raw}")
            continue
        if permanent:
            p.unlink()
            manifest.append({"original": str(p), "trashed": "", "when": time.time(),
                             "permanent": True})
            deleted.append(str(p))
            log.append(f"נמחק לצמיתות: {raw}")
        else:
            dest = trash_dir / f"{int(time.time()*1000)}_{p.name}"
            shutil.move(str(p), str(dest))
            manifest.append({"original": str(p), "trashed": str(dest),
                             "when": time.time(), "permanent": False})
            deleted.append(str(p))
            log.append(f"הועבר לפח מקומי: {raw} -> {dest}")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    return {"deleted": deleted, "log": log}


def restore_trash(trash_dir: Path):
    manifest_path = trash_dir / "manifest.json"
    if not manifest_path.exists():
        return ["אין מניפסט פח"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    log, remaining = [], []
    for item in manifest:
        if item.get("permanent") or not item.get("trashed"):
            continue
        src, dst = Path(item["trashed"]), Path(item["original"])
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            log.append(f"שוחזר: {dst}")
        else:
            remaining.append(item)
    manifest_path.write_text(json.dumps(remaining, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    return log or ["אין מה לשחזר"]


def empty_windows_recycle_bin():
    """Windows only. Called only after explicit user approval."""
    if os.name != "nt":
        return "פח Windows זמין רק ב-Windows"
    r = run_hidden(
        ["powershell", "-NoProfile", "-Command",
         "Clear-RecycleBin -Force -ErrorAction SilentlyContinue"],
        capture_output=True, text=True, timeout=120)
    return "פח המחזור של Windows רוקן" if r.returncode == 0 else r.stderr.strip()
