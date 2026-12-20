"""Reliable local face tagging: detect + embed + cluster + name once.

Backends, best first, ALL local (no external AI, no image leaves
the computer):
  1. InsightFace (ArcFace, buffalo_l) - most reliable. Needs
     `pip install insightface onnxruntime`; model pack (~300MB)
     downloads ONLY with explicit approval, into
     ~/.photo_sorter/models/insightface, then fully offline.
  2. OpenCV SFace + YuNet - strong, light. Needs
     `pip install opencv-python-headless`; two ONNX files (~40MB)
     from the official OpenCV Zoo, ONLY with explicit approval,
     cached in ~/.photo_sorter/models/opencv-zoo.
  3. OpenCV Haar + crop descriptor - fallback, lower confidence,
     clearly labelled. Clusters stay unnamed until the user names
     them; nothing is ever guessed from the internet.

Embeddings are stored per face; clusters keep a centroid. Naming a
cluster once tags every photo in it, and future faces matching a
named cluster above a strict threshold are auto-tagged with that
name (the user can always untag). Thresholds are backend-specific
cosine similarities (ArcFace ~0.45 assign / 0.55 auto-name; SFace
official 0.363 assign / 0.45 auto-name; Haar 0.55 / never auto).
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
import urllib.request
from pathlib import Path

MODELS_DIR = Path.home() / ".photo_sorter" / "models"
SFACE_DIR = MODELS_DIR / "opencv-zoo"
# Official OpenCV Zoo model files (github.com/opencv/opencv_zoo).
SFACE_FILES = {
    "face_detection_yunet_2023mar.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
THRESHOLDS = {  # backend -> (assign to cluster, auto-name)
    "insightface": (0.45, 0.55),
    "sface": (0.363, 0.45),
    "haar": (0.55, 2.0),          # never auto-name from Haar
}


def _norm(vec):
    n = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / n for v in vec]


def _cosine(a, b):
    if len(a) != len(b):
        return -1.0
    return sum(x * y for x, y in zip(a, b))


class FaceEngine:
    """Detect faces + embeddings with the best local backend."""

    def __init__(self, allow_download=False, log=print,
                 prefer="auto"):
        self.log = log
        self.backend = ""
        self.error = ""
        self._app = None          # insightface
        self._detector = None     # cv2 YuNet / Haar
        self._recognizer = None   # cv2 SFace
        order = ["insightface", "sface", "haar"] if prefer == "auto" \
            else [prefer]
        for name in order:
            try:
                getattr(self, f"_init_{name}")(allow_download)
                self.backend = name
                log(f"מנוע פנים מקומי פעיל: {name}")
                return
            except Exception as e:
                self.error += f" | {name}: {e}"
                log(f"מנוע פנים {name} לא זמין ({e})")
        log("אין מנוע פנים. להתקנה אמינה: pip install insightface "
            "onnxruntime  (או opencv-python-headless ל-SFace)")

    @property
    def available(self):
        return bool(self.backend)

    # -- backends ----------------------------------------------------
    def _init_insightface(self, allow_download):
        from insightface.app import FaceAnalysis
        root = MODELS_DIR / "insightface"
        pack = root / "models" / "buffalo_l"
        if not pack.exists() and not allow_download:
            raise RuntimeError(
                "מודל InsightFace לא במטמון ולא אושרה הורדה "
                "(--allow-download בהרצה ראשונה)")
        root.mkdir(parents=True, exist_ok=True)
        providers = ["CPUExecutionProvider"]
        try:
            import onnxruntime as ort
            if "CUDAExecutionProvider" in ort.get_available_providers():
                providers = ["CUDAExecutionProvider",
                              "CPUExecutionProvider"]
        except Exception:
            pass
        self._app = FaceAnalysis(name="buffalo_l", root=str(root),
                                 providers=providers)
        ctx = 0 if providers[0].startswith("CUDA") else -1
        self._app.prepare(ctx_id=ctx, det_size=(640, 640))

    def _init_sface(self, allow_download):
        import cv2
        if not hasattr(cv2, "FaceRecognizerSF"):
            raise RuntimeError("OpenCV ישן מדי ל-SFace")
        SFACE_DIR.mkdir(parents=True, exist_ok=True)
        for fname, url in SFACE_FILES.items():
            dest = SFACE_DIR / fname
            if dest.exists() and dest.stat().st_size > 100_000:
                continue
            if not allow_download:
                raise RuntimeError(
                    "מודלי SFace/YuNet לא במטמון ולא אושרה הורדה "
                    "(--allow-download בהרצה ראשונה)")
            self.log(f"מוריד מודל מקומי {fname} (פעם אחת, באישורך)...")
            tmp = dest.with_suffix(".part")
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(dest)
        self._detector = cv2.FaceDetectorYN.create(
            str(SFACE_DIR / "face_detection_yunet_2023mar.onnx"),
            "", (320, 320), 0.85, 0.3, 5000)
        self._recognizer = cv2.FaceRecognizerSF.create(
            str(SFACE_DIR / "face_recognition_sface_2021dec.onnx"), "")

    def _init_haar(self, allow_download):
        import cv2
        path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        detector = cv2.CascadeClassifier(path)
        if detector.empty():
            raise RuntimeError("קובץ Haar לא נמצא")
        self._detector = detector

    # -- inference ---------------------------------------------------
    def faces_in(self, path):
        """[{bbox:[x,y,w,h], embedding:[...], quality:float}]"""
        if not self.available:
            return []
        try:
            if self.backend == "insightface":
                return self._faces_insightface(path)
            if self.backend == "sface":
                return self._faces_sface(path)
            return self._faces_haar(path)
        except Exception:
            return []

    def _faces_insightface(self, path):
        import cv2
        img = cv2.imread(str(path))
        if img is None:
            return []
        out = []
        for face in self._app.get(img):
            x1, y1, x2, y2 = [float(v) for v in face.bbox]
            emb = getattr(face, "normed_embedding", None)
            if emb is None:
                continue
            out.append({"bbox": [x1, y1, x2 - x1, y2 - y1],
                        "embedding": _norm([float(v) for v in emb]),
                        "quality": float(getattr(face, "det_score", 0.9))})
        return out

    def _faces_sface(self, path):
        import cv2
        img = cv2.imread(str(path))
        if img is None:
            return []
        h, w = img.shape[:2]
        self._detector.setInputSize((w, h))
        _ok, found = self._detector.detect(img)
        out = []
        if found is None:
            return out
        for row in found:
            aligned = self._recognizer.alignCrop(img, row)
            feat = self._recognizer.feature(aligned)
            emb = _norm([float(v) for v in feat.flatten()])
            out.append({"bbox": [float(row[0]), float(row[1]),
                                 float(row[2]), float(row[3])],
                        "embedding": emb,
                        "quality": float(row[-1])})
        return out

    def _faces_haar(self, path):
        import cv2
        img = cv2.imread(str(path))
        if img is None:
            return []
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        scale = 800 / max(gray.shape) if max(gray.shape) > 800 else 1.0
        small = cv2.resize(gray, None, fx=scale, fy=scale) \
            if scale < 1 else gray
        found = self._detector.detectMultiScale(
            small, 1.1, 5, minSize=(40, 40))
        out = []
        for (x, y, w, h) in found:
            crop = cv2.resize(small[y:y + h, x:x + w], (16, 16))
            desc = (crop.astype("float32") / 255.0).flatten()
            desc = desc - desc.mean()
            out.append({"bbox": [x / scale, y / scale,
                                 w / scale, h / scale],
                        "embedding": _norm([float(v) for v in desc]),
                        "quality": 0.5})
        return out


class FaceClusters:
    """Persistent clusters + embeddings; name once, auto-tag after."""

    def __init__(self, db_path: Path, people):
        self.db = sqlite3.connect(str(db_path), timeout=30)
        self.people = people
        self.db.execute("""CREATE TABLE IF NOT EXISTS face_clusters_v2(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT DEFAULT '',
            backend TEXT, centroid TEXT, faces INTEGER DEFAULT 0,
            representative TEXT DEFAULT '', updated REAL DEFAULT 0)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS face_embeddings(
            path TEXT, cluster_id INTEGER, backend TEXT,
            embedding TEXT, bbox TEXT, quality REAL,
            PRIMARY KEY(path, cluster_id, bbox))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS face_done(
            path TEXT PRIMARY KEY, backend TEXT, faces INTEGER,
            size INTEGER, mtime REAL, updated REAL)""")
        self.db.commit()

    def _clusters(self, backend):
        rows = self.db.execute(
            "SELECT id, name, centroid, faces, representative"
            " FROM face_clusters_v2 WHERE backend=?", (backend,))
        return [{"id": r[0], "name": r[1] or "",
                 "centroid": json.loads(r[2] or "[]"),
                 "faces": r[3] or 0, "representative": r[4] or ""}
                for r in rows]

    def is_done(self, path, size, mtime, backend):
        row = self.db.execute(
            "SELECT size, mtime, backend FROM face_done WHERE path=?",
            (str(path),)).fetchone()
        return bool(row) and row[0] == size and \
            abs((row[1] or 0) - (mtime or 0)) < 0.01 and \
            row[2] == backend

    def add_photo(self, photo, faces, backend):
        """Assign each face to a cluster (or a new one); auto-tag
        named clusters above the strict threshold. Returns summary."""
        assign_thr, name_thr = THRESHOLDS.get(backend, (0.5, 2.0))
        clusters = self._clusters(backend)
        named, created, assigned = [], 0, 0
        for face in faces:
            emb = face["embedding"]
            best, best_sim = None, assign_thr
            for cl in clusters:
                sim = _cosine(emb, cl["centroid"])
                if sim > best_sim:
                    best, best_sim = cl, sim
            if best is None:
                cur = self.db.execute(
                    "INSERT INTO face_clusters_v2(name, backend, centroid,"
                    " faces, representative, updated)"
                    " VALUES('', ?, ?, 0, ?, ?)",
                    (backend, json.dumps(emb), str(photo.path),
                     time.time()))
                best = {"id": cur.lastrowid, "name": "",
                        "centroid": emb, "faces": 0,
                        "representative": str(photo.path)}
                clusters.append(best)
                created += 1
                best_sim = 1.0
            n = best["faces"]
            best["centroid"] = _norm([
                (c * n + e) / (n + 1)
                for c, e in zip(best["centroid"], emb)])
            best["faces"] = n + 1
            assigned += 1
            self.db.execute(
                "UPDATE face_clusters_v2 SET centroid=?, faces=?,"
                " updated=? WHERE id=?",
                (json.dumps(best["centroid"]), best["faces"],
                 time.time(), best["id"]))
            self.db.execute(
                "INSERT OR REPLACE INTO face_embeddings VALUES"
                "(?,?,?,?,?,?)",
                (str(photo.path), best["id"], backend,
                 json.dumps(emb), json.dumps(face["bbox"]),
                 float(face.get("quality", 0))))
            if best["name"] and best_sim >= name_thr:
                self.db.commit()  # release lock before people write
                self.people.tag_paths([str(photo.path)], best["name"],
                                      source=f"face:{backend}")
                named.append(best["name"])
        self.db.execute(
            "INSERT OR REPLACE INTO face_done VALUES(?,?,?,?,?,?)",
            (str(photo.path), backend, len(faces),
             int(getattr(photo, "size", 0) or 0),
             float(getattr(photo, "mtime", 0) or 0), time.time()))
        self.db.commit()
        return {"faces": len(faces), "assigned": assigned,
                "new_clusters": created, "auto_named": named}

    def list_clusters(self, min_faces=1):
        out = []
        for r in self.db.execute(
                "SELECT id, name, backend, faces, representative"
                " FROM face_clusters_v2 WHERE faces>=?"
                " ORDER BY name='' DESC, faces DESC", (min_faces,)):
            paths = [x[0] for x in self.db.execute(
                "SELECT DISTINCT path FROM face_embeddings"
                " WHERE cluster_id=?", (r[0],))]
            out.append({"cluster_id": r[0], "name": r[1] or "",
                        "backend": r[2], "faces": r[3],
                        "photos": len(paths), "paths": paths,
                        "representative": r[4] or (paths[0] if paths
                                                    else "")})
        return out

    def name_cluster(self, cluster_id, name):
        name = name.strip()
        if not name:
            return 0
        self.db.execute(
            "UPDATE face_clusters_v2 SET name=?, updated=? WHERE id=?",
            (name, time.time(), int(cluster_id)))
        self.db.commit()
        paths = [r[0] for r in self.db.execute(
            "SELECT DISTINCT path FROM face_embeddings"
            " WHERE cluster_id=?", (int(cluster_id),))]
        if paths:
            self.people.tag_paths(paths, name,
                                  source=f"cluster:{cluster_id}")
        return len(paths)

    def merge_suggestions(self, backend, min_sim=None):
        """Cluster pairs that probably are the same person."""
        assign_thr, _ = THRESHOLDS.get(backend, (0.5, 2.0))
        min_sim = min_sim if min_sim is not None else assign_thr
        clusters = self._clusters(backend)
        out = []
        for i, a in enumerate(clusters):
            for b in clusters[i + 1:]:
                sim = _cosine(a["centroid"], b["centroid"])
                if sim >= min_sim:
                    out.append({"a": a["id"], "b": b["id"],
                                "similarity": round(sim, 3)})
        return sorted(out, key=lambda x: -x["similarity"])
