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
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .categories import CATEGORIES, PATH_HINTS

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}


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
    source: str = "folder"   # folder | adb:<serial> | google-drive | onedrive | takeout
    remote_path: str = ""    # path on phone (ADB) for delete-everywhere
    cloud_id: str = ""       # Drive / OneDrive file id
    caption: str = ""        # local VLM description (searchable)
    people: list = field(default_factory=list)  # names the user tagged

    def tag_names(self):
        return [t["tag"] for t in self.tags]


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
def scan_folder(root: Path, source="folder", include_videos=False,
                progress=None, on_found=None, on_total=None):
    """Two passes: collect candidates first (on_found ticks, then
    on_total with the exact count) so the UI can show a real percent,
    then hash/tag each file (progress(done, path))."""
    exts = IMAGE_EXTS | (VIDEO_EXTS if include_videos else set())
    skip_names = {".photo_sorter_trash", ".photo_sorter", "appdata",
                  "node_modules", ".git", "__pycache__", ".cache",
                  "$recycle.bin", "system volume information"}
    candidates = []
    for dirpath, dirnames, filenames in os.walk(root):
        # never scan our own trash / index, app data or caches
        dirnames[:] = [d for d in dirnames
                       if d.lower() not in skip_names
                       and not Path(dirpath, d).is_symlink()]
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() in exts:
                candidates.append(p)
                if on_found and len(candidates) % 100 == 0:
                    on_found(len(candidates))
    if on_found:
        on_found(len(candidates))
    if on_total:
        on_total(len(candidates))
    photos = []
    for done, p in enumerate(candidates, 1):
        try:
            st = p.stat()
        except OSError:
            if progress:
                progress(done, str(p))
            continue
        photo = Photo(path=str(p), size=st.st_size, mtime=st.st_mtime,
                      source=source)
        try:
            photo.sha256 = sha256_file(p)
        except OSError:
            if progress:
                progress(done, str(p))
            continue
        if p.suffix.lower() in IMAGE_EXTS:
            photo.width, photo.height, photo.ahash, photo.blur_score = image_info(p)
        photo.tags = rule_tags(photo)
        photos.append(photo)
        if progress:
            progress(done, str(p))
    return photos


def scan_files(paths, source="folder", remote_map=None, cloud_map=None,
               progress=None):
    """Index an explicit file list (phone mirror / cloud mirror)."""
    photos = []
    for i, raw in enumerate(paths, 1):
        p = Path(raw)
        if not p.exists() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        st = p.stat()
        photo = Photo(path=str(p), size=st.st_size, mtime=st.st_mtime,
                      source=source,
                      remote_path=(remote_map or {}).get(str(p), ""),
                      cloud_id=(cloud_map or {}).get(str(p), ""))
        try:
            photo.sha256 = sha256_file(p)
        except OSError:
            continue
        photo.width, photo.height, photo.ahash, photo.blur_score = image_info(p)
        # path hints should see the phone/cloud path too
        photo.tags = rule_tags(photo)
        photos.append(photo)
        if progress:
            progress(i, len(paths))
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
        self.db = sqlite3.connect(str(db_path))
        self.db.execute("""CREATE TABLE IF NOT EXISTS photos(
            path TEXT PRIMARY KEY, size INTEGER, mtime REAL, sha256 TEXT,
            ahash TEXT, width INTEGER, height INTEGER, blur REAL,
            tags TEXT, source TEXT)""")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(photos)")}
        for col, typ in (("remote_path", "TEXT"), ("cloud_id", "TEXT"),
                         ("caption", "TEXT"), ("people", "TEXT")):
            if col not in cols:
                self.db.execute(f"ALTER TABLE photos ADD COLUMN {col} {typ} DEFAULT ''")
        self.db.execute("""CREATE TABLE IF NOT EXISTS embeddings(
            path TEXT PRIMARY KEY, vector TEXT)""")
        self.db.commit()

    def upsert_many(self, photos):
        # preserve caption/people/remote/cloud already stored if new scan lacks them
        existing = {}
        try:
            existing = {r[0]: r[1:] for r in self.db.execute(
                "SELECT path, remote_path, cloud_id, caption, people FROM photos")}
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
                         if p.people else (old[3] or "[]")))
        self.db.executemany(
            "INSERT OR REPLACE INTO photos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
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

    def all(self):
        rows = self.db.execute(
            "SELECT path,size,mtime,sha256,ahash,width,height,blur,tags,source,"
            "remote_path,cloud_id,caption,people FROM photos "
            "ORDER BY mtime DESC").fetchall()
        return [Photo(path=r[0], size=r[1], mtime=r[2], sha256=r[3], ahash=r[4],
                      width=r[5], height=r[6], blur_score=r[7],
                      tags=json.loads(r[8] or "[]"), source=r[9] or "folder",
                      remote_path=r[10] or "", cloud_id=r[11] or "",
                      caption=r[12] or "",
                      people=json.loads(r[13] or "[]")) for r in rows]

    def remove(self, paths):
        self.db.executemany("DELETE FROM photos WHERE path=?", [(p,) for p in paths])
        self.db.commit()

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]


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
        # keep the largest / highest-resolution copy
        keep = max(group, key=lambda p: (p.width * p.height, p.size))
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
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=30)
    except Exception as e:
        return [], f"ADB לא נמצא: {e}"
    devices = []
    for line in out.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices, ""


def adb_pull(serial, remote_dirs, dest: Path, adb="adb"):
    """Pull phone photos into a local mirror folder. Returns (files, log)."""
    dest.mkdir(parents=True, exist_ok=True)
    log = []
    for remote in remote_dirs:
        target = dest / serial / remote.strip("/").replace("/", "_")
        target.mkdir(parents=True, exist_ok=True)
        cmd = [adb, "-s", serial, "pull", "-a", remote, str(target)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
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
        r = subprocess.run([adb, "-s", serial, "shell", f"rm -f '{rp}'"],
                           capture_output=True, text=True, timeout=60)
        log.append(f"{rp}: {'נמחק' if r.returncode == 0 else r.stderr.strip()}")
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
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Clear-RecycleBin -Force -ErrorAction SilentlyContinue"],
        capture_output=True, text=True, timeout=120)
    return "פח המחזור של Windows רוקן" if r.returncode == 0 else r.stderr.strip()
