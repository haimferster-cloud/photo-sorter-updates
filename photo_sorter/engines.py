"""Local tagging engines catalog: one-click install, local only.

Every engine here runs on this computer. No image ever leaves the
machine and no external AI service is called. Packages and model
weights download ONLY after the user explicitly approves the install
(install button + download confirmation in the UI / --yes in CLI),
into ~/.photo_sorter/models, then everything is offline.

Catalog: faces (InsightFace/ArcFace, SFace), body/pose, animals,
objects (YOLO11x; DETR noted as alternative), scene/subject
(CLIP / local VLM via Ollama), OCR, NSFW/modesty (local), and
quality/blur (built in). Tags land in photo.tags with
source="engine:<id>" so search finds them like any other tag.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
from .procutil import popen_hidden, run_hidden
import sys
import time
import urllib.request
from pathlib import Path

MODELS_DIR = Path.home() / ".photo_sorter" / "models"
YOLO_DIR = MODELS_DIR / "yolo"
# Official Ultralytics release assets (weights only, fetched once
# with explicit approval, then offline).
YOLO_WEIGHTS = {
    "yolo11x.pt":
        "https://github.com/ultralytics/assets/releases/download/"
        "v8.3.0/yolo11x.pt",
    "yolo11x-pose.pt":
        "https://github.com/ultralytics/assets/releases/download/"
        "v8.3.0/yolo11x-pose.pt",
}

# id -> catalog entry. packages are FIXED here, never user input.
CATALOG = [
    {"id": "faces-insightface", "icon": "👤",
     "name": "פנים — InsightFace / ArcFace",
     "desc": "הכי אמין לזיהוי ואשכול פנים ושמות. תן שם פעם אחת, "
             "השאר מתויגים לבד.",
     "packages": ["insightface", "onnxruntime"],
     "imports": ["insightface", "onnxruntime"],
     "model_size": "חבילת מודל ~300MB",
     "accuracy": "גבוהה מאוד", "default": True},
    {"id": "faces-sface", "icon": "🙂",
     "name": "פנים — SFace + YuNet (OpenCV)",
     "desc": "מנוע פנים קל וחזק, חלופה אם InsightFace לא מתקין.",
     "packages": ["opencv-python-headless"],
     "imports": ["cv2"],
     "model_size": "מודלים ~40MB",
     "accuracy": "גבוהה", "default": False},
    {"id": "body-pose", "icon": "🧍",
     "name": "גוף ותנוחה — YOLO Pose",
     "desc": "מזהה גוף מלא, תנוחה וכמה אנשים בתמונה.",
     "packages": ["ultralytics"],
     "imports": ["ultralytics"],
     "model_size": "מודל ~120MB",
     "accuracy": "גבוהה", "default": True},
    {"id": "animals", "icon": "🐾",
     "name": "חיות — YOLO",
     "desc": "כלב, חתול, סוס, ציפור ועוד חיות, לתיוג ולחיפוש.",
     "packages": ["ultralytics"],
     "imports": ["ultralytics"],
     "model_size": "אותו מודל YOLO ~110MB",
     "accuracy": "גבוהה", "default": True},
    {"id": "objects", "icon": "🧸",
     "name": "אובייקטים — YOLO11x",
     "desc": "רכב, אופניים, כיסא, בקבוק, טלפון ועוד 80 סוגי "
             "אובייקטים. חלופה: DETR (transformers).",
     "packages": ["ultralytics"],
     "imports": ["ultralytics"],
     "model_size": "מודל ~110MB",
     "accuracy": "גבוהה מאוד", "default": True},
    {"id": "scene-clip", "icon": "🧠",
     "name": "סצנה ונושא — CLIP מקומי כבד",
     "desc": "בחורה בלונדינית, אישה+ים, פסטיבל, צנוע/לא צנוע "
             "ועוד, וחיפוש חופשי סמנטי. דיוק לפני גודל.",
     "packages": ["open-clip-torch"],
     "imports": ["open_clip", "torch"],
     "model_size": "מודל ~600MB עד ~20GB לפי גודל",
     "accuracy": "גבוהה מאוד", "default": True},
    {"id": "scene-vlm", "icon": "👁️",
     "name": "תיאור חכם — VLM מקומי (Ollama)",
     "desc": "כותב תיאור חיפושי לכל תמונה. דורש התקנת Ollama "
             "נפרדת ומשיכת מודל (למשל qwen2.5vl:32b).",
     "packages": [], "imports": [],
     "model_size": "מודל ~6GB עד ~70GB לפי גודל",
     "accuracy": "הכי גבוהה", "default": False,
     "external_app": "Ollama (ollama.com), ואז: ollama pull qwen2.5vl:32b"},
    {"id": "ocr", "icon": "🔤",
     "name": "טקסט בתמונה — OCR מקומי",
     "desc": "קורא טקסט ממסמכים, שלטים וצילומי מסך, לחיפוש.",
     "packages": ["rapidocr-onnxruntime"],
     "imports": ["rapidocr_onnxruntime"],
     "model_size": "מודלים כלולים בחבילה (~50MB)",
     "accuracy": "גבוהה", "default": True},
    {"id": "nsfw", "icon": "🛡️",
     "name": "צניעות / NSFW — מקומי",
     "desc": "הצעת תיוג צנוע/לא צנוע מקומית בלבד. תמיד לבדיקה "
             "שלך, אף פעם לא ודאות.",
     "packages": ["nudenet"],
     "imports": ["nudenet"],
     "model_size": "מודל כלול/יורד פעם אחת (~100MB)",
     "accuracy": "בינונית-גבוהה, הצעה בלבד", "default": False},
    {"id": "quality", "icon": "✨",
     "name": "איכות ומטושטשות — מובנה",
     "desc": "חדות, חשוך/בהיר מדי, רזולוציה. בלי הורדה, "
             "רץ תמיד.",
     "packages": [], "imports": ["PIL"],
     "model_size": "בלי מודל", "accuracy": "גבוהה",
     "default": True, "builtin": True},
]
BY_ID = {e["id"]: e for e in CATALOG}

# COCO label -> Hebrew tag (objects / animals / body)
COCO_HE = {
    "person": "אדם", "bicycle": "אופניים", "car": "רכב",
    "motorcycle": "אופנוע", "airplane": "מטוס", "bus": "אוטובוס",
    "train": "רכבת", "boat": "סירה", "traffic light": "רמזור",
    "bench": "ספסל", "bird": "ציפור", "cat": "חתול", "dog": "כלב",
    "horse": "סוס", "sheep": "כבש", "cow": "פרה",
    "elephant": "פיל", "bear": "דוב", "zebra": "זברה",
    "giraffe": "ג'ירפה", "backpack": "תיק גב", "umbrella": "מטרייה",
    "handbag": "תיק", "tie": "עניבה", "suitcase": "מזוודה",
    "frisbee": "פריסבי", "skis": "מגלשיים", "snowboard": "סנובורד",
    "sports ball": "כדור", "kite": "עפיפון", "baseball bat": "מחבט",
    "skateboard": "סקייטבורד", "surfboard": "גלשן",
    "tennis racket": "מחבט טניס", "bottle": "בקבוק",
    "wine glass": "כוס יין", "cup": "כוס", "fork": "מזלג",
    "knife": "סכין", "spoon": "כף", "bowl": "קערה",
    "banana": "בננה", "apple": "תפוח", "sandwich": "כריך",
    "orange": "תפוז", "broccoli": "ברוקולי", "carrot": "גזר",
    "hot dog": "נקניקייה", "pizza": "פיצה", "donut": "סופגנייה",
    "cake": "עוגה", "chair": "כיסא", "couch": "ספה",
    "potted plant": "עציץ", "bed": "מיטה", "dining table": "שולחן",
    "toilet": "שירותים", "tv": "טלוויזיה", "laptop": "מחשב נייד",
    "mouse": "עכבר מחשב", "remote": "שלט", "keyboard": "מקלדת",
    "cell phone": "טלפון", "microwave": "מיקרוגל", "oven": "תנור",
    "toaster": "טוסטר", "sink": "כיור", "refrigerator": "מקרר",
    "book": "ספר", "clock": "שעון", "vase": "אגרטל",
    "scissors": "מספריים", "teddy bear": "דובי",
    "hair drier": "מייבש שיער", "toothbrush": "מברשת שיניים",
}
ANIMALS = {"bird", "cat", "dog", "horse", "sheep", "cow",
           "elephant", "bear", "zebra", "giraffe"}


def _installed(entry):
    if entry.get("builtin"):
        return True
    if not entry["imports"]:
        return False
    return all(importlib.util.find_spec(m) is not None
               for m in entry["imports"])


def _model_cached(entry):
    eid = entry["id"]
    try:
        if eid == "faces-insightface":
            return (MODELS_DIR / "insightface" / "models"
                    / "buffalo_l").exists()
        if eid == "faces-sface":
            d = MODELS_DIR / "opencv-zoo"
            return d.exists() and any(d.glob("*.onnx"))
        if eid in ("body-pose",):
            return (YOLO_DIR / "yolo11x-pose.pt").exists()
        if eid in ("animals", "objects"):
            return (YOLO_DIR / "yolo11x.pt").exists()
        if eid == "scene-clip":
            return MODELS_DIR.exists() and any(
                p for p in MODELS_DIR.rglob("*") if p.is_file()
                and "yolo" not in str(p) and "insightface" not in str(p)
                and "opencv-zoo" not in str(p))
        if eid in ("ocr", "nsfw", "quality"):
            return _installed(entry)
    except Exception:
        pass
    return False


def catalog_state(enabled=None):
    enabled = enabled or {}
    out = []
    for e in CATALOG:
        out.append({
            **{k: e[k] for k in ("id", "icon", "name", "desc",
                                 "packages", "model_size",
                                 "accuracy")},
            "external_app": e.get("external_app", ""),
            "builtin": bool(e.get("builtin")),
            "installed": _installed(e),
            "model_cached": _model_cached(e),
            "enabled": bool(enabled.get(e["id"], e["default"])),
        })
    return out


def default_enabled():
    return {e["id"]: bool(e["default"]) for e in CATALOG}


def _download(url, dest: Path, log):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 1_000_000:
        return
    log(f"מוריד מודל מקומי {dest.name} (פעם אחת, באישורך)...")
    tmp = dest.with_suffix(dest.suffix + ".part")
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(dest)


def install_engine(engine_id, log=print, allow_download=True):
    """One-click install: pip packages from the fixed catalog only,
    then (with approval) first-run model download. No manual
    commands for the user."""
    entry = BY_ID.get(engine_id)
    if not entry:
        raise ValueError(f"מנוע לא מוכר: {engine_id}")
    if entry.get("external_app"):
        return {"ok": False, "engine": engine_id,
                "message": "המנוע הזה הוא אפליקציה נפרדת: "
                           + entry["external_app"]}
    if entry["packages"]:
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade",
               *entry["packages"]]
        log("מתקין: " + " ".join(entry["packages"]) + " ...")
        proc = popen_hidden(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace")
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log(line[-300:])
        if proc.wait() != 0:
            raise RuntimeError(
                f"ההתקנה נכשלה ({entry['name']}). בדוק חיבור "
                "אינטרנט ונסה שוב, או התקן מנוע אחר מהקטלוג.")
        importlib.invalidate_caches()
    if allow_download:
        warm_engine(engine_id, log=log)
    state = [e for e in catalog_state() if e["id"] == engine_id][0]
    return {"ok": True, "engine": engine_id, "state": state,
            "message": f"המנוע {entry['name']} מוכן מקומית."}


def warm_engine(engine_id, log=print):
    """Download/cache the model once (approved), verify it loads."""
    if engine_id == "faces-insightface":
        from .faces import FaceEngine
        eng = FaceEngine(allow_download=True, log=log,
                         prefer="insightface")
        if not eng.available:
            raise RuntimeError("InsightFace הותקן אבל המודל לא נטען")
    elif engine_id == "faces-sface":
        from .faces import FaceEngine
        eng = FaceEngine(allow_download=True, log=log, prefer="sface")
        if not eng.available:
            raise RuntimeError("SFace הותקן אבל המודל לא נטען")
    elif engine_id in ("animals", "objects"):
        _download(YOLO_WEIGHTS["yolo11x.pt"],
                  YOLO_DIR / "yolo11x.pt", log)
    elif engine_id == "body-pose":
        _download(YOLO_WEIGHTS["yolo11x-pose.pt"],
                  YOLO_DIR / "yolo11x-pose.pt", log)
    elif engine_id == "ocr":
        from rapidocr_onnxruntime import RapidOCR
        RapidOCR()
    elif engine_id == "nsfw":
        from nudenet import NudeDetector
        NudeDetector()
    elif engine_id == "scene-clip":
        log("CLIP יורד בהרצת התיוג הראשונה לפי הגודל שנבחר "
            "(אישור הורדה בסריקה).")
    log("המודל מוכן במטמון המקומי, מעכשיו אופליין.")


class EngineDone:
    """Per-engine incremental memory: unchanged photo = skip."""

    def __init__(self, db_path):
        self.db = sqlite3.connect(str(db_path), timeout=30)
        self.db.execute("""CREATE TABLE IF NOT EXISTS engine_done(
            path TEXT, engine TEXT, size INTEGER, mtime REAL,
            updated REAL, PRIMARY KEY(path, engine))""")
        self.db.commit()

    def is_done(self, path, engine, size, mtime):
        row = self.db.execute(
            "SELECT size, mtime FROM engine_done"
            " WHERE path=? AND engine=?",
            (str(path), engine)).fetchone()
        return bool(row) and row[0] == size and \
            abs((row[1] or 0) - (mtime or 0)) < 0.01

    def mark(self, path, engine, size, mtime):
        self.mark_many([(path, engine, size, mtime)])

    def mark_many(self, marks):
        """One transaction for a whole batch (2.4.0). The old
        commit-per-engine-per-photo was a major slowdown."""
        if not marks:
            return
        now = time.time()
        self.db.executemany(
            "INSERT OR REPLACE INTO engine_done VALUES(?,?,?,?,?)",
            [(str(p), e, int(sz or 0), float(mt or 0), now)
             for p, e, sz, mt in marks])
        self.db.commit()


class EngineTagger:
    """Run enabled local engines over a photo, merge tags.

    Faces/CLIP/VLM keep their existing dedicated paths in the
    pipeline; this covers body, animals, objects, OCR, NSFW and
    quality. Every engine is optional: missing package/model =
    skipped with a log line, never a crash, never a download
    without approval.
    """

    def __init__(self, enabled_ids, allow_download=False, log=print):
        self.enabled = [i for i in enabled_ids if i in BY_ID]
        self.allow_download = allow_download
        self.log = log
        self._yolo = self._pose = self._ocr = self._nsfw = None
        self._failed = set()
        self._device = None

    def device(self):
        """'cuda:0' when a real GPU + torch CUDA exist, else 'cpu'.
        Cached; importing torch only happens on first inference."""
        if self._device is None:
            self._device = "cpu"
            try:
                import torch
                if torch.cuda.is_available():
                    self._device = "cuda:0"
                    try:
                        torch.backends.cudnn.benchmark = True
                    except Exception:
                        pass
            except Exception:
                pass
        return self._device

    def device_label(self):
        return "GPU (CUDA)" if self.device().startswith("cuda") \
            else "CPU"

    # -- lazy loaders -------------------------------------------------
    def _load_yolo(self, pose=False):
        attr = "_pose" if pose else "_yolo"
        if getattr(self, attr) is not None:
            return getattr(self, attr)
        fname = "yolo11x-pose.pt" if pose else "yolo11x.pt"
        dest = YOLO_DIR / fname
        if not dest.exists():
            if not self.allow_download:
                raise RuntimeError("מודל YOLO לא במטמון ולא אושרה הורדה")
            _download(YOLO_WEIGHTS[fname], dest, self.log)
        from ultralytics import YOLO
        model = YOLO(str(dest))
        setattr(self, attr, model)
        return model

    # -- per-engine inference ----------------------------------------
    def _predict(self, model, paths):
        """Batched inference (2.4.0): one call for many photos,
        GPU half-precision when CUDA exists, fixed imgsz so a
        50MP photo costs like a normal one."""
        kwargs = dict(verbose=False, conf=0.35, imgsz=640,
                      device=self.device())
        if self.device().startswith("cuda"):
            kwargs["half"] = True
        return model.predict(list(paths), **kwargs)

    def _yolo_tags(self, photo, want):
        model = self._load_yolo(pose=False)
        return self._yolo_result_tags(
            list(self._predict(model, [photo.path]))[0], want)

    def _yolo_result_tags(self, result, want):
        tags, people = [], 0
        for result in [result]:
            names = result.names or {}
            for box in result.boxes or []:
                label = names.get(int(box.cls[0]), "")
                score = round(float(box.conf[0]), 3)
                if label == "person":
                    people += 1
                if want == "animals" and label not in ANIMALS:
                    continue
                if want == "objects" and label in ANIMALS:
                    continue
                he = COCO_HE.get(label, label)
                tags.append({"tag": he, "score": score,
                             "source": f"engine:{want}"})
                if want == "animals":
                    tags.append({"tag": "חיות", "score": score,
                                 "source": "engine:animals"})
        if want == "objects" and people:
            tags.append({"tag": "אדם", "score": 0.9,
                         "source": "engine:objects"})
            if people >= 2:
                tags.append({"tag": "כמה אנשים", "score": 0.9,
                             "source": "engine:objects"})
        return tags

    def _pose_tags(self, photo):
        model = self._load_yolo(pose=True)
        return self._pose_result_tags(
            list(self._predict(model, [photo.path]))[0])

    def _pose_result_tags(self, result):
        tags = []
        for result in [result]:
            kpts = getattr(result, "keypoints", None)
            if kpts is None or kpts.conf is None:
                continue
            for person in kpts.conf:
                visible = [float(c) for c in person if float(c) > 0.5]
                if len(visible) >= 8:
                    tags.append({"tag": "גוף מלא",
                                 "score": round(sum(visible)
                                                / len(visible), 3),
                                 "source": "engine:body-pose"})
                    tags.append({"tag": "תנוחת גוף", "score": 0.8,
                                 "source": "engine:body-pose"})
                elif visible:
                    tags.append({"tag": "גוף", "score": 0.7,
                                 "source": "engine:body-pose"})
        return tags

    def _ocr_tags(self, photo):
        if self._ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            self._ocr = RapidOCR()
        result, _ = self._ocr(photo.path)
        texts = [r[1].strip() for r in (result or [])
                 if r and len(r) > 1 and r[1].strip()]
        if not texts:
            return [], ""
        return ([{"tag": "טקסט בתמונה", "score": 0.85,
                  "source": "engine:ocr"}],
                " ".join(texts)[:2000])

    def _nsfw_tags(self, photo):
        if self._nsfw is None:
            from nudenet import NudeDetector
            self._nsfw = NudeDetector()
        exposed = 0.0
        for det in self._nsfw.detect(photo.path) or []:
            label = str(det.get("class", "")).upper()
            if "EXPOSED" in label:
                exposed = max(exposed, float(det.get("score", 0)))
        if exposed >= 0.5:
            return [{"tag": "לא צנוע", "score": round(exposed, 3),
                     "source": "engine:nsfw"}]
        return []

    def _quality_tags(self, photo):
        tags = []
        if 0 <= photo.blur_score < 60:
            tags.append({"tag": "מטושטשות", "score": 0.8,
                         "source": "engine:quality"})
        elif photo.blur_score >= 300:
            tags.append({"tag": "חדה", "score": 0.8,
                         "source": "engine:quality"})
        try:
            from PIL import Image
            with Image.open(photo.path) as im:
                gray = im.convert("L").resize((64, 64))
                vals = list(gray.getdata())
            mean = sum(vals) / max(1, len(vals))
            if mean < 45:
                tags.append({"tag": "חשוכה", "score": 0.8,
                             "source": "engine:quality"})
            elif mean > 215:
                tags.append({"tag": "בהירה מדי", "score": 0.8,
                             "source": "engine:quality"})
        except Exception:
            pass
        if photo.width and photo.height and \
                photo.width * photo.height >= 8_000_000:
            tags.append({"tag": "איכות גבוהה", "score": 0.8,
                         "source": "engine:quality"})
        return tags

    def tag(self, photo):
        """Merge enabled-engine tags into photo; returns new tags."""
        handlers = {
            "animals": lambda: (self._yolo_tags(photo, "animals"), ""),
            "objects": lambda: (self._yolo_tags(photo, "objects"), ""),
            "body-pose": lambda: (self._pose_tags(photo), ""),
            "ocr": lambda: self._ocr_tags(photo),
            "nsfw": lambda: (self._nsfw_tags(photo), ""),
            "quality": lambda: (self._quality_tags(photo), ""),
        }
        added = []
        for eid in self.enabled:
            if eid not in handlers or eid in self._failed:
                continue
            try:
                tags, caption = handlers[eid]()
            except Exception as e:
                self._failed.add(eid)
                self.log(f"מנוע {BY_ID[eid]['name']} מדולג: {e}")
                continue
            added.extend(self._merge(photo, eid, tags, caption))
        return added

    @staticmethod
    def _merge(photo, eid, tags, caption=""):
        photo.tags = [t for t in photo.tags
                      if t.get("source") != f"engine:{eid}"]
        best = {}
        for t in tags:
            if t["score"] > best.get(t["tag"], {}).get("score", -1):
                best[t["tag"]] = t
        photo.tags.extend(best.values())
        if caption and caption not in (photo.caption or ""):
            photo.caption = ((photo.caption + " ")
                             if photo.caption else "") + caption
        return list(best.values())

    def tag_batch(self, photos, todo_map=None, dry_run=False):
        """Fast batched tagging (2.4.0).

        - ONE YOLO pass serves animals+objects (was: two full
          passes per photo). Batched predict, imgsz=640, GPU half.
        - Pose batched too. Quality in a thread pool.
        - OCR/NSFW (heavy) run per photo but only in the heavy
          pass / when requested.
        todo_map: path -> engines wanted for that photo (memory
        subsets). Returns count of photos that got new tags.
        dry_run: measure only, merge into copies' tags is skipped
        by caller discarding; here we still compute inference.
        """
        from concurrent.futures import ThreadPoolExecutor
        todo_map = todo_map or {p.path: list(self.enabled)
                                for p in photos}
        wanted = {e for t in todo_map.values() for e in t}
        tagged_paths = set()

        def want(photo, eid):
            return eid in todo_map.get(photo.path, []) \
                and eid not in self._failed

        # quality: cheap, parallel
        if "quality" in wanted and "quality" not in self._failed:
            qs = [p for p in photos if want(p, "quality")]
            try:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    for photo, tags in zip(
                            qs, ex.map(self._quality_tags, qs)):
                        if self._merge(photo, "quality", tags):
                            tagged_paths.add(photo.path)
            except Exception as e:
                self._failed.add("quality")
                self.log(f"מנוע איכות מדולג: {e}")
        # YOLO detect: one pass for animals + objects
        if wanted & {"animals", "objects"}:
            subset = [p for p in photos
                      if want(p, "animals") or want(p, "objects")]
            if subset:
                try:
                    model = self._load_yolo(pose=False)
                    results = list(self._predict(
                        model, [p.path for p in subset]))
                    for photo, result in zip(subset, results):
                        for eid in ("animals", "objects"):
                            if want(photo, eid):
                                tags = self._yolo_result_tags(
                                    result, eid)
                                if self._merge(photo, eid, tags):
                                    tagged_paths.add(photo.path)
                except Exception as e:
                    self._failed |= {"animals", "objects"}
                    self.log(f"מנוע YOLO מדולג: {e}")
        # pose: batched
        if "body-pose" in wanted:
            subset = [p for p in photos if want(p, "body-pose")]
            if subset:
                try:
                    model = self._load_yolo(pose=True)
                    results = list(self._predict(
                        model, [p.path for p in subset]))
                    for photo, result in zip(subset, results):
                        tags = self._pose_result_tags(result)
                        if self._merge(photo, "body-pose", tags):
                            tagged_paths.add(photo.path)
                except Exception as e:
                    self._failed.add("body-pose")
                    self.log(f"מנוע גוף מדולג: {e}")
        # heavy: OCR / NSFW
        for eid, fn in (("ocr", self._ocr_tags),
                        ("nsfw", self._nsfw_tags)):
            if eid not in wanted or eid in self._failed:
                continue
            for photo in photos:
                if not want(photo, eid):
                    continue
                try:
                    tags, caption = fn(photo)
                except Exception as e:
                    self._failed.add(eid)
                    self.log(f"מנוע {BY_ID[eid]['name']} מדולג: {e}")
                    break
                if self._merge(photo, eid, tags, caption):
                    tagged_paths.add(photo.path)
        return len(tagged_paths)
