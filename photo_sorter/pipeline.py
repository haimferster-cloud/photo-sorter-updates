"""Smart scan pipeline: discover first, approve sources, deep-scan
in prioritized background chunks that survive closing the app.

Flow (1.6.0):
  1. DISCOVER  - metadata only (name/size/mtime) across every source:
     PC drives (incl. synced OneDrive/Drive/... folders), phone via
     ADB inventory, Google Drive / OneDrive lists when connected.
     No file is opened, hashed, downloaded or tagged here.
  2. APPROVE   - the user sees every source with counts and approves
     which sources go deep. Nothing deep happens before approval.
  3. DEEP      - approved new/changed photos enter a persistent
     chunk queue (SQLite, in the index DB) ordered by priority:
     personal/camera/new first, software/project last. Each chunk
     is hashed, measured, rule-tagged and (when approved) model
     tagged + face-tagged, then committed. Closing the app mid-way
     loses nothing: on next start the queue resumes by itself
     (approval was already given).
  4. ETA       - stable estimate from an EMA of per-chunk cost,
     weighted by remaining priority tiers, displayed monotonically
     (it counts down; it does not bounce up because one chunk was
     slow). Re-estimated only when the total itself grows.

Everything is local. Model downloads happen only with explicit
approval (see faces.py / core.LocalClipTagger).
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from .core import (Photo, is_cloud_source, is_software_photo,
                   synced_source_for_path)

CHUNK_SIZE = 250

# Priority tiers: lower = sooner. Personal first, software last.
TIER_LABELS = {
    0: "אישיות חדשות / מצלמה",
    1: "אישיות",
    2: "צילומי מסך / מסמכים",
    3: "אחר",
    4: "תוכנה/פרויקטים (בסוף)",
}
# Relative deep-scan cost per photo by tier (hash+info+tag+faces).
# Software gets rule tags only, so it is cheap; personal photos may
# also run CLIP/VLM + faces, so they cost more. Used for ETA weights.
TIER_COST = {0: 3.0, 1: 3.0, 2: 1.2, 3: 1.5, 4: 0.5}

_PERSONAL_PARTS = {
    "dcim", "camera", "camera roll", "pictures", "תמונות", "whatsapp",
    "whatsapp images", "instagram", "telegram", "snapchat",
    "facebook", "messenger", "edited", "downloads", "download",
    "desktop", "שולחן העבודה", "onedrive", "google drive", "my drive",
    "הכונן שלי", "dropbox", "icloud", "iclouddrive", "samsung",
}
_SCREENSHOT_PARTS = {"screenshots", "screenshot", "צילומי מסך",
                     "documents", "מסמכים", "docs"}


def _parts(path) -> list:
    return [p for p in str(path).replace("\\", "/").lower().split("/")
            if p]


def priority_tier(path, mtime=0.0, source="", width=0, height=0,
                  now=None) -> int:
    """0 = do first ... 4 = software/project, do last."""
    probe = Photo(path=str(path), width=width, height=height)
    if is_software_photo(probe):
        return 4
    parts = set(_parts(path))
    now = now or time.time()
    recent = bool(mtime) and (now - mtime) < 180 * 86400
    personal = bool(parts & _PERSONAL_PARTS) or \
        source.startswith("adb:") or \
        is_cloud_source(source) or \
        source == "google-photos-takeout" or \
        bool(synced_source_for_path(path))
    if parts & {"screenshots", "screenshot", "צילומי מסך"} or \
            "screenshot" in str(path).lower():
        return 2
    if personal:
        return 0 if recent else 1
    if parts & _SCREENSHOT_PARTS:
        return 2
    return 0 if recent else 3


def sort_key(item, now=None):
    """Queue order: tier, then newest first, then path (stable)."""
    tier = item.get("tier")
    if tier is None:
        tier = priority_tier(item.get("path", ""), item.get("mtime", 0),
                             item.get("source", ""), now=now)
    return (tier, -(item.get("mtime") or 0), str(item.get("path", "")))


class StableEta:
    """ETA that counts down instead of bouncing up.

    Why the old ETA rose: rate was measured over a phase whose mix
    changed (fast metadata first, slow hashing/tagging later), so
    every slow chunk pushed the estimate up. Here the remaining
    work is cost-weighted by tier, the rate is an EMA over finished
    chunks (slow chunks move it a little, not a lot), and the
    displayed value is monotonic within one total: it is the
    minimum estimate seen, minus elapsed time since. Only a bigger
    total (more work discovered) may raise it.
    """

    def __init__(self, alpha=0.15):
        self.alpha = alpha
        self.rate = None          # cost units per second (EMA)
        self._display = None      # (eta_seconds, at_time, total_cost)
        self._total_cost = None

    def observe_chunk(self, cost, seconds):
        if cost <= 0 or seconds <= 0:
            return
        sample = cost / seconds
        self.rate = sample if self.rate is None else \
            (1 - self.alpha) * self.rate + self.alpha * sample

    def eta(self, remaining_cost, total_cost=None, now=None):
        now = now or time.time()
        if remaining_cost <= 0:
            return 0
        if not self.rate:
            return None           # no finished chunk yet: say so
        raw = remaining_cost / self.rate
        if self._display is not None and total_cost is not None \
                and self._total_cost is not None \
                and total_cost <= self._total_cost * 1.001:
            prev_eta, prev_at, _ = self._display
            counted_down = max(0.0, prev_eta - (now - prev_at))
            # Never display more than the countdown from before;
            # a genuinely slower pace shows up as the countdown
            # reaching zero and then a small honest re-estimate.
            shown = min(raw, counted_down) if counted_down > 0 else raw
        else:
            shown = raw
        self._display = (shown, now, total_cost)
        self._total_cost = total_cost
        return shown


# ------------------------------------------------------------ queue
class WorkQueue:
    """Persistent chunk queue in the index DB (resume after close)."""

    def __init__(self, db_path: Path):
        self.db = sqlite3.connect(str(db_path), timeout=30)
        self.db.execute("""CREATE TABLE IF NOT EXISTS work_queue(
            path TEXT PRIMARY KEY, source TEXT, remote_path TEXT,
            cloud_id TEXT, size INTEGER, mtime REAL, tier INTEGER,
            status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0,
            options TEXT DEFAULT '{}', updated REAL DEFAULT 0)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS scan_plan(
            id INTEGER PRIMARY KEY CHECK(id=1), plan TEXT,
            approved TEXT DEFAULT '[]', updated REAL DEFAULT 0)""")
        self.db.commit()

    # -- plan (discovery result + approval) -------------------------
    def save_plan(self, plan, approved=None):
        self.db.execute(
            "INSERT OR REPLACE INTO scan_plan(id, plan, approved, updated)"
            " VALUES(1, ?, ?, ?)",
            (json.dumps(plan, ensure_ascii=False),
             json.dumps(approved or [], ensure_ascii=False), time.time()))
        self.db.commit()

    def load_plan(self):
        row = self.db.execute(
            "SELECT plan, approved, updated FROM scan_plan WHERE id=1"
        ).fetchone()
        if not row:
            return None
        return {"plan": json.loads(row[0] or "{}"),
                "approved": json.loads(row[1] or "[]"),
                "updated": row[2]}

    def set_approved(self, approved):
        self.db.execute(
            "UPDATE scan_plan SET approved=?, updated=? WHERE id=1",
            (json.dumps(approved, ensure_ascii=False), time.time()))
        self.db.commit()

    # -- queue -------------------------------------------------------
    def enqueue(self, items, options=None):
        """items: dicts with path/source/remote_path/cloud_id/size/
        mtime/tier. Already-done items with same size+mtime are kept
        done (resume never redoes finished work)."""
        rows = []
        for it in items:
            rows.append((str(it["path"]), it.get("source", "folder"),
                         it.get("remote_path", ""), it.get("cloud_id", ""),
                         int(it.get("size") or 0),
                         float(it.get("mtime") or 0),
                         int(it.get("tier", 3)),
                         json.dumps(options or {}, ensure_ascii=False),
                         time.time()))
        self.db.executemany(
            "INSERT INTO work_queue(path, source, remote_path, cloud_id,"
            " size, mtime, tier, status, options, updated)"
            " VALUES(?,?,?,?,?,?,?,'pending',?,?)"
            " ON CONFLICT(path) DO UPDATE SET source=excluded.source,"
            " remote_path=excluded.remote_path,"
            " cloud_id=excluded.cloud_id, tier=excluded.tier,"
            " options=excluded.options, updated=excluded.updated,"
            " status=CASE WHEN work_queue.status='done'"
            "   AND work_queue.size=excluded.size"
            "   AND ABS(work_queue.mtime-excluded.mtime)<0.01"
            "  THEN 'done' ELSE 'pending' END,"
            " size=excluded.size, mtime=excluded.mtime", rows)
        self.db.commit()
        return len(rows)

    def pending(self, limit=None):
        sql = ("SELECT path, source, remote_path, cloud_id, size, mtime,"
               " tier, attempts, options FROM work_queue"
               " WHERE status='pending'"
               " ORDER BY tier ASC, mtime DESC, path ASC")
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [{"path": r[0], "source": r[1], "remote_path": r[2],
                 "cloud_id": r[3], "size": r[4], "mtime": r[5],
                 "tier": r[6], "attempts": r[7],
                 "options": json.loads(r[8] or "{}")}
                for r in self.db.execute(sql)]

    def chunks(self, chunk_size=CHUNK_SIZE):
        """Yield pending items in priority order, chunk by chunk.
        Re-reads the queue each chunk so approvals/pauses apply."""
        while True:
            batch = self.pending(limit=chunk_size)
            if not batch:
                return
            yield batch

    def mark(self, paths, status):
        self.db.executemany(
            "UPDATE work_queue SET status=?, attempts=attempts+1,"
            " updated=? WHERE path=?",
            [(status, time.time(), str(p)) for p in paths])
        self.db.commit()

    def counts(self):
        out = {"pending": 0, "done": 0, "error": 0, "total": 0,
               "by_tier": {}}
        for status, tier, n in self.db.execute(
                "SELECT status, tier, COUNT(*) FROM work_queue"
                " GROUP BY status, tier"):
            out[status] = out.get(status, 0) + n
            out["total"] += n
            if status == "pending":
                out["by_tier"][str(tier)] = n
        out["pending_cost"] = sum(
            TIER_COST.get(int(t), 1.5) * n
            for t, n in out["by_tier"].items())
        return out

    def clear_done(self):
        self.db.execute("DELETE FROM work_queue WHERE status='done'")
        self.db.commit()


def summarize_items(items, existing_norm=None):
    """Discovery summary per source + tier, vs index memory."""
    existing_norm = existing_norm or {}
    by_source, by_tier = {}, {}
    new = changed = unchanged = 0
    for it in items:
        src = it.get("source", "folder")
        tier = it.get("tier", 3)
        s = by_source.setdefault(src, {"count": 0, "bytes": 0,
                                       "new": 0, "changed": 0,
                                       "unchanged": 0})
        s["count"] += 1
        s["bytes"] += int(it.get("size") or 0)
        by_tier[str(tier)] = by_tier.get(str(tier), 0) + 1
        old = existing_norm.get(
            os.path.normcase(os.path.abspath(str(it["path"]))))
        if old is None:
            s["new"] += 1; new += 1
        elif old.size == int(it.get("size") or 0) and \
                abs((old.mtime or 0) - float(it.get("mtime") or 0)) < 0.01 \
                and old.sha256:
            s["unchanged"] += 1; unchanged += 1
        else:
            s["changed"] += 1; changed += 1
    return {"total": len(items), "bytes": sum(
                int(i.get("size") or 0) for i in items),
            "new": new, "changed": changed, "unchanged": unchanged,
            "by_source": by_source, "by_tier": by_tier,
            "tier_labels": {str(k): v for k, v in TIER_LABELS.items()}}
