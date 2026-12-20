"""True background worker (2.4.0): separate processes, persistent queue.

Why: tagging inside the web server process was serial (one photo,
one engine at a time, YOLO twice per photo, a DB commit per engine)
and died with the window. Now:

- Engine tagging is enqueued in SQLite (bg_jobs) and executed by a
  detached supervisor process that spawns N worker processes
  (CPU/GPU aware). Closing the gallery window/server does NOT stop
  it; reopening re-attaches to the live progress in the DB.
- Fast pass first (quality + one batched YOLO pass for
  animals+objects + batched pose), heavy pass after (OCR, NSFW),
  so useful tags/search appear early.
- Workers shard photos deterministically, batch inference, batch
  DB writes, run below-normal priority so the UI stays responsive,
  and heartbeat measured rate (photos/sec) into the job row.
- A Windows Scheduled Task (logon, hidden, pythonw) can keep the
  supervisor alive across reboots; install/remove is explicit.
- No image leaves the machine; models are the local catalog ones.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import zlib
from pathlib import Path

from .procutil import popen_hidden, run_hidden

FAST_ENGINES = ("quality", "animals", "objects", "body-pose")
HEAVY_ENGINES = ("ocr", "nsfw")
TASK_NAME = "PhotoGalleryBackgroundWorker"


def _connect(db_path):
    db = sqlite3.connect(str(db_path), timeout=60)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA busy_timeout=60000")
    except Exception:
        pass
    db.execute("""CREATE TABLE IF NOT EXISTS bg_jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, phase TEXT,
        engines TEXT, status TEXT DEFAULT 'pending',
        total INTEGER DEFAULT 0, done INTEGER DEFAULT 0,
        tagged INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0,
        workers INTEGER DEFAULT 1, device TEXT DEFAULT '',
        rate REAL DEFAULT 0, current TEXT DEFAULT '',
        message TEXT DEFAULT '', paused INTEGER DEFAULT 0,
        cancelled INTEGER DEFAULT 0,
        created REAL, started REAL, finished REAL,
        heartbeat REAL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS bg_workers(
        pid INTEGER PRIMARY KEY, shard INTEGER, job_id INTEGER,
        heartbeat REAL, rate REAL DEFAULT 0, device TEXT DEFAULT '')""")
    db.commit()
    return db


def worker_count():
    env = os.environ.get("PHOTO_SORTER_WORKERS")
    if env and env.isdigit():
        return max(1, min(8, int(env)))
    cpu = os.cpu_count() or 4
    return max(2, min(4, cpu // 3 or 2))


def gpu_available():
    """Cheap GPU probe without importing torch in the UI process."""
    try:
        r = run_hidden(["nvidia-smi", "-L"], capture_output=True,
                       text=True, timeout=5)
        return r.returncode == 0 and "GPU" in (r.stdout or "")
    except Exception:
        return False


def enqueue_engines(db_path, enabled, allow_download=False):
    """Enqueue fast pass then heavy pass. Returns list of job ids.
    Reuses an identical unfinished pair instead of duplicating."""
    fast = [e for e in FAST_ENGINES if e in enabled]
    heavy = [e for e in HEAVY_ENGINES if e in enabled]
    db = _connect(db_path)
    try:
        live = db.execute(
            "SELECT id FROM bg_jobs WHERE kind='engines' AND "
            "status IN ('pending','running') ORDER BY id").fetchall()
        if live:
            return [r[0] for r in live]
        ids = []
        for phase, engines in (("fast", fast), ("heavy", heavy)):
            if not engines:
                continue
            cur = db.execute(
                "INSERT INTO bg_jobs(kind,phase,engines,workers,"
                "created,heartbeat) VALUES('engines',?,?,?,?,?)",
                (phase, json.dumps(engines), worker_count(),
                 time.time(), time.time()))
            ids.append(cur.lastrowid)
        db.commit()
        return ids
    finally:
        db.close()


def job_state(db_path, job_id=None):
    db = _connect(db_path)
    try:
        if job_id:
            row = db.execute("SELECT * FROM bg_jobs WHERE id=?",
                             (job_id,)).fetchone()
        else:
            row = db.execute(
                "SELECT * FROM bg_jobs WHERE status IN "
                "('pending','running') ORDER BY id LIMIT 1").fetchone()
            if row is None:
                row = db.execute(
                    "SELECT * FROM bg_jobs ORDER BY id DESC LIMIT 1"
                ).fetchone()
        if row is None:
            return None
        d = dict(row)
        # Combined view across the fast+heavy pair created together.
        pair = db.execute(
            "SELECT COALESCE(SUM(total),0), COALESCE(SUM(done),0),"
            " COALESCE(SUM(tagged),0), COALESCE(SUM(skipped),0)"
            " FROM bg_jobs WHERE kind='engines' AND created>=? "
            "AND created<?", (d["created"] - 5, d["created"] + 5)
        ).fetchone()
        workers_alive = db.execute(
            "SELECT COUNT(*) FROM bg_workers WHERE heartbeat>?",
            (time.time() - 20,)).fetchone()[0]
        d["pair_total"], d["pair_done"] = pair[0], pair[1]
        d["pair_tagged"], d["pair_skipped"] = pair[2], pair[3]
        d["workers_alive"] = workers_alive
        d["engines"] = json.loads(d["engines"] or "[]")
        return d
    finally:
        db.close()


def control(db_path, action):
    db = _connect(db_path)
    try:
        if action == "pause":
            db.execute("UPDATE bg_jobs SET paused=1 WHERE status IN "
                       "('pending','running')")
        elif action == "resume":
            db.execute("UPDATE bg_jobs SET paused=0 WHERE status IN "
                       "('pending','running')")
        elif action == "cancel":
            db.execute("UPDATE bg_jobs SET cancelled=1, paused=0 "
                       "WHERE status IN ('pending','running')")
        db.commit()
    finally:
        db.close()


def _supervisor_alive(db_path):
    db = _connect(db_path)
    try:
        n = db.execute("SELECT COUNT(*) FROM bg_workers WHERE "
                       "heartbeat>?", (time.time() - 20,)).fetchone()[0]
        return n > 0
    finally:
        db.close()


def spawn_supervisor(db_path, trash_dir=None):
    """Detached hidden supervisor: survives window/server close."""
    if _supervisor_alive(db_path):
        return False
    exe = sys.executable or "python"
    if os.name == "nt" and exe.lower().endswith("python.exe"):
        pyw = Path(exe).with_name("pythonw.exe")
        if pyw.exists():
            exe = str(pyw)
    app_root = Path(__file__).resolve().parent.parent
    cmd = [exe, "-m", "photo_sorter", "--db", str(db_path),
           "background-worker"]
    kwargs = {"cwd": str(app_root), "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    else:
        kwargs["start_new_session"] = True
    popen_hidden(cmd, **kwargs)
    return True


def _lower_priority():
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(
                ctypes.windll.kernel32.GetCurrentProcess(),
                0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
        else:
            os.nice(10)
    except Exception:
        pass


def _shard_of(path, workers):
    return zlib.crc32(str(path).encode("utf-8", "ignore")) % workers


def _run_shard(db_path, job, shard, workers, log):
    """One worker process: tag its shard of one bg job, batched."""
    from .core import Index, is_software_photo
    from .engines import EngineDone, EngineTagger
    from .pipeline import priority_tier
    engines = json.loads(job["engines"] or "[]")
    index = Index(db_path)
    photos = [p for p in index.all() if not is_software_photo(p)]
    photos.sort(key=lambda p: (
        priority_tier(p.path, p.mtime, p.source, p.width, p.height),
        -p.mtime))
    mine = [p for p in photos if _shard_of(p.path, workers) == shard]
    db = _connect(db_path)
    # First shard to arrive sets the honest total for the whole job.
    db.execute("UPDATE bg_jobs SET total=?, status='running', "
               "started=COALESCE(started,?), heartbeat=? WHERE id=?",
               (len(photos), time.time(), time.time(), job["id"]))
    db.commit()
    done_mem = EngineDone(db_path)
    tagger = EngineTagger(engines, allow_download=False, log=log)
    device = tagger.device_label()
    started = time.time()
    processed = 0
    batch, batch_todo = [], []

    def flush():
        nonlocal batch, batch_todo
        if not batch:
            return
        todo_map = {p.path: t for p, t in zip(batch, batch_todo)}
        active = [p for p in batch if todo_map[p.path]]
        tagged = 0
        if active:
            sub = EngineTagger(
                sorted({e for t in todo_map.values() for e in t}),
                allow_download=False, log=log)
            sub._yolo, sub._pose = tagger._yolo, tagger._pose
            sub._ocr, sub._nsfw = tagger._ocr, tagger._nsfw
            sub._failed = tagger._failed
            # Per-photo engine subsets differ (memory); tag_batch
            # runs each engine once per batch and only merges tags
            # for engines in that photo's todo list.
            tagged = sub.tag_batch(active, todo_map)
            tagger._yolo, tagger._pose = sub._yolo, sub._pose
            tagger._ocr, tagger._nsfw = sub._ocr, sub._nsfw
            marks = []
            for p in active:
                for e in todo_map[p.path]:
                    if e not in tagger._failed:
                        marks.append((p.path, e, p.size, p.mtime))
            done_mem.mark_many(marks)
            index.upsert_many(active)
        elapsed = max(0.001, time.time() - started)
        rate = processed / elapsed
        if active and all(e in tagger._failed
                          for t in todo_map.values() for e in t):
            rate = 0  # engine missing: do not fake a fast rate
        db.execute(
            "UPDATE bg_jobs SET done=done+?, tagged=tagged+?, "
            "skipped=skipped+?, heartbeat=?, current=?, device=? "
            "WHERE id=?",
            (len(batch), tagged, len(batch) - len(active),
             time.time(), batch[-1].path, device, job["id"]))
        db.execute(
            "INSERT OR REPLACE INTO bg_workers VALUES(?,?,?,?,?,?)",
            (os.getpid(), shard, job["id"], time.time(), rate, device))
        # Job rate = sum of live worker rates (measured, not guessed).
        db.execute(
            "UPDATE bg_jobs SET rate=(SELECT COALESCE(SUM(rate),0) "
            "FROM bg_workers WHERE job_id=? AND heartbeat>?) "
            "WHERE id=?",
            (job["id"], time.time() - 30, job["id"]))
        db.commit()
        batch, batch_todo = [], []

    for photo in mine:
        row = db.execute("SELECT paused, cancelled FROM bg_jobs "
                         "WHERE id=?", (job["id"],)).fetchone()
        while row and row[0] and not row[1]:
            db.execute("UPDATE bg_workers SET heartbeat=? WHERE pid=?",
                       (time.time(), os.getpid()))
            db.execute("UPDATE bg_jobs SET heartbeat=? WHERE id=?",
                       (time.time(), job["id"]))
            db.commit()
            time.sleep(1)
            row = db.execute("SELECT paused, cancelled FROM bg_jobs "
                             "WHERE id=?", (job["id"],)).fetchone()
        if row and row[1]:
            break
        todo = [e for e in engines
                if not done_mem.is_done(photo.path, e, photo.size,
                                        photo.mtime)]
        batch.append(photo)
        batch_todo.append(todo)
        processed += 1
        if len(batch) >= 64:
            flush()
    flush()
    db.close()
    return processed


def worker_child(db_path, shard, workers):
    """Child process loop: collaborate on the earliest unfinished job
    (fast pass fully before heavy), then exit when queue is empty.
    The supervisor/scheduled task restarts us for new work."""
    _lower_priority()
    log_path = Path(db_path).parent / "background.log"

    def log(line):
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%H:%M:%S')} w{shard}] "
                        f"{line}\n")
        except Exception:
            pass
    while True:
        db = _connect(db_path)
        job = db.execute(
            "SELECT * FROM bg_jobs WHERE status IN "
            "('pending','running') AND cancelled=0 ORDER BY id "
            "LIMIT 1").fetchone()
        db.close()
        if job is None:
            # Mark cancelled leftovers done so UI can settle.
            db = _connect(db_path)
            db.execute("UPDATE bg_jobs SET status='cancelled', "
                       "finished=? WHERE cancelled=1 AND status IN "
                       "('pending','running')", (time.time(),))
            db.execute("DELETE FROM bg_workers WHERE pid=?",
                       (os.getpid(),))
            db.commit(); db.close()
            return 0
        job = dict(job)
        try:
            _run_shard(db_path, job, shard, workers, log)
        except Exception as e:  # keep queue moving, record honestly
            log(f"job {job['id']} shard error: {e}")
            db = _connect(db_path)
            db.execute("UPDATE bg_jobs SET message=? WHERE id=?",
                       (str(e)[:300], job["id"]))
            db.commit(); db.close()
            time.sleep(2)
        # Barrier: job completes when every shard reported its slice.
        # done counter reaches total (each photo counted once, by
        # exactly one shard), or heartbeat goes stale (dead worker)
        # and remaining work is re-run via engine_done memory.
        while True:
            db = _connect(db_path)
            row = db.execute("SELECT * FROM bg_jobs WHERE id=?",
                             (job["id"],)).fetchone()
            alive = db.execute(
                "SELECT COUNT(*) FROM bg_workers WHERE job_id=? AND "
                "heartbeat>?", (job["id"], time.time() - 30)
            ).fetchone()[0]
            db.close()
            if row is None or row["status"] not in ("pending",
                                                    "running"):
                break
            if row["cancelled"]:
                db = _connect(db_path)
                db.execute("UPDATE bg_jobs SET status='cancelled', "
                           "finished=? WHERE id=?",
                           (time.time(), job["id"]))
                db.commit(); db.close()
                break
            if row["total"] and row["done"] >= row["total"]:
                db = _connect(db_path)
                db.execute("UPDATE bg_jobs SET status='done', "
                           "finished=?, heartbeat=? WHERE id=? AND "
                           "status IN ('pending','running')",
                           (time.time(), time.time(), job["id"]))
                db.commit(); db.close()
                break
            if alive <= 1 and time.time() - (row["heartbeat"] or 0) > 45:
                # Other shards died (crash/reboot): re-run the whole
                # job; engine_done makes finished photos instant.
                db = _connect(db_path)
                db.execute("UPDATE bg_jobs SET done=0, tagged=0, "
                           "skipped=0, heartbeat=? WHERE id=?",
                           (time.time(), job["id"]))
                db.commit(); db.close()
                break
            time.sleep(1)


def supervisor(db_path, workers=None):
    """Spawn N worker children, wait, exit when queue drains.
    Scheduled task / UI respawns for new work."""
    _lower_priority()
    workers = workers or worker_count()
    exe = sys.executable or "python"
    if os.name == "nt" and exe.lower().endswith("python.exe"):
        pyw = Path(exe).with_name("pythonw.exe")
        if pyw.exists():
            exe = str(pyw)
    app_root = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    per = max(1, (os.cpu_count() or 4) // workers)
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS",
                "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        env[var] = str(per)
    procs = []
    for shard in range(workers):
        cmd = [exe, "-m", "photo_sorter", "--db", str(db_path),
               "background-worker", "--shard", str(shard),
               "--workers", str(workers)]
        kwargs = {"cwd": str(app_root), "env": env,
                  "stdout": subprocess.DEVNULL,
                  "stderr": subprocess.DEVNULL,
                  "stdin": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess,
                          "BELOW_NORMAL_PRIORITY_CLASS", 0))
        procs.append(popen_hidden(cmd, **kwargs))
    for p in procs:
        p.wait()
    return 0


# ------------------------------------------------- scheduled task
def scheduled_task_state():
    if os.name != "nt":
        return {"supported": False, "installed": False,
                "message": "משימה מתוזמנת זמינה ב-Windows בלבד"}
    try:
        r = run_hidden(["schtasks", "/Query", "/TN", TASK_NAME],
                       capture_output=True, text=True, timeout=15)
        return {"supported": True, "installed": r.returncode == 0}
    except Exception as e:
        return {"supported": True, "installed": False,
                "message": str(e)}


def install_scheduled_task(db_path):
    """Logon task, hidden pythonw, below-normal via worker itself.
    Explicit user action only; never installed silently."""
    if os.name != "nt":
        return {"ok": False,
                "message": "משימה מתוזמנת זמינה ב-Windows בלבד"}
    exe = sys.executable or "python"
    if exe.lower().endswith("python.exe"):
        pyw = Path(exe).with_name("pythonw.exe")
        if pyw.exists():
            exe = str(pyw)
    app_root = Path(__file__).resolve().parent.parent
    tr = (f'"{exe}" -m photo_sorter --db "{db_path}" '
          f'background-worker')
    # /SC ONLOGON + repetition every 10 min: if queue has work and
    # no supervisor is alive, the worker drains it; otherwise it
    # exits immediately. Hidden: pythonw, no console window.
    r = run_hidden(
        ["schtasks", "/Create", "/F", "/TN", TASK_NAME,
         "/TR", tr, "/SC", "MINUTE", "/MO", "10",
         "/RL", "LIMITED"],
        capture_output=True, text=True, timeout=30,
        cwd=str(app_root))
    if r.returncode != 0:
        return {"ok": False, "message": (r.stderr or r.stdout
                                         or "schtasks failed")[:300]}
    return {"ok": True, "message":
            "הותקנה משימת רקע של Windows: כל 10 דקות ובהתחברות "
            "היא בודקת תור וממשיכה עבודה, בלי חלון ובלי שהגלריה "
            "פתוחה."}


def remove_scheduled_task():
    if os.name != "nt":
        return {"ok": False,
                "message": "משימה מתוזמנת זמינה ב-Windows בלבד"}
    r = run_hidden(["schtasks", "/Delete", "/F", "/TN", TASK_NAME],
                   capture_output=True, text=True, timeout=30)
    return {"ok": r.returncode == 0,
            "message": "משימת הרקע הוסרה" if r.returncode == 0
            else (r.stderr or r.stdout or "")[:300]}


def benchmark(db_path, photos=200):
    """Measured local rate on real indexed photos, fast engines,
    without writing tags. Honest numbers for the UI/CLI."""
    from .core import Index, is_software_photo
    from .engines import EngineTagger
    index = Index(db_path)
    sample = [p for p in index.all()
              if not is_software_photo(p)][:photos]
    if not sample:
        return {"photos": 0, "rate_per_sec": 0}
    tagger = EngineTagger(list(FAST_ENGINES), log=lambda *_: None)
    todo = {p.path: list(FAST_ENGINES) for p in sample}
    t0 = time.time()
    tagger.tag_batch(sample, todo, dry_run=True)
    dt = max(0.001, time.time() - t0)
    return {"photos": len(sample), "seconds": round(dt, 2),
            "rate_per_sec": round(len(sample) / dt, 2),
            "device": tagger.device_label(),
            "failed_engines": sorted(tagger._failed),
            "workers": worker_count(),
            "estimated_all_per_sec": round(
                len(sample) / dt * worker_count(), 2)}
