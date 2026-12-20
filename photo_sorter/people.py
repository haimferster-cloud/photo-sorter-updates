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
        self.db_path = Path(db_path)
        self.db = sqlite3.connect(str(db_path), timeout=30)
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

    # -- face clusters (local models, see faces.py) ------------------
    def cluster_faces(self, photos, threshold=None, log=print,
                      allow_download=False, progress=None):
        """Detect + embed faces locally and cluster by identity.

        InsightFace/ArcFace first, then OpenCV SFace, then Haar
        fallback. Name a cluster once (name_cluster) and future
        matching faces are auto-tagged. Already-processed photos
        (same size+mtime+backend) are skipped, so this resumes.
        """
        from .faces import FaceClusters, FaceEngine
        from .pipeline import priority_tier
        engine = FaceEngine(allow_download=allow_download, log=log)
        if not engine.available:
            return {"error": "אין מנוע פנים מקומי. התקן: pip install "
                             "insightface onnxruntime (אמין) או "
                             "opencv-python-headless (SFace), ואז הרץ "
                             "עם אישור הורדת מודל בהרצה ראשונה.",
                    "clusters": [], "backend": ""}
        clusters = FaceClusters(self.db_path, self)
        ordered = sorted(photos, key=lambda ph: (
            priority_tier(ph.path, ph.mtime, ph.source,
                          ph.width, ph.height), -ph.mtime))
        done = faces_n = skipped = 0
        for i, photo in enumerate(ordered, 1):
            if clusters.is_done(photo.path, photo.size, photo.mtime,
                                engine.backend):
                skipped += 1
            else:
                found = engine.faces_in(photo.path)
                clusters.add_photo(photo, found, engine.backend)
                faces_n += len(found)
                done += 1
            if progress:
                progress(i, len(ordered))
        log(f"פנים ({engine.backend}): עובדו {done}, דולגו {skipped} "
            f"שכבר עובדו, נמצאו {faces_n} פנים")
        return {"error": "", "backend": engine.backend,
                "clusters": clusters.list_clusters(),
                "processed": done, "skipped": skipped, "faces": faces_n}

    def name_cluster(self, cluster_id, name):
        from .faces import FaceClusters
        n = FaceClusters(self.db_path, self).name_cluster(
            cluster_id, name)
        if n:
            return n
        paths = [r[0] for r in self.db.execute(
            "SELECT path FROM face_clusters WHERE cluster_id=?",
            (cluster_id,))]
        if not paths:
            return 0
        return self.tag_paths(paths, name, source=f"cluster:{cluster_id}")
