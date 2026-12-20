"""People: manual names + local face clusters. No external recognition.

The user names people himself (e.g. "טאטי"). Optionally, faces are
detected locally (OpenCV Haar if installed) and grouped into unnamed
clusters by a simple local descriptor; the user names a cluster once
and every photo in it gets that name. Nothing leaves the computer,
and no identity is ever guessed from the internet.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path


class People:
    def __init__(self, db_path: Path):
        self.db = sqlite3.connect(str(db_path))
        self.db.execute("""CREATE TABLE IF NOT EXISTS people(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS photo_people(
            path TEXT, person_id INTEGER, source TEXT,
            PRIMARY KEY(path, person_id))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS face_clusters(
            cluster_id INTEGER, path TEXT, descriptor TEXT,
            PRIMARY KEY(cluster_id, path))""")
        self.db.commit()

    # -- names ------------------------------------------------------
    def ensure_person(self, name):
        name = name.strip()
        self.db.execute("INSERT OR IGNORE INTO people(name) VALUES(?)", (name,))
        self.db.commit()
        return self.db.execute(
            "SELECT id FROM people WHERE name=?", (name,)).fetchone()[0]

    def list_people(self):
        rows = self.db.execute(
            """SELECT p.name, COUNT(pp.path) FROM people p
               LEFT JOIN photo_people pp ON pp.person_id=p.id
               GROUP BY p.id ORDER BY 2 DESC""").fetchall()
        return [{"name": r[0], "photos": r[1]} for r in rows]

    def tag_paths(self, paths, name, source="manual"):
        pid = self.ensure_person(name)
        self.db.executemany(
            "INSERT OR REPLACE INTO photo_people VALUES(?,?,?)",
            [(p, pid, source) for p in paths])
        self.db.commit()
        return len(paths)

    def untag_paths(self, paths, name):
        row = self.db.execute(
            "SELECT id FROM people WHERE name=?", (name.strip(),)).fetchone()
        if not row:
            return 0
        cur = self.db.executemany(
            "DELETE FROM photo_people WHERE path=? AND person_id=?",
            [(p, row[0]) for p in paths])
        self.db.commit()
        return cur.rowcount

    def names_for(self, path):
        return [r[0] for r in self.db.execute(
            """SELECT p.name FROM people p JOIN photo_people pp
               ON pp.person_id=p.id WHERE pp.path=?""", (path,))]

    def paths_for_name(self, name):
        return [r[0] for r in self.db.execute(
            """SELECT pp.path FROM photo_people pp JOIN people p
               ON p.id=pp.person_id WHERE p.name=?""", (name.strip(),))]

    def all_map(self):
        out = {}
        for path, name in self.db.execute(
                """SELECT pp.path, p.name FROM photo_people pp
                   JOIN people p ON p.id=pp.person_id"""):
            out.setdefault(path, []).append(name)
        return out

    # -- face clusters (optional, local) ----------------------------
    def cluster_faces(self, photos, threshold=0.55, log=print):
        """Detect faces locally and group look-alike crops.

        Descriptor = downscaled grayscale + color histogram of the face
        crop. This groups the same person reasonably often; it is NOT
        identity recognition and clusters stay unnamed until the user
        names them. Needs opencv-python-headless; without it, returns
        an explanatory error and manual naming still works.
        """
        try:
            import cv2
            import numpy as np
        except Exception:
            return {"error": "אין OpenCV. התקן: pip install opencv-python-headless "
                             "(או תייג שמות ידנית)", "clusters": []}
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        detector = cv2.CascadeClassifier(cascade_path)
        if detector.empty():
            return {"error": "קובץ זיהוי פנים של OpenCV לא נמצא", "clusters": []}
        faces = []  # (path, descriptor list)
        for photo in photos:
            path = photo.path if hasattr(photo, "path") else str(photo)
            try:
                img = cv2.imread(path)
                if img is None:
                    continue
                gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                scale = 800 / max(gray.shape) if max(gray.shape) > 800 else 1.0
                small = cv2.resize(gray, None, fx=scale, fy=scale) if scale < 1 else gray
                found = detector.detectMultiScale(small, 1.1, 5, minSize=(40, 40))
                for (x, y, w, h) in found:
                    crop = cv2.resize(small[y:y + h, x:x + w], (16, 16))
                    desc = (crop.astype("float32") / 255.0).flatten()
                    desc = desc - desc.mean()
                    norm = float((desc ** 2).sum() ** 0.5) or 1.0
                    faces.append((path, (desc / norm).tolist()))
            except Exception:
                continue
        log(f"זוהו {len(faces)} פנים ב-{len({f[0] for f in faces})} תמונות")
        # greedy clustering by cosine similarity
        clusters = []  # [{center, paths}]
        for path, desc in faces:
            best, best_sim = None, threshold
            for cl in clusters:
                sim = sum(a * b for a, b in zip(desc, cl["center"]))
                if sim > best_sim:
                    best, best_sim = cl, sim
            if best is None:
                clusters.append({"center": desc, "paths": [path]})
            else:
                n = len(best["paths"])
                best["center"] = [(c * n + d) / (n + 1)
                                  for c, d in zip(best["center"], desc)]
                if path not in best["paths"]:
                    best["paths"].append(path)
        self.db.execute("DELETE FROM face_clusters")
        out = []
        for cid, cl in enumerate(clusters, 1):
            for path in cl["paths"]:
                self.db.execute(
                    "INSERT OR REPLACE INTO face_clusters VALUES(?,?,?)",
                    (cid, path, json.dumps(cl["center"][:32])))
            out.append({"cluster_id": cid, "photos": len(cl["paths"]),
                        "paths": cl["paths"]})
        self.db.commit()
        out.sort(key=lambda c: -c["photos"])
        return {"error": "", "clusters": out}

    def name_cluster(self, cluster_id, name):
        paths = [r[0] for r in self.db.execute(
            "SELECT path FROM face_clusters WHERE cluster_id=?", (cluster_id,))]
        if not paths:
            return 0
        return self.tag_paths(paths, name, source=f"cluster:{cluster_id}")
