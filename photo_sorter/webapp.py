"""Modern local web gallery (localhost only, stdlib server).

Replaces the old tkinter UI: a real photo-gallery experience in the
browser — sidebar (sources / categories / people), big clean thumbnail
grid, prominent free search, photo cards with tags, large lightbox
preview, dark/light themes, Hebrew RTL, gentle animations.

Safety model:
- Binds 127.0.0.1 only. Nothing is exposed to the network.
- Every /api/* call needs a per-run random token (embedded in the page
  we serve), so other websites cannot drive the local server.
- Images are served ONLY for paths that exist in the index.
- Deletion requires an explicit confirm flag from the UI dialog and
  defaults to the local trash folder (undoable).
"""
from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import secrets
import subprocess
from .procutil import popen_hidden, run_hidden
import sys
import threading
import time
import traceback
import webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .categories import CATEGORIES
from .core import (SOFTWARE_TAG, SYNCED_SOURCE_IDS,
                   SYNCED_SOURCE_LABELS, Index, LocalClipTagger,
                   adb_delete, adb_devices, delete_files,
                   is_cloud_source, parse_cloud_source,
                   delete_recommendations, duplicate_groups,
                   is_software_photo, restore_trash, scan_files,
                   scan_folder, search, semantic_search,
                   software_reason, translate_query)

WEB_DIR = Path(__file__).parent / "web"
PAGE_SIZE = 240

SOURCE_LABELS = {
    "pc": "💻 המחשב",
    "folder": "📁 תיקייה",
    "google-drive": "☁️ Google Drive",
    "onedrive": "☁️ OneDrive",
    "dropbox": "☁️ Dropbox",
    "icloud": "☁️ iCloud",
    "samsung": "☁️ Samsung",
    "google-photos-takeout": "🌈 Google Photos",
}


def source_label(source: str) -> str:
    """Per-account / per-phone label: two OneDrive accounts and
    two phones never share one ambiguous label."""
    if source.startswith("adb:"):
        try:
            from .sources import phone_label
            return phone_label(source.split(":", 1)[1])
        except Exception:
            return f"📱 טלפון {source.split(':', 1)[1]}"
    if is_cloud_source(source):
        try:
            from . import cloud
            return cloud.source_label(source)
        except Exception:
            return SOURCE_LABELS.get(source.split(":")[0], source)
    return SOURCE_LABELS.get(source, source)


class Job:
    """One background job with structured live progress for the UI.

    The gallery shows this directly (percent, found/scanned/total,
    current source, elapsed + ETA, progress bar) — the user never
    needs a console window to see how a scan is doing.
    """

    def __init__(self, kind, title, options=None):
        self.id = secrets.token_hex(6)
        self.kind = kind
        self.options = options or {}
        self.title = title
        self.status = "running"      # queued|running|done|error
        self.progress = ""           # human line, e.g. "סורק 1,240"
        self.log = []
        self.result = ""
        self.started = time.time()
        self.finished = None
        # structured progress (current phase)
        self.phase = "מתחיל"
        self.source = ""             # current source label
        self.current = ""            # current file / folder
        self.done = 0                # scanned in this phase
        self.total = None            # total in this phase (None=unknown)
        self.found = 0               # photos found so far (whole job)
        self.changes = {}            # new/changed/unchanged/missing...
        self._phase_started = self.started
        self._phase_done0 = 0
        self.paused = False
        self.cancelled = False
        self.chunk = ""              # e.g. "צ'אנק 3 · אישיות חדשות"
        self.chunk_done = 0          # live counter inside the chunk
        self.chunk_total = 0
        self.last_activity = self.started  # heartbeat for the banner
        self.done_cost = 0.0         # cost-weighted progress (ETA)
        self.total_cost = None
        self.background = False      # 2.4.0 separate worker process
        self.bg_ids = []
        self.workers = 0
        self.device = ""
        self.measured_rate = None
        from .pipeline import StableEta
        self._eta = StableEta()

    def say(self, line):
        self.log.append(str(line))
        self.progress = str(line)
        self.last_activity = time.time()

    def set_progress(self, done=None, total=None, found=None, phase=None,
                     source=None, current=None, changes=None, chunk=None,
                     done_cost=None, total_cost=None,
                     chunk_done=None, chunk_total=None):
        now = time.time()
        self.last_activity = now
        if phase is not None and phase != self.phase:
            self.phase = phase
            self._phase_started = now
            self._phase_done0 = done if done is not None else 0
            self.done = self._phase_done0
            self.total = total
        if total is not None:
            if self.total is None and done:
                # total just became known mid-phase: rebase ETA math
                self._phase_started = now
                self._phase_done0 = done
            self.total = total
        if done is not None:
            if done < self.done:    # new sub-phase without a name
                self._phase_started = now
                self._phase_done0 = done
            self.done = done
        if found is not None:
            self.found = max(self.found, found)
        if source is not None:
            self.source = source
        if current is not None:
            self.current = str(current)
        if changes is not None:
            self.changes = {k: changes.get(k, 0) for k in
                            ("new", "changed", "unchanged", "returned",
                             "missing", "errors")}
        if chunk is not None:
            self.chunk = chunk
        if chunk_done is not None:
            self.chunk_done = chunk_done
        if chunk_total is not None:
            self.chunk_total = chunk_total
        if done_cost is not None:
            self.done_cost = done_cost
        if total_cost is not None:
            self.total_cost = total_cost

    def finish(self, status, result):
        self.status = status
        self.result = result
        self.finished = time.time()
        if status == "done" and self.total:
            self.done = self.total
        self.say(result if status == "done" else f"שגיאה: {result}")

    def as_dict(self):
        now = self.finished or time.time()
        elapsed = max(0.0, now - self.started)
        percent = None
        eta = None
        rate = None
        if self.status == "done":
            percent = 100.0
        elif self.total_cost:
            # Cost-weighted: personal/model photos count more than
            # software/unchanged, so percent+ETA track real work.
            # done/done_cost advance live inside a chunk (2.3.1), so
            # percent and the remaining cost shrink photo by photo,
            # not in one jump when a 250-photo chunk finishes.
            percent = min(99.9, 100.0 * self.done_cost / self.total_cost)
            eta = self._eta.eta(self.total_cost - self.done_cost,
                                total_cost=self.total_cost, now=now)
            cost_rate = self._eta.rate
            if not cost_rate and self.done_cost > 0:
                # No finished chunk yet: provisional rate from the
                # live count, so ETA/rate are honest from the first
                # photos instead of blank for a whole chunk.
                phase_elapsed = now - self._phase_started
                if phase_elapsed > 2.0:
                    cost_rate = self.done_cost / phase_elapsed
                    eta = (self.total_cost - self.done_cost) / cost_rate
            if cost_rate:
                # cost units -> photos/sec for the banner label
                avg_cost = self.total_cost / self.total if self.total else 1
                rate = cost_rate / avg_cost if avg_cost else cost_rate
        elif self.total:
            percent = min(99.9, 100.0 * self.done / self.total)
            worked = self.done - self._phase_done0
            phase_elapsed = now - self._phase_started
            if worked > 0 and phase_elapsed > 1.0 and self.done < self.total:
                # EMA-smoothed + monotonic display: ETA counts down,
                # it does not bounce up on one slow stretch.
                self._eta.observe_chunk(worked, phase_elapsed) \
                    if not hasattr(self, "_eta_seeded") else None
                self._eta_seeded = True
                eta = self._eta.eta(self.total - self.done,
                                    total_cost=self.total, now=now)
                rate = self._eta.rate
        return {"id": self.id, "kind": self.kind, "title": self.title,
                "status": self.status, "progress": self.progress,
                "log": self.log[-40:], "result": self.result,
                "phase": self.phase, "source": self.source,
                "current": self.current,
                "done": int(round(self.done)), "total": self.total,
                "chunk_done": self.chunk_done,
                "chunk_total": self.chunk_total,
                "updated_ago_sec": max(
                    0, round(now - self.last_activity)),
                "found": self.found, "changes": self.changes,
                "chunk": self.chunk, "paused": self.paused,
                "cancelled": self.cancelled,
                "percent": (round(percent, 1) if percent is not None
                            else None),
                "elapsed_sec": round(elapsed),
                "eta_sec": (round(eta) if eta is not None else None),
                "rate_per_sec": (round(self.measured_rate, 2)
                                 if self.measured_rate else
                                 round(rate, 2) if rate else None),
                "background": self.background,
                "workers": self.workers, "device": self.device}


class LiveChunkProgress:
    """Live within-chunk progress (2.3.1).

    A deep chunk is 250 photos and can take minutes (phone pull +
    hash + tagging). Before 2.3.1 the banner only moved when the
    whole chunk finished, so it looked frozen (0% -> 25%). This
    reporter advances done/done_cost photo by photo across the
    chunk's three stages (transfer -> scan/hash -> tag), each stage
    weighted by its expected share, so percent/ETA/rate use the
    live count. Writes to the job are throttled to ~2/sec (the UI
    polls every 1.5s anyway); the first and last update of a stage
    always go through. Fraction is monotonic: it never goes back.
    """

    STAGE_LABELS = {"transfer": "מעביר/בודק מקור",
                    "scan": "בודק ומחשב hash",
                    "tag": "מתייג"}

    def __init__(self, job, *, done0, total, done_cost0, total_cost,
                 chunk_cost, chunk_label, chunk_total, stage_weights,
                 throttle_sec=0.5):
        self.job = job
        self.done0 = done0
        self.total = total
        self.done_cost0 = done_cost0
        self.total_cost = total_cost
        self.chunk_cost = chunk_cost
        self.chunk_label = chunk_label
        self.chunk_total = max(1, chunk_total)
        total_w = sum(stage_weights.values()) or 1.0
        self.weights = {k: v / total_w
                        for k, v in stage_weights.items()}
        self._order = [k for k in ("transfer", "scan", "tag")
                       if k in self.weights]
        self.throttle_sec = throttle_sec
        self._last_flush = 0.0
        self._fraction = 0.0
        self._pending = None

    def _fraction_for(self, stage, stage_done, stage_total):
        frac = 0.0
        for name in self._order:
            if name == stage:
                if stage_total:
                    frac += self.weights[name] * min(
                        1.0, stage_done / stage_total)
                break
            frac += self.weights[name]
        return min(1.0, frac)

    def advance(self, stage, stage_done, stage_total, current="",
                source=None, force=False):
        """One more photo finished `stage` (stage_done of stage_total)."""
        self._fraction = max(
            self._fraction,
            self._fraction_for(stage, stage_done, stage_total))
        self._pending = (stage, stage_done, stage_total, current,
                         source)
        now = time.time()
        last = stage_total and stage_done >= stage_total
        if force or last or stage_done == 1 \
                or now - self._last_flush >= self.throttle_sec:
            self.flush(now=now)

    def heartbeat(self, stage, stage_done, stage_total, current="",
                  source=None):
        """Starting a photo: show its name + fresh activity time,
        without counting it as done. Throttled like advance()."""
        self._pending = (stage, stage_done, stage_total, current,
                         source)
        now = time.time()
        if now - self._last_flush >= self.throttle_sec:
            self.flush(now=now)

    def flush(self, now=None):
        if self._pending is None:
            return
        stage, stage_done, stage_total, current, source = self._pending
        self._last_flush = now or time.time()
        label = self.STAGE_LABELS.get(stage, stage)
        self.job.set_progress(
            phase="שלב 3: סריקה עמוקה בצ'אנקים ברקע",
            chunk=(f"{self.chunk_label} · בתוך הצ'אנק: {label} "
                   f"{stage_done:,}/{stage_total:,}"),
            chunk_done=stage_done, chunk_total=stage_total,
            source=source,
            current=current or None,
            done=self.done0 + self._fraction * self.chunk_total,
            total=self.total,
            done_cost=self.done_cost0 + self._fraction * self.chunk_cost,
            total_cost=self.total_cost)


def changes_summary(stats) -> str:
    """One Hebrew line: what the change-check actually found."""
    parts = [f"{stats.get('new', 0):,} חדשות",
             f"{stats.get('changed', 0):,} שונו",
             f"{stats.get('unchanged', 0):,} ללא שינוי"]
    if stats.get("returned"):
        parts.append(f"{stats['returned']:,} חזרו")
    if stats.get("missing"):
        parts.append(f"{stats['missing']:,} נעלמו מהמקור (הוסתרו, לא נמחקו)")
    if stats.get("errors"):
        parts.append(f"{stats['errors']:,} שגיאות")
    return " · ".join(parts)


class Gallery:
    def __init__(self, db_path: Path, trash_dir: Path):
        self.db_path = Path(db_path)
        self.trash_dir = Path(trash_dir)
        self.token = secrets.token_urlsafe(24)
        self.jobs = {}
        self._jobs_lock = threading.Lock()
        self.thumb_dir = self.db_path.parent / "thumbs"
        self.thumb_dir.mkdir(parents=True, exist_ok=True)
        self.on_shutdown = None      # set by run_web (no console needed)
        self.on_restart = None       # set by run_web (update restart)
        Index(self.db_path)          # create schema up-front
        self._bg_seen = set()        # serials seen charging/wifi
        self._bg_last_mdns = 0.0
        threading.Thread(target=self._phone_background_watcher,
                         daemon=True).start()

    # ------------------------------------------------------------ data
    def _index(self):
        return Index(self.db_path)

    def _people(self):
        from .people import People
        return People(self.db_path)

    def photo_dict(self, p, people_map, dup_group=None, reason=""):
        eff = p.effective_source()
        synced = p.synced_source()
        from .origin import app_for_path, classify_path
        if p.source.startswith("adb:"):
            origin = {"kind": "phone",
                      "label": source_label(p.source), "app": ""}
        elif is_cloud_source(p.source) and p.cloud_id:
            origin = {"kind": "cloud_api",
                      "label": f"☁️ ענן (API) · {source_label(eff)}",
                      "app": ""}
        elif p.source == "google-photos-takeout":
            origin = {"kind": "takeout", "label": "🌈 עותק Takeout",
                      "app": ""}
        else:
            origin = classify_path(p.path)
        from .core import is_cloud_placeholder
        from .origin import is_active_synced_path
        local_path = Path(p.path)
        try:
            local_exists = local_path.exists()
        except OSError:
            local_exists = False
        try:
            placeholder = bool(local_exists and is_cloud_placeholder(local_path))
        except Exception:
            placeholder = False
        try:
            active_synced = bool(is_active_synced_path(local_path))
        except Exception:
            active_synced = False
        cloud_only = bool(placeholder or active_synced or
                          (p.cloud_id and not local_exists) or
                          (synced and not local_exists) or
                          ((is_cloud_source(eff) or eff in
                            ("icloud", "samsung"))
                           and not local_exists))
        preview_label = ("☁️ בענן בלבד — התמונה לא ירדה למחשב. "
                         "כדי לראות אותה, אשר סריקת ענן דרך ה-API "
                         "או פתח אותה בשירות הענן.") if cloud_only else ""
        sw_reason = software_reason(p)
        tags = [{"tag": t["tag"], "score": t.get("score", 0)}
                for t in p.tags]
        if sw_reason and SOFTWARE_TAG not in [t["tag"] for t in tags]:
            tags.append({"tag": SOFTWARE_TAG, "score": 0.9})
        return {
            "path": p.path,
            "name": Path(p.path).name,
            "folder": str(Path(p.path).parent),
            "size": p.size, "mtime": p.mtime,
            "width": p.width, "height": p.height,
            "source": eff,
            # synced-folder copy: badge says the cloud, not plain pc
            "source_label": (SYNCED_SOURCE_LABELS.get(synced)
                             if synced and not p.cloud_id
                             else source_label(eff)),
            "synced_source": synced,
            "origin_kind": origin["kind"],
            "origin_label": origin["label"],
            "origin_app": origin.get("app", ""),
            "is_software": bool(sw_reason),
            "software_reason": sw_reason,
            "tags": tags,
            "people": sorted(set(list(p.people) +
                                 people_map.get(p.path, []))),
            "caption": p.caption or "",
            "remote_path": p.remote_path or "",
            "cloud_id": p.cloud_id or "",
            "dup_group": dup_group, "reason": reason,
            "cloud_only": cloud_only,
            "preview_kind": "cloud" if cloud_only else "image",
            "preview_label": preview_label,
            "thumb": ("" if cloud_only else
                      f"/api/thumb?path={quote(p.path)}&t={self.token}"),
            "image": ("" if cloud_only else
                      f"/api/image?path={quote(p.path)}&t={self.token}"),
        }

    def state(self, q="", source="", category="", person="", view="all",
              sort="new", offset=0, limit=PAGE_SIZE, show_software=False):
        index = self._index()
        people = self._people()
        photos = index.all()
        missing_count = index.count(include_missing=True) - len(photos)
        people_map = people.all_map()

        # Software/project images (SDK icons, .codex skills, site
        # assets, dev screenshots) are a separate bucket: hidden
        # from the personal gallery by default, shown only via the
        # toggle, its category, or an explicit search. Personal first.
        software = [p for p in photos if is_software_photo(p)]
        personal = [p for p in photos if not is_software_photo(p)]
        explicit_software = (
            show_software or view == "software"
            or category == SOFTWARE_TAG
            or any(w in (q or "") for w in
                   ("תוכנה", "פרויקט", "software", "project")))
        universe = photos if explicit_software else personal

        sources = Counter(p.effective_source() for p in universe)
        cat_counts = Counter(t for p in personal for t in p.tag_names())
        cat_counts[SOFTWARE_TAG] = len(software)
        groups = duplicate_groups(universe)
        recs = delete_recommendations(universe)
        dup_paths = {p.path for g in groups for p in g}

        # ---- filter pipeline
        result = universe
        reason_map, group_map = {}, {}
        if view == "software":
            result = list(software)
            for p in result:
                reason_map[p.path] = ("לטיפול בסוף · "
                                      + software_reason(p))
        elif view == "duplicates":
            result = []
            for gi, group in enumerate(groups, 1):
                keep = max(group, key=lambda p: (
                    not is_software_photo(p), p.width * p.height, p.size))
                for p in group:
                    group_map[p.path] = gi
                    reason_map[p.path] = ("העותק המומלץ לשמירה"
                                          if p.path == keep.path
                                          else "עותק כפול")
                    result.append(p)
        elif view == "recommend":
            result = []
            for rec in recs:
                reason_map[rec["photo"].path] = rec["reason"]
                result.append(rec["photo"])
        if source:
            result = [p for p in result
                      if p.effective_source() == source]
        if category:
            result = [p for p in result if category in p.tag_names()]
        if person:
            result = [p for p in result
                      if person in p.people
                      or person in people_map.get(p.path, [])]
        if q:
            result = search(result, q, people_map=people_map)

        # personal first, software last, inside the chosen sort
        if sort == "old":
            result.sort(key=lambda p: (is_software_photo(p), p.mtime))
        elif sort == "big":
            result.sort(key=lambda p: (is_software_photo(p), -p.size))
        elif sort == "name":
            result.sort(key=lambda p: (is_software_photo(p),
                                       Path(p.path).name.lower()))
        elif view == "duplicates":
            result.sort(key=lambda p: (group_map.get(p.path, 0), -p.size))
        elif view == "recommend":
            pass  # delete_recommendations already puts software last
        else:
            result.sort(key=lambda p: (is_software_photo(p), -p.mtime))

        total = len(result)
        page = result[offset:offset + limit]
        return {
            "total_index": len(photos),
            "missing_count": missing_count,
            "count_explanation": (
                f"הספירה יכולה לרדת בלי ששום תמונה נמחקה: "
                f"{missing_count:,} תמונות מסומנות כנעלמות מהמקור "
                f"(הוסתרו, נשמרות בזיכרון, ויחזרו אם הקובץ יחזור). "
                f"תמונות תוכנה מוסתרות בנפרד כברירת מחדל."
                if missing_count else
                "הספירה מציגה תמונות אישיות; תוכנה מוסתרת כברירת "
                "מחדל, ונעלמות מהמקור מוסתרות בלי להימחק."),
            "total": total,
            "offset": offset,
            "has_more": offset + limit < total,
            "show_software": bool(explicit_software),
            "photos": [self.photo_dict(p, people_map,
                                       dup_group=group_map.get(p.path),
                                       reason=reason_map.get(p.path, ""))
                       for p in page],
            "sources": [{"id": s, "label": source_label(s), "count": n}
                        for s, n in sources.most_common()],
            "categories": (
                [{"name": c, "count": cat_counts.get(c, 0)}
                 for c in CATEGORIES]
                + [{"name": c, "count": n} for c, n in
                   cat_counts.most_common()
                   if c not in CATEGORIES and n > 0][:40]),
            "people": people.list_people(),
            "queue": self._queue().counts(),
            "stats": {
                "photos": len(personal),
                "personal": len(personal),
                "software": len(software),
                "bytes": sum(p.size for p in universe),
                "dup_groups": len(groups),
                "dup_copies": len(dup_paths),
                "recommend": len(recs),
                "sources": len(sources),
                "missing": missing_count,
            },
        }

    # ------------------------------------------------------------ images
    def _indexed(self, path):
        index = self._index()
        row = index.db.execute("SELECT path FROM photos WHERE path=?",
                               (path,)).fetchone()
        return bool(row)

    def thumb_bytes(self, path, width=480):
        """Cached JPEG thumbnail (Pillow). Falls back to original file.
        Never opens a cloud placeholder / synced-folder file: that
        would download it from the cloud just to show a thumbnail."""
        from .core import is_cloud_placeholder
        from .origin import is_active_synced_path
        p = Path(path)
        if is_active_synced_path(p) or is_cloud_placeholder(p):
            return None, None
        if not self._indexed(path) or not p.exists():
            return None, None
        key = hashlib.sha1(
            f"{path}|{p.stat().st_mtime}|{width}".encode()).hexdigest()
        cached = self.thumb_dir / f"{key}.jpg"
        if cached.exists():
            return cached.read_bytes(), "image/jpeg"
        try:
            from PIL import Image, ImageOps
            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((width, width))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=82)
                data = buf.getvalue()
            cached.write_bytes(data)
            return data, "image/jpeg"
        except Exception:
            mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
            if mime.startswith("image/"):
                return p.read_bytes(), mime
            return None, None

    def image_bytes(self, path, width=1920):
        """Large preview: resized copy when huge, else the original."""
        from .core import is_cloud_placeholder
        from .origin import is_active_synced_path
        p = Path(path)
        if is_active_synced_path(p) or is_cloud_placeholder(p):
            return None, None
        if not self._indexed(path) or not p.exists():
            return None, None
        mime = mimetypes.guess_type(str(p))[0] or ""
        try:
            from PIL import Image, ImageOps
            with Image.open(p) as im:
                if max(im.size) <= width and mime in ("image/jpeg",
                                                      "image/png",
                                                      "image/webp",
                                                      "image/gif"):
                    return p.read_bytes(), mime
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((width, width))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=90)
                return buf.getvalue(), "image/jpeg"
        except Exception:
            if mime.startswith("image/"):
                return p.read_bytes(), mime
            return None, None

    # ------------------------------------------------------------ actions
    def tag_person(self, paths, name):
        people = self._people()
        n = people.tag_paths(paths, name)
        return {"tagged": n, "name": name}

    def delete(self, paths, everywhere=False, permanent=False):
        """Approved deletion. Local -> trash (or permanent); optionally
        also phone (ADB) and Drive/OneDrive copies of the same image."""
        index = self._index()
        photos = index.all()
        by_path = {p.path: p for p in photos}
        targets = [by_path[p] for p in paths if p in by_path]
        copies = targets
        if everywhere:
            hashes = {p.sha256 for p in targets if p.sha256}
            copies = [p for p in photos if p.sha256 in hashes] or targets
        log = []
        if everywhere:
            from . import cloud
            for p in copies:
                eff = p.effective_source()
                if p.source.startswith("adb:") and p.remote_path:
                    serial = p.source.split(":", 1)[1]
                    log += adb_delete(serial, [p.remote_path], approved=True)
                service, account_id = parse_cloud_source(eff)
                if service and p.cloud_id:
                    # Delete through THIS copy's account only.
                    log.append(cloud.delete_copy(
                        service, p.cloud_id, approved=True,
                        account_id=account_id,
                        permanent=permanent))
                elif p.synced_source():
                    # Synced-folder copy: removing the local file
                    # (below, to trash/permanent) makes the sync
                    # client delete the online copy too.
                    log.append(
                        f"{source_label(eff)}: העותק המסונכרן יימחק "
                        f"עם הקובץ המקומי ויתפשט לענן: {p.path}")
                if p.source == "google-photos-takeout":
                    log.append("Google Photos: אין מחיקת API — מחק ידנית "
                               "ב-photos.google.com")
        from .origin import deletion_preview
        preview = deletion_preview([p.path for p in targets],
                                   photos, everywhere=everywhere)
        log += preview["survives"] + preview["spreads"]
        result = delete_files([p.path for p in copies], self.trash_dir,
                              approved=True, permanent=permanent)
        index.remove(result["deleted"])
        return {"deleted": len(result["deleted"]),
                "copies": len(copies), "log": log + result["log"],
                "origin_preview": preview}

    def origin_map(self, path):
        from .origin import build_origin_map
        index = self._index()
        photos = index.all()
        target = next((p for p in photos if p.path == path), None)
        if target is None:
            return {"error": "התמונה לא באינדקס"}
        return build_origin_map(target, photos)

    def delete_preview(self, paths, everywhere=False):
        from .origin import deletion_preview
        return deletion_preview(paths, self._index().all(),
                                everywhere=everywhere)

    def restore(self):
        return {"log": restore_trash(self.trash_dir)}

    def reveal(self, path):
        if not self._indexed(path):
            return {"error": "הקובץ לא באינדקס"}
        p = Path(path)
        try:
            if sys.platform.startswith("win"):
                popen_hidden(["explorer", "/select,", str(p)])
            elif sys.platform == "darwin":
                popen_hidden(["open", "-R", str(p)])
            else:
                popen_hidden(["xdg-open", str(p.parent)])
            return {"ok": True}
        except Exception as e:
            return {"error": str(e)}

    def sources_report(self):
        from . import computer
        from .sources import discover_all
        devices, adb_err = adb_devices()
        from .sources import adb_status
        report = discover_all(serial=devices[0] if devices else "")
        roots, _, _, info = computer.pc_roots()
        from .origin import classify_folder
        for folder in report.get("local_folders", []):
            folder["origin"] = classify_folder(folder["path"])
        for folder in info["user_folders"]:
            if folder["exists"]:
                folder["origin"] = classify_folder(folder["path"])
        adb = adb_status()
        from .sources import phones_state
        phones = phones_state()
        return {"devices": devices, "phones": phones,
                "adb_installed": adb["found"],
                "adb_path": adb["path"], "adb_source": adb["source"],
                "adb_searched": adb["searched"],
                "adb_error": adb_err, "report": report,
                "drives": info["drives"],
                "user_folders": info["user_folders"],
                "roots": [str(r) for r in roots]}

    # ------------------------------------------------ cloud accounts 2.0.0
    def cloud_accounts(self):
        """Prominent accounts screen state + auto-popup decision.

        Detection is metadata only: indexed copies per cloud source,
        active synced folders on this PC, and unavailable cloud
        sources from the last discovery plan. Connecting/discovery
        never downloads a cloud photo to the computer."""
        from . import cloud
        detected = {}
        try:
            counts = Counter(p.effective_source()
                             for p in self._index().all())
        except Exception:
            counts = Counter()
        for source_id, label in (("google-drive", "Google Drive"),
                                 ("onedrive", "OneDrive"),
                                 ("dropbox", "Dropbox"),
                                 ("icloud", "iCloud"),
                                 ("samsung", "Samsung")):
            total = sum(n for src, n in counts.items()
                        if src == source_id
                        or src.startswith(source_id + ":"))
            if total:
                detected[source_id] = (
                    f"יש {total:,} תמונות מהמקור הזה "
                    "כבר באינדקס")
        if counts.get("google-photos-takeout"):
            detected["google-photos"] = (
                f"יובאו {counts['google-photos-takeout']:,} תמונות "
                "מ-Takeout")
        try:
            from .origin import classify_folder
            from .sources import discover_local_sync_folders
            for folder in discover_local_sync_folders():
                origin = classify_folder(folder["path"])
                provider = origin.get("provider") or ""
                if origin.get("kind") == "synced_active" and provider:
                    detected.setdefault(
                        provider,
                        f"זוהתה תיקייה מסונכרנת פעילה: {folder['path']} "
                        "(לא נסרקת דרך המחשב, כדי לא להוריד מהענן)")
        except Exception:
            pass
        try:
            plan = (self._queue().load_plan() or {}).get("plan") or {}
            for item in plan.get("unavailable", []):
                provider = item.get("provider") or item.get("source")
                if provider in cloud.PROVIDER_BY_ID:
                    detected.setdefault(provider, item.get("reason", ""))
        except Exception:
            pass
        state = cloud.accounts_state(detected)
        # Indexed copies of a specific account that is no longer
        # connected need attention even if another account of the
        # same service is connected.
        connected_sources = {
            a["source_id"] for prov in state["providers"]
            for a in prov.get("accounts", []) if a["connected"]}
        provider_by_source = {"google-drive": "google-drive",
                              "onedrive": "onedrive",
                              "dropbox": "dropbox"}
        for src, n in counts.items():
            service, account_id = parse_cloud_source(src)
            if service and account_id != "main" and \
                    src not in connected_sources:
                provider_id = provider_by_source[src.split(":")[0]]
                for prov in state["providers"]:
                    if prov["id"] == provider_id:
                        prov["needs_attention"] = True
                        prov["detected"] = True
                        prov["detected_evidence"] = (
                            f"יש {n:,} תמונות באינדקס מחשבון "
                            f"{account_id} שכבר לא מחובר — חבר "
                            "אותו שוב או הוסף חשבון נוסף.")
                if provider_id not in state["attention"]:
                    state["attention"].append(provider_id)
        settings = load_settings(self.db_path)
        snoozed_until = float(settings.get("cloud_prompt_snoozed_until")
                              or 0)
        state["prompt"] = bool(state["attention"]) and \
            time.time() > snoozed_until
        state["snoozed_until"] = snoozed_until
        from .sources import phones_state
        state["phones"] = phones_state()
        state["adb"] = state["phones"]["adb"]
        return state

    def phones_state(self, force_search=False):
        from .sources import phones_state
        state = phones_state(force_search=force_search)
        settings = load_settings(self.db_path)
        state["settings"] = {
            k: settings[k] for k in
            ("phone_keep_awake", "phone_background_sync",
             "phone_background_night_only")}
        state["background_last"] = settings["phone_background_last"]
        return state

    def phone_mdns_connect(self):
        from .sources import adb_mdns_connect
        result = adb_mdns_connect(log=lambda *_: None)
        state = self.phones_state(force_search=True)
        state["mdns"] = result
        return state

    def _phone_background_watcher(self):
        """2.3.0 background sync: screen off/locked is fine.

        Every minute, only if the user turned it on: rediscover
        paired Wi-Fi ADB phones at home (mDNS), and when a ready
        phone is charging and/or on Wi-Fi, pull only new/changed
        photos incrementally. No keep-awake unless separately on.
        """
        while True:
            time.sleep(60)
            try:
                settings = load_settings(self.db_path)
                if not settings["phone_background_sync"]:
                    continue
                if any(j.status == "running"
                       for j in self.jobs.values()):
                    continue
                from .sources import (adb_mdns_connect,
                                      background_sync_decision,
                                      phones_state)
                if time.time() - self._bg_last_mdns > 300:
                    self._bg_last_mdns = time.time()
                    adb_mdns_connect(log=lambda *_: None)
                phones = phones_state()
                hour = time.localtime().tm_hour
                last = dict(settings["phone_background_last"])
                seen_now = set()
                for dev in phones["devices"]:
                    if not dev["ready"]:
                        continue
                    trigger = bool(dev.get("charging")) or \
                        dev.get("connection") == "Wi-Fi"
                    if trigger:
                        seen_now.add(dev["serial"])
                    newly = trigger and \
                        dev["serial"] not in self._bg_seen
                    ok, _why = background_sync_decision(
                        dev, hour=hour,
                        night_only=settings[
                            "phone_background_night_only"],
                        last_run=float(last.get(dev["serial"]) or 0),
                        now=time.time(), newly_seen=newly)
                    if not ok:
                        continue
                    result = self.start_job("phone", {
                        "serial": dev["serial"],
                        "background_sync": True,
                        "keep_awake": settings["phone_keep_awake"]})
                    if result.get("job"):
                        last[dev["serial"]] = time.time()
                        save_settings(self.db_path, {
                            "phone_background_last": last})
                    break  # one phone at a time; next minute next
                self._bg_seen = seen_now
            except Exception:
                continue

    def phone_connect_wifi(self, address, pair_address="",
                           pair_code=""):
        from .sources import adb_connect_wifi
        try:
            return adb_connect_wifi(address, pair_address, pair_code)
        except ValueError as e:
            return {"error": str(e)}

    def cloud_save_config(self, service, client_id, client_secret=""):
        from . import cloud
        try:
            result = cloud.save_config(service, client_id, client_secret)
        except ValueError as e:
            return {"error": str(e)}
        return {**result, **self.cloud_accounts()}

    def cloud_connect(self, service, mode="regular",
                      account_id="", add=False):
        from . import cloud
        if service not in cloud.OAUTH_SERVICES:
            return {"error": "לשירות הזה אין חיבור OAuth חיצוני — "
                             "ראה את ההוראות בכרטיס שלו במסך החשבונות"}
        # The web UI/API sends mode explicitly. Regular is the normal
        # rclone browser connection and needs no Client ID; only the
        # folded advanced route requires the user's own configuration.
        mode = "advanced" if mode == "advanced" else "regular"
        if mode == "advanced":
            cfg = cloud.load_config().get(service) or {}
            if not cfg.get("client_id"):
                return {"error": "קודם השלם את ההגדרה החד-פעמית בכרטיס "
                                 "השירות (Client ID), שמור, ואז לחץ חבר",
                        "needs_setup": True, "service": service}
        return self.start_job(
            f"cloud_auth_{service}",
            {"mode": mode, "account_id": account_id or "",
             "add": bool(add)})

    def cloud_disconnect(self, service, account_id=""):
        from . import cloud
        try:
            result = cloud.disconnect(service,
                                      account_id or None)
        except ValueError as e:
            return {"error": str(e)}
        return {**result, **self.cloud_accounts()}

    def cloud_rename(self, service, account_id, label):
        from . import cloud
        try:
            account = cloud.rename_account(service, account_id,
                                           label)
        except ValueError as e:
            return {"error": str(e)}
        return {"account": account, **self.cloud_accounts()}

    def cloud_dismiss_prompt(self, days=7):
        until = time.time() + max(1, int(days or 7)) * 86400
        save_settings(self.db_path,
                      {"cloud_prompt_snoozed_until": until})
        return {"ok": True, "snoozed_until": until}

    def _sync_background_job(self, job):
        """Mirror persistent bg_jobs progress into the UI job.
        Works after window/server close+reopen: state is in DB,
        workers are separate processes (2.4.0)."""
        from . import background
        states = [background.job_state(self.db_path, i)
                  for i in job.bg_ids]
        states = [x for x in states if x]
        if not states:
            return job
        cur = next((x for x in states
                    if x["status"] in ("pending", "running")),
                   states[-1])
        total = sum(x["total"] for x in states)
        done = sum(x["done"] for x in states)
        job.workers = cur.get("workers_alive") or cur.get("workers") or 0
        job.device = cur.get("device") or ""
        job.measured_rate = cur.get("rate") or None
        job.paused = bool(cur.get("paused"))
        phase = ("שלב מהיר: איכות + חיות/אובייקטים/גוף (באצוות)"
                 if cur["phase"] == "fast" else
                 "שלב כבד: OCR + צניעות")
        job.set_progress(
            phase=f"רקע אמיתי · {phase} · אפשר לסגור חלון",
            done=done, total=total or None, found=total,
            current=cur.get("current") or None)
        job.last_activity = cur.get("heartbeat") or time.time()
        if all(x["status"] in ("done", "cancelled", "error")
               for x in states):
            tagged = sum(x["tagged"] for x in states)
            skipped = sum(x["skipped"] for x in states)
            cancelled = any(x["status"] == "cancelled"
                            for x in states)
            job.finish("done",
                       ("תיוג רקע נעצר לבקשתך; מה שסומן נשמר וימשיך "
                        "מהזיכרון בהרצה הבאה." if cancelled else
                        f"תיוג רקע הסתיים: {tagged:,} תמונות קיבלו "
                        f"תגים · {skipped:,} דולגו מהזיכרון."))
        return job

    def _background_job_obj(self, bg_ids):
        job = Job("engines", "תיוג במנועים מקומיים — ברקע", {})
        job.background = True
        job.bg_ids = list(bg_ids)
        job.id = f"bg-{bg_ids[0]}" if bg_ids else job.id
        with self._jobs_lock:
            self.jobs[job.id] = job
        return self._sync_background_job(job)

    def active_job(self):
        """Latest running (or just-finished) job, so a page refresh
        mid-scan re-attaches to the live progress panel. Background
        tagging re-attaches from DB even after server restart."""
        with self._jobs_lock:
            jobs = sorted(self.jobs.values(), key=lambda j: j.started)
        for job in reversed(jobs):
            if getattr(job, "background", False) and \
                    job.status == "running":
                self._sync_background_job(job)
            if job.status == "running":
                return job.as_dict()
        try:
            from . import background
            state = background.job_state(self.db_path)
            if state and state["status"] in ("pending", "running"):
                # find the pair: fast+heavy created together
                job = self._background_job_obj([state["id"]])
                # widen to pair ids via created window in DB
                import sqlite3
                db = sqlite3.connect(str(self.db_path))
                ids = [r[0] for r in db.execute(
                    "SELECT id FROM bg_jobs WHERE kind='engines' AND "
                    "created>=? AND created<? ORDER BY id",
                    (state["created"] - 5, state["created"] + 5))]
                db.close()
                if ids:
                    job.bg_ids = ids
                    self._sync_background_job(job)
                return job.as_dict()
        except Exception:
            pass
        if jobs and time.time() - (jobs[-1].finished or 0) < 120:
            return jobs[-1].as_dict()
        return None

    # Heavy = writes index / long scan; one at a time, rest queue.
    # Interactive = user approves and waits in browser (cloud
    # connect, installs): ALWAYS starts immediately in parallel,
    # even mid-scan/tagging. Background engines are separate
    # processes and never block anything (2.4.0).
    HEAVY_KINDS = {"scan_pc", "scan_folder", "phone",
                   "cloud_drive", "cloud_onedrive",
                   "cloud_dropbox", "takeout", "discover",
                   "deep", "faces", "cluster"}
    INTERACTIVE_KINDS = {"engine-install", "adb-install"}

    def active_jobs(self):
        """All queued/running jobs (+ just finished), for the
        multi-job strip: user sees queue, not one blocking job."""
        with self._jobs_lock:
            jobs = sorted(self.jobs.values(), key=lambda j: j.started)
        out = []
        for job in jobs:
            if getattr(job, "background", False) and \
                    job.status == "running":
                self._sync_background_job(job)
            if job.status in ("queued", "running") or \
                    time.time() - (job.finished or 0) < 120:
                out.append(job.as_dict())
        if not any(j["status"] in ("queued", "running")
                   for j in out):
            try:
                from . import background
                state = background.job_state(self.db_path)
                if state and state["status"] in ("pending",
                                                  "running"):
                    active = self.active_job()
                    if active:
                        out.append(active)
            except Exception:
                pass
        return out

    def _launch(self, job, options):
        job.status = "running"
        job.started = time.time()
        job.last_activity = job.started
        threading.Thread(target=self._run_job,
                         args=(job, options or {}),
                         daemon=True).start()

    def _pump_queue(self):
        """Start next queued heavy job when the slot frees."""
        with self._jobs_lock:
            heavy_running = any(
                j.status == "running" and j.kind in self.HEAVY_KINDS
                for j in self.jobs.values())
            if heavy_running:
                return
            nxt = next((j for j in sorted(
                self.jobs.values(), key=lambda x: x.started)
                if j.status == "queued"), None)
        if nxt is not None:
            nxt.say("התור התפנה — מתחיל לבד ברקע.")
            self._launch(nxt, nxt.options)

    def background_state(self):
        from . import background
        state = background.job_state(self.db_path)
        return {"job": state,
                "workers": background.worker_count(),
                "gpu": background.gpu_available(),
                "scheduled_task": background.scheduled_task_state()}

    # ------------------------------------------------ pipeline 1.6.0
    def _queue(self):
        from .pipeline import WorkQueue
        return WorkQueue(self.db_path)

    def _indexed_sources(self):
        """{source_id: count} already in the gallery index.

        2.2.1: the approval dialog must never look like the gallery
        is empty just because one discovery returned 0 -- it shows
        what is already indexed (e.g. 2,803 photos) alongside."""
        counts = {}
        try:
            for photo in self._index().existing_map().values():
                if photo.missing:
                    continue
                src = photo.effective_source()
                counts[src] = counts.get(src, 0) + 1
        except Exception:
            pass
        return [{"id": src, "label": source_label(src), "count": n}
                for src, n in sorted(counts.items(),
                                     key=lambda kv: -kv[1])]

    def plan_state(self):
        queue = self._queue()
        saved = queue.load_plan()
        counts = queue.counts()
        indexed = self._indexed_sources()
        indexed_total = sum(s["count"] for s in indexed)
        if not saved:
            return {"plan": None, "approved": [], "queue": counts,
                    "indexed_total": indexed_total,
                    "indexed_sources": indexed}
        plan = saved["plan"]
        return {"plan": {k: plan.get(k) for k in
                         ("created", "scope", "summary", "sources",
                          "unavailable", "last_empty_discovery",
                          "indexed_total", "indexed_sources")},
                "approved": saved["approved"], "queue": counts,
                "indexed_total": indexed_total,
                "indexed_sources": indexed}

    def _discover(self, job, options):
        """Stage 1: locate every photo in every source, metadata
        only. No file opened/hashed/downloaded/tagged."""
        from .pipeline import priority_tier, summarize_items
        # 2.2.1: normalize scope aliases. An unrecognized scope used
        # to match NO source block and produce a silent 0-photo plan
        # with an empty approval dialog.
        scope = str(options.get("scope") or "all").strip().lower()
        scope = {"pc": "scan_pc", "computer": "scan_pc",
                 "adb": "phone", "phones": "phone",
                 "folder": "scan_folder",
                 "google-drive": "cloud_drive",
                 "google": "cloud_drive", "drive": "cloud_drive",
                 "onedrive": "cloud_onedrive",
                 "microsoft": "cloud_onedrive",
                 "dropbox": "cloud_dropbox"}.get(scope, scope)
        if scope not in ("all", "scan_pc", "phone", "scan_folder",
                         "takeout", "cloud_drive", "cloud_onedrive",
                         "cloud_dropbox"):
            job.say(f"⚠️ היקף איתור לא מוכר ({scope}) — מאתר בכל "
                    "המקורות במקום להחזיר רשימה ריקה")
            scope = "all"
        items, unavailable = [], []
        index = self._index()
        existing = index.existing_map()
        existing_norm = {os.path.normcase(os.path.abspath(k)): v
                         for k, v in existing.items()}
        now = time.time()

        def add(path, source, size, mtime, remote_path="", cloud_id=""):
            items.append({
                "path": str(path), "source": source,
                "remote_path": remote_path, "cloud_id": cloud_id,
                "size": int(size or 0), "mtime": float(mtime or 0),
                "tier": priority_tier(path, mtime, source, now=now)})

        if scope in ("all", "scan_pc", "pc"):
            from . import computer
            job.set_progress(phase="שלב 1: מאתר תמונות במחשב (מטא-דאטה בלבד)",
                             source="💻 המחשב", done=0, total=None)
            roots, excluded, include_norm, _info = computer.pc_roots(
                user_only=bool(options.get("user_only")),
                drives=options.get("drives") or None,
                include=options.get("include") or None,
                exclude=options.get("exclude") or None)
            pc_stats = {}
            for path, st in computer.iter_pc_entries(
                    roots, excluded, include_norm,
                    include_videos=bool(options.get("videos")),
                    stats=pc_stats):
                # Synced folders are excluded inside iter_pc_entries:
                # they are NEVER scanned via the PC (that downloads
                # every photo). Cloud API only, separately approved.
                add(path, "pc", st.st_size, st.st_mtime)
                if len(items) % 1000 == 0:
                    job.set_progress(done=len(items), found=len(items),
                                     current=str(path))
            job.say(f"מחשב: אותרו {len(items):,} תמונות (בלי לפתוח אף אחת)")
            if not items:
                unavailable.append({
                    "source": "pc", "label": "💻 המחשב",
                    "action": "rescan",
                    "reason": "האיתור במחשב החזיר 0 תמונות הפעם. "
                              "התמונות שכבר בגלריה לא נמחקו ולא "
                              "הוסתרו. נסה אתר בכל המקורות שוב; "
                              "אם זה חוזר, בדוק שהכוננים מחוברים."})
            for skipped in pc_stats.get("synced_folders_skipped", []):
                job.say(f"⚠️ תיקייה מסונכרנת הוחרגה מסריקת המחשב "
                        f"(לא נפתחה, לא הורדה): {skipped} — "
                        "תיסרק רק דרך הענן באישור נפרד")
                from .origin import provider_for_path
                unavailable.append({
                    "source": "synced-folder",
                    "provider": provider_for_path(skipped) or "",
                    "action": "connect_cloud",
                    "label": f"☁️ תיקייה מסונכרנת: {skipped}",
                    "reason": "הוחרגה מסריקת המחשב כדי לא להוריד "
                              "תמונות מהענן. חבר את החשבון במסך "
                              "☁️ חיבור חשבונות ענן ואשר את מקור "
                              "הענן בנפרד כדי לסרוק דרך ה-API."})
            if pc_stats.get("placeholder_skipped"):
                job.say(f"⚠️ דולגו {pc_stats['placeholder_skipped']:,} "
                        "קבצי cloud placeholder (Files On-Demand) "
                        "בלי לפתוח אותם")
        # 2.2.1: only walk a folder when a path was actually given.
        # Path("") is Path(".") -- the install folder -- and walking
        # it on every "all" discovery polluted/duplicated the plan.
        _folder_raw = str(options.get("folder") or
                          options.get("source") or "").strip()
        if scope in ("all", "scan_folder", "takeout") and _folder_raw:
            folder = Path(_folder_raw).expanduser()
            if folder.exists() and folder.is_dir():
                from .core import IMAGE_EXTS, VIDEO_EXTS
                exts = IMAGE_EXTS | (VIDEO_EXTS if options.get("videos")
                                     else set())
                src = "google-photos-takeout" if scope == "takeout" \
                    else "folder"
                base = len(items)
                from .origin import classify_folder, is_active_synced_path
                _sync_src = is_active_synced_path
                _origin = classify_folder(folder)
                job.say(f"מקור התיקייה: {_origin['label']} — "
                        + "; ".join(_origin["evidence"] or
                                    [_origin["delete_propagation"]]))
                if _sync_src(folder):
                    unavailable.append({
                        "source": "synced-folder",
                        "provider": _origin.get("provider") or "",
                        "action": "connect_cloud",
                        "label": f"☁️ תיקייה מסונכרנת: {folder}",
                        "reason": "לא נסרקת מקומית כדי לא להוריד "
                                  "מהענן. חבר חשבון במסך ☁️ חיבור "
                                  "חשבונות ענן ואשר מקור ענן בנפרד."})
                    job.say(f"⚠️ {folder} היא תיקייה מסונכרנת — "
                            "לא נסרקת דרך המחשב")
                for root, _dirs, files in os.walk(folder):
                    for d in list(_dirs):
                        if _sync_src(Path(root) / d):
                            from .origin import provider_for_path
                            unavailable.append({
                                "source": "synced-folder",
                                "provider": provider_for_path(
                                    Path(root) / d) or "",
                                "action": "connect_cloud",
                                "label": f"☁️ תיקייה מסונכרנת: {Path(root) / d}",
                                "reason": "הוחרגה מסריקת המחשב כדי לא "
                                          "להוריד מהענן. חבר חשבון במסך "
                                          "☁️ חיבור חשבונות ענן ואשר "
                                          "מקור ענן בנפרד."})
                    _dirs[:] = [d for d in _dirs
                                if not _sync_src(Path(root) / d)]
                    if _sync_src(root):
                        continue
                    for name in files:
                        if Path(name).suffix.lower() in exts:
                            fp = Path(root) / name
                            try:
                                st = fp.stat()
                            except OSError:
                                continue
                            add(fp, src, st.st_size, st.st_mtime)
                job.say(f"{folder}: אותרו {len(items)-base:,} תמונות")
            elif scope in ("scan_folder", "takeout"):
                raise ValueError(f"התיקייה לא קיימת: {folder}")
        if scope in ("all", "phone"):
            # 2.2.0: EVERY ready phone, each adb:<serial> source;
            # unauthorized/offline phones are shown with what to
            # do, never silently skipped. options.serial = one.
            from .sources import phones_state
            phones = phones_state()
            wanted_serial = str(options.get("serial") or "")
            ready = [d for d in phones["devices"] if d["ready"]
                     and (not wanted_serial
                          or d["serial"] == wanted_serial)]
            for dev in phones["devices"]:
                if dev["ready"] or (wanted_serial
                                    and dev["serial"]
                                    != wanted_serial):
                    continue
                unavailable.append({
                    "source": dev["source_id"], "label":
                    f"📱 {dev['label']} ({dev['serial']})",
                    "reason": f"{dev['state_label']}. "
                              f"{dev['action']}",
                    "action": "connect_phone"})
            if ready:
                from .sources import (PhoneKeepAwake,
                                      adb_phone_inventory,
                                      adb_phone_metadata,
                                      wait_for_phone_unlock)
                for dev in ready:
                    serial = dev["serial"]
                    label = f"📱 {dev['label']}"
                    try:
                        job.set_progress(
                            phase="שלב 1: מאתר תמונות בטלפון "
                                  "(רשימה בלבד)",
                            source=label, total=None)
                        keep_awake = bool(options.get("keep_awake")) or \
                            load_settings(self.db_path)[
                                "phone_keep_awake"]
                        if dev.get("locked"):
                            job.say(f"{label}: המסך נעול — מנסה "
                                    "סריקת רקע בלי לפתוח מסך "
                                    "(ADB מורשה).")
                        with PhoneKeepAwake(serial,
                                            enabled=keep_awake,
                                            log=job.say):
                            remote = adb_phone_inventory(
                                serial,
                                include_videos=bool(
                                    options.get("videos")),
                                log=job.say)
                            if not remote and dev.get("locked"):
                                # Before first unlock after reboot
                                # (or OEM block): wait + auto-resume.
                                ok, _power = wait_for_phone_unlock(
                                    serial, log=job.say,
                                    should_cancel=lambda:
                                        job.cancelled)
                                if ok:
                                    remote = adb_phone_inventory(
                                        serial,
                                        include_videos=bool(
                                            options.get("videos")),
                                        log=job.say)
                        meta = adb_phone_metadata(serial, remote)
                        # Wi-Fi serials contain ':' -- invalid in a
                        # Windows folder name; sanitize the mirror
                        # folder only, source id keeps the serial.
                        safe_serial = "".join(
                            c if c.isalnum() or c in "._-" else "_"
                            for c in serial)
                        dest = (self.db_path.parent
                                / "phone_mirror" / safe_serial)
                        for rp in remote:
                            size, mtime = meta.get(rp, (0, 0))
                            add(dest / rp.lstrip("/"),
                                f"adb:{serial}", size, mtime,
                                remote_path=rp)
                        job.say(f"{label} ({serial}): אותרו "
                                f"{len(remote):,} תמונות")
                        if not remote:
                            # 2.2.1: a ready phone returning 0 must
                            # be VISIBLE in the approval dialog with
                            # what to do, never an empty list.
                            unavailable.append({
                                "source": dev["source_id"],
                                "label": f"{label} ({serial})",
                                "action": "connect_phone",
                                "reason": "הטלפון מחובר ומוכן, אבל "
                                          "האיתור החזיר 0 תמונות גם "
                                          "בסריקת רקע. אם הטלפון "
                                          "הופעל מחדש, פתח נעילה "
                                          "פעם אחת; אשר USB debugging "
                                          "אם נשאלת, ואז לחץ אתר "
                                          "שוב. התמונות שכבר בגלריה "
                                          "לא נגעו."})
                    except Exception as e:
                        reason = (f"{label} דולג בסריקה הזו: {e}. "
                                  "שאר המקורות ממשיכים כרגיל.")
                        job.say(f"⚠️ {reason}")
                        unavailable.append({
                            "source": dev["source_id"],
                            "label": label, "reason": reason,
                            "action": "connect_phone"})
            elif wanted_serial and not ready:
                reason = (f"הטלפון שבחרת ({wanted_serial}) לא מוכן "
                          "כרגע ב-ADB. חבר אותו, אשר RSA בטלפון, "
                          "ולחץ בדוק שוב במסך החשבונות והטלפונים. "
                          "שאר המקורות לא נגעו.")
                job.say(f"⚠️ {reason}")
                unavailable.append({
                    "source": f"adb:{wanted_serial}",
                    "label": f"📱 טלפון {wanted_serial}",
                    "reason": reason, "action": "connect_phone"})
            elif not any(u.get("action") == "connect_phone"
                         for u in unavailable):
                adb = phones["adb"]
                if adb["found"]:
                    reason = (f"נמצא ADB קיים במחשב: {adb['path']} "
                              f"({adb['source']}) — לא הורד כלום. "
                              "אבל לא מחובר טלפון: חבר USB, הפעל "
                              "USB debugging, אשר RSA בטלפון, או "
                              "חבר ב-Wi-Fi ADB ממסך החשבונות. "
                              "שאר המקורות ממשיכים כרגיל.")
                else:
                    reason = phones["summary"]
                job.say(f"⚠️ {reason}")
                unavailable.append({
                    "source": "phone", "label": "📱 טלפון",
                    "reason": reason, "adb_path": adb["path"],
                    "adb_source": adb["source"],
                    "action": "install_adb" if not adb["found"]
                    else "connect_phone"})
        # 2.2.0: every connected account of each service, each its
        # own source for approval. options.cloud_account_id (with
        # cloud_service) limits discovery to that one account.
        for scope_name, service, provider_id, label in (
                ("cloud_drive", "google", "google-drive",
                 "☁️ Google Drive"),
                ("cloud_onedrive", "microsoft", "onedrive",
                 "☁️ OneDrive"),
                ("cloud_dropbox", "dropbox", "dropbox",
                 "📦 Dropbox")):
            if scope not in ("all", scope_name):
                continue
            from . import cloud
            wanted_account = str(
                options.get("cloud_account_id") or "")
            wanted_service = str(options.get("cloud_service") or "")
            if wanted_account and wanted_service \
                    and wanted_service != service:
                continue  # other services handled in their own pass
            accounts = cloud.connected_accounts(service)
            if wanted_account:
                accounts = [a for a in accounts
                            if a["id"] == wanted_account]
            if not accounts:
                reason = (f"לא מחובר חשבון {label} — חבר במסך "
                          "☁️ חיבור חשבונות ענן (אפשר כמה חשבונות "
                          "במקביל). החיבור והאיתור לא מורידים "
                          "תמונות למחשב.")
                if scope == scope_name and wanted_account:
                    raise ValueError(reason)
                if scope != "all" or True:
                    unavailable.append({
                        "source": provider_id,
                        "provider": provider_id,
                        "action": "connect_cloud", "label": label,
                        "reason": reason})
                continue
            successes, failures = 0, []
            for account in accounts:
                account_id = account["id"]
                src = account["source_id"]
                acct_label = source_label(src)
                try:
                    job.set_progress(
                        phase=f"שלב 1: מאתר תמונות ב-{acct_label} "
                              "(רשימה בלבד)",
                        source=acct_label, total=None)
                    listed = cloud.list_images(
                        service, account_id, log=job.say)
                    for it in listed:
                        if service == "google":
                            fid = it["id"]
                            modified = it.get("modifiedTime")
                        elif service == "dropbox":
                            fid = it.get("id") or \
                                it.get("path_lower", "")
                            modified = it.get("server_modified") or \
                                it.get("client_modified")
                        else:
                            fid = it["id"]
                            modified = it.get(
                                "lastModifiedDateTime")
                        local = cloud.discover_local_path(
                            service, account_id, fid,
                            it.get("name") or fid)
                        add(local, src, it.get("size"),
                            cloud._iso_epoch(modified),
                            cloud_id=fid)
                    successes += 1
                    job.say(f"{acct_label}: אותרו "
                            f"{len(listed):,} תמונות")
                    if not listed:
                        # 2.2.1: a connected account listing 0 must
                        # show in the dialog (per account), not
                        # vanish into an empty source list.
                        unavailable.append({
                            "source": src, "provider": provider_id,
                            "action": "connect_cloud",
                            "label": acct_label,
                            "reason": "החשבון מחובר, אבל האיתור "
                                      "החזיר 0 תמונות מהחשבון "
                                      "הזה. בדוק במסך ☁️ חיבור "
                                      "חשבונות ענן שזה החשבון "
                                      "הנכון, ואתר שוב. תמונות "
                                      "שכבר בגלריה לא נמחקו."})
                except Exception as e:
                    failures.append((account, e))
                    unavailable.append({
                        "source": src, "provider": provider_id,
                        "action": "connect_cloud",
                        "label": acct_label,
                        "reason": f"לא זמין כרגע: {e} — בדוק את "
                                  "החשבון הזה במסך ☁️ חיבור "
                                  "חשבונות ענן. שאר החשבונות "
                                  "ממשיכים כרגיל."})
            if scope == scope_name and not successes and failures:
                raise failures[0][1]
        items.sort(key=lambda it: (it["tier"], -it["mtime"], it["path"]))
        summary = summarize_items(items, existing_norm)
        sources = []
        for src, s in sorted(summary["by_source"].items(),
                             key=lambda kv: -kv[1]["count"]):
            is_cloud = is_cloud_source(src)
            sources.append({"id": src, "label": source_label(src),
                            "cloud": is_cloud,
                            "warning": ("⚠️ מקור ענן: אישור נפרד. "
                                        "הסריקה העמוקה תוריד רק "
                                        "חדשות/שונות דרך ה-API למחשב."
                                        if is_cloud else ""),
                            **s})
        indexed = self._indexed_sources()
        indexed_total = sum(s["count"] for s in indexed)
        if not items and not unavailable:
            unavailable.append({
                "source": scope, "label": "🔎 איתור",
                "action": "rescan",
                "reason": "האיתור הזה החזיר 0 תמונות ולא נמצא מקור "
                          "זמין. התמונות שכבר בגלריה נשארות כמו "
                          "שהן. נסה אתר בכל המקורות."})
        plan = {"created": now, "scope": scope, "items": items,
                "summary": summary, "sources": sources,
                "unavailable": unavailable,
                "indexed_total": indexed_total,
                "indexed_sources": indexed,
                "options": {k: options.get(k) for k in
                            ("clip", "vlm", "faces", "allow_download",
                             "model", "device", "videos", "user_only")}}
        if not items:
            # 2.2.1: an empty discovery must NOT overwrite a good
            # previous plan (that was the empty approval dialog:
            # 0 photos, no sources, despite a full gallery). Keep
            # the previous sources approvable and record why this
            # discovery was empty, per source, for the dialog.
            queue = self._queue()
            saved = queue.load_plan()
            prev = (saved or {}).get("plan") or {}
            prev_total = (prev.get("summary") or {}).get("total") or \
                len(prev.get("items") or [])
            if prev_total:
                prev["last_empty_discovery"] = {
                    "at": now, "scope": scope,
                    "unavailable": unavailable,
                    "indexed_total": indexed_total}
                prev["indexed_total"] = indexed_total
                prev["indexed_sources"] = indexed
                queue.save_plan(prev,
                                approved=(saved or {}).get(
                                    "approved") or [])
                job.set_progress(phase="מחכה לאישור מקורות",
                                 done=0, total=0, found=0)
                return (f"האיתור הזה החזיר 0 תמונות (ראה סיבות "
                        f"בדיאלוג האישור), אבל בגלריה כבר יש "
                        f"{indexed_total:,} תמונות והן לא נגעו. "
                        f"המקורות מהאיתור הקודם ({prev_total:,} "
                        "תמונות) נשארו לאישור.")
        self._queue().save_plan(plan, approved=[])
        job.set_progress(phase="מחכה לאישור מקורות", done=len(items),
                         total=len(items), found=len(items))
        if not items:
            return (f"האיתור החזיר 0 תמונות הפעם — הסיבות לכל מקור "
                    f"מופיעות בדיאלוג האישור. בגלריה כבר יש "
                    f"{indexed_total:,} תמונות והן לא נמחקו.")
        return (f"אותרו {summary['total']:,} תמונות בכל המקורות · "
                f"{summary['new']:,} חדשות · {summary['changed']:,} שונו · "
                f"{summary['unchanged']:,} ללא שינוי. "
                "עכשיו אשר מקורות לסריקה עמוקה.")

    def approve_plan(self, sources, options=None, cloud_confirm=None):
        """Stage 2: user approves sources -> enqueue deep chunks.
        Only new/changed enter the queue; unchanged keep memory."""
        queue = self._queue()
        saved = queue.load_plan()
        if not saved:
            return {"error": "אין תוכנית גילוי. קודם אתר את כל התמונות."}
        plan = saved["plan"]
        if not plan.get("items"):
            return {"error": "אין תמונות בתוכנית האיתור האחרונה "
                             "(האיתור החזיר 0). אתר בכל המקורות "
                             "שוב — התמונות שבגלריה לא נגעו."}
        options = {**(plan.get("options") or {}), **(options or {})}
        wanted = set(sources or [])
        if not wanted:
            return {"error": "בחר לפחות מקור אחד לאישור"}
        # Separate permission per cloud source: approving the PC
        # never approves downloading from OneDrive/Drive.
        # Separate approval per ACCOUNT source (onedrive,
        # onedrive:acct-..., google-drive:acct-..., ...).
        cloud_wanted = {src for src in wanted
                        if is_cloud_source(src)}
        if cloud_wanted and not cloud_wanted.issubset(
                set(cloud_confirm or [])):
            return {"error": "מקור ענן דורש אישור נפרד: סמן במפורש "
                             "את " + ", ".join(sorted(cloud_wanted)) +
                             " כדי לאשר הורדת חדשות/שונות דרך ה-API"}
        options = {**options,
                   "cloud_approved": sorted(cloud_wanted)}
        index = self._index()
        existing = index.existing_map()
        existing_norm = {os.path.normcase(os.path.abspath(k)): v
                         for k, v in existing.items()}
        todo, unchanged, seen_paths = [], 0, set()
        for it in plan.get("items", []):
            if it["source"] not in wanted:
                continue
            seen_paths.add(os.path.normcase(
                os.path.abspath(it["path"])))
            old = existing_norm.get(os.path.normcase(
                os.path.abspath(it["path"])))
            if old is not None and old.sha256 and \
                    old.size == it["size"] and \
                    abs((old.mtime or 0) - it["mtime"]) < 0.01:
                unchanged += 1
                if old.missing:
                    old.missing = False
                    old.last_seen = time.time()
                    index.upsert_many([old])
                continue
            todo.append(it)
        # Approved complete sources: indexed files no longer listed
        # are missing (hidden, never deleted).
        listed_sources = {x.get("id") for x in plan.get("sources", [])}
        missing = []
        for old in existing.values():
            if old.missing or old.effective_source() not in wanted:
                continue
            if old.effective_source() not in listed_sources:
                continue  # skipped source cannot prove disappearance
            if os.path.normcase(os.path.abspath(old.path)) \
                    not in seen_paths:
                missing.append(old.path)
        if missing:
            index.mark_missing(missing)
        queue.enqueue(todo, options=options)
        queue.set_approved(sorted(wanted))
        counts = queue.counts()
        started = self.start_job("deep", options)
        return {"queued": len(todo), "unchanged": unchanged,
                "missing": len(missing),
                "missing_names": [Path(x).name for x in missing[:20]],
                "missing_explanation": (
                    f"הספירה ירדה ב-{len(missing):,} כי התמונות האלה "
                    f"לא נמצאו במקור שאושר ונסרק במלואו. הן לא נמחקו: "
                    f"מוסתרות, נשמרות בזיכרון עם התגים, ויחזרו לבד "
                    f"אם הקובץ יחזור למקור." if missing else
                    "אף תמונה לא סומנה כנעלמת בסריקה הזו."),
                "queue": counts,
                "job": started.get("job"), "error": started.get("error")}


    # ------------------------------------------------ update restart 1.8.0
    def _restart_state_path(self):
        return self.db_path.parent / "restart-state.json"

    def save_restart_state(self, ui_state, from_version="", to_version=""):
        """Persist UI place + running job so an update restart lands
        exactly where the user was, and a running scan resumes."""
        job = None
        with self._jobs_lock:
            running = [j for j in self.jobs.values()
                       if j.status == "running"]
        if running:
            j = sorted(running, key=lambda x: x.started)[-1]
            job = {"kind": j.kind, "options": j.options,
                   "title": j.title}
        data = {"saved_at": time.time(), "ui_state": ui_state or {},
                "job": job, "from_version": from_version,
                "to_version": to_version}
        p = self._restart_state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        return data

    def pop_restart_state(self):
        """Read+consume restart state (fresh only, <15 min)."""
        p = self._restart_state_path()
        try:
            data = json.loads(p.read_text("utf-8"))
            p.unlink()
        except Exception:
            return None
        if time.time() - float(data.get("saved_at") or 0) > 900:
            return None
        return data

    def peek_restart_job(self):
        try:
            data = json.loads(
                self._restart_state_path().read_text("utf-8"))
        except Exception:
            return None
        if time.time() - float(data.get("saved_at") or 0) > 900:
            return None
        return data.get("job")

    def resume_pending(self):
        """After closing/reopening: approved chunks resume by
        themselves in the background (approval already given)."""
        try:
            counts = self._queue().counts()
            if counts["pending"]:
                return self.start_job("deep", {})
        except Exception:
            pass
        return None

    def _ensure_local(self, item, job):
        """Phone/cloud item -> local mirror file (pull/download only
        this approved item, only when missing/changed)."""
        from .core import is_cloud_placeholder
        from .origin import is_active_synced_path
        path = Path(item["path"])
        if is_active_synced_path(path) or is_cloud_placeholder(path):
            job.say(f"⚠️ דולג (תיקייה מסונכרנת/placeholder, לא נפתח "
                    f"ולא הורד): {path}")
            return False
        if path.exists() and path.stat().st_size > 0 and \
                (not item["size"] or
                 path.stat().st_size == item["size"]):
            return True
        source = item["source"]
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if source.startswith("adb:") and item.get("remote_path"):
                serial = source.split(":", 1)[1]
                from .sources import ADB_MISSING_HE, find_adb
                exe = find_adb()
                if not exe:
                    job.say(f"⚠️ {ADB_MISSING_HE}")
                    return False
                r = run_hidden(
                    [exe, "-s", serial, "pull", "-a",
                     item["remote_path"], str(path)],
                    capture_output=True, text=True, timeout=1800)
                ok = path.exists() and path.stat().st_size > 0
                if ok and item["mtime"]:
                    os.utime(path, (item["mtime"], item["mtime"]))
                return ok
            service, account_id = parse_cloud_source(source)
            if service and source not in \
                    (item.get("options", {}).get("cloud_approved")
                     or []):
                job.say(f"⚠️ דולג: {source_label(source)} לא "
                        "אושר בנפרד להורדה")
                return False
            if service and item.get("cloud_id"):
                from . import cloud
                cloud.download_copy(service, item["cloud_id"], path,
                                    account_id=account_id)
            else:
                return path.exists()
            if item["mtime"] and path.exists():
                os.utime(path, (item["mtime"], item["mtime"]))
            return path.exists() and path.stat().st_size > 0
        except Exception as e:
            job.say(f"הורדה/משיכה נכשלה {item['path']}: {e}")
            return False

    def _deep(self, job, options):
        """Stage 3: prioritized background chunks, resumable."""
        from .pipeline import CHUNK_SIZE, TIER_COST, TIER_LABELS
        queue = self._queue()
        index = self._index()
        counts = queue.counts()
        if not counts["pending"]:
            return "אין צ'אנקים ממתינים — הכול כבר נסרק לעומק."
        first = queue.pending(limit=1)[0]
        options = {**first.get("options", {}), **(options or {})}
        tagger = self._tagger(job, options)
        from .engines import EngineTagger
        engine_tagger = EngineTagger(
            self._enabled_engines(options),
            allow_download=bool(options.get("allow_download")),
            log=job.say)
        face_engine = face_clusters = None
        if options.get("faces", True):
            from .faces import FaceClusters, FaceEngine
            face_engine = FaceEngine(
                allow_download=bool(options.get("allow_download")),
                log=job.say)
            if face_engine.available:
                face_clusters = FaceClusters(self.db_path,
                                             self._people())
            else:
                job.say("תיוג פנים ידלג הפעם (אין מנוע מקומי). "
                        "להתקנה: pip install insightface onnxruntime")
        total = counts["pending"]
        total_cost = counts["pending_cost"] or 1.0
        done = 0
        done_cost = 0.0
        chunk_no = 0
        faces_n = auto_named = errors = 0
        job.set_progress(phase="שלב 3: סריקה עמוקה בצ'אנקים ברקע",
                         done=0, total=total, found=total,
                         done_cost=0, total_cost=total_cost)
        while True:
            while job.paused and not job.cancelled:
                job.set_progress(phase="מושהה (הצ'אנקים נשמרים)")
                time.sleep(0.5)
            if job.cancelled:
                left = queue.counts()["pending"]
                return (f"נעצר לבקשתך. {left:,} תמונות נשארו בתור "
                        "וימשיכו בפתיחה הבאה.")
            batch = queue.pending(limit=CHUNK_SIZE)
            if not batch:
                break
            chunk_no += 1
            tier = batch[0]["tier"]
            chunk_cost = sum(TIER_COST.get(b["tier"], 1.5)
                             for b in batch)
            started = time.time()
            chunk_label = (f"צ'אנק {chunk_no} · "
                           f"{TIER_LABELS.get(tier, tier)}"
                           f" · {len(batch)} תמונות")
            job.set_progress(
                phase="שלב 3: סריקה עמוקה בצ'אנקים ברקע",
                chunk=chunk_label,
                chunk_done=0, chunk_total=len(batch),
                source=source_label(batch[0]["source"]),
                done=done, total=total, done_cost=done_cost,
                total_cost=total_cost)
            # Live within-chunk progress (2.3.1): weight the stages
            # by what this chunk actually has to do, so a phone pull
            # (slow transfer) and a local chunk (slow tagging) both
            # advance smoothly instead of jumping at chunk end.
            def _needs_transfer(item):
                try:
                    path = Path(item["path"])
                    return not (path.exists()
                                and path.stat().st_size > 0
                                and (not item["size"]
                                     or path.stat().st_size
                                     == item["size"]))
                except OSError:
                    return True
            needs_transfer = sum(1 for b in batch
                                 if _needs_transfer(b))
            heavy_tag = bool(tagger or face_engine
                             or engine_tagger.enabled)
            live = LiveChunkProgress(
                job, done0=done, total=total, done_cost0=done_cost,
                total_cost=total_cost, chunk_cost=chunk_cost,
                chunk_label=chunk_label, chunk_total=len(batch),
                stage_weights={
                    "transfer": 0.45 if needs_transfer else 0.02,
                    "scan": 0.25,
                    "tag": 0.30 if heavy_tag else 0.08})
            # Parallel transfer (2.4.0): ADB/cloud pulls are I/O
            # subprocesses; 4 at once, order preserved for scan.
            from concurrent.futures import ThreadPoolExecutor
            ready, failed = [], []
            with ThreadPoolExecutor(max_workers=4) as ex:
                results = list(ex.map(
                    lambda it: self._ensure_local(it, job), batch))
            for i, (item, ok) in enumerate(zip(batch, results), 1):
                if ok:
                    ready.append(item)
                else:
                    failed.append(item["path"])
                live.advance("transfer", i, len(batch),
                             current=item.get("remote_path")
                             or item["path"],
                             source=source_label(item["source"]))
            # group by source for scan_files remote/cloud maps
            photos_all = []
            by_source = {}
            for item in ready:
                by_source.setdefault(item["source"], []).append(item)
            existing = index.existing_map()
            from .core import IMAGE_EXTS
            scanned = [0]       # photos hashed/checked in this chunk
            scan_total = max(1, len(ready))
            for source, group in by_source.items():
                stats = {}
                usable = [g for g in group
                          if Path(g["path"]).suffix.lower()
                          in IMAGE_EXTS]
                base = scanned[0]

                def _scan_progress(i, _n, _usable=usable, _base=base,
                                   _source=source):
                    scanned[0] = _base + i
                    current = (_usable[min(i, len(_usable)) - 1]["path"]
                               if _usable else "")
                    live.advance("scan", scanned[0], scan_total,
                                 current=current,
                                 source=source_label(_source))

                photos = scan_files(
                    [g["path"] for g in group], source=source,
                    remote_map={g["path"]: g["remote_path"]
                                for g in group if g["remote_path"]},
                    cloud_map={g["path"]: g["cloud_id"]
                               for g in group if g["cloud_id"]},
                    existing=existing, stats_out=stats,
                    progress=_scan_progress,
                    complete=False)
                scanned[0] = base + len(usable)
                photos_all.extend(photos)
                got = {p.path for p in photos}
                failed.extend(g["path"] for g in group
                              if g["path"] not in got)
            # Scan stage done (also when ready was empty): flush so
            # the banner never sits on a stale stage counter.
            live.advance("scan", scan_total, scan_total, force=True)
            tier_by_path = {b["path"]: b["tier"] for b in batch}
            # Batched engine tagging for the chunk (2.4.0): one
            # YOLO pass, fast engines; heavy OCR/NSFW are left to
            # the background heavy pass so deep scan stays fast.
            if engine_tagger.enabled:
                subset = [p for p in photos_all
                          if tier_by_path.get(p.path, 3) < 4
                          and not is_software_photo(p)]
                if subset:
                    from .background import FAST_ENGINES
                    fast = [e for e in engine_tagger.enabled
                            if e in FAST_ENGINES]
                    if fast:
                        bt = type(engine_tagger)(
                            fast,
                            allow_download=engine_tagger.allow_download,
                            log=job.say)
                        bt._yolo, bt._pose = (engine_tagger._yolo,
                                              engine_tagger._pose)
                        bt._failed = engine_tagger._failed
                        bt.tag_batch(subset)
                        engine_tagger._yolo = bt._yolo
                        engine_tagger._pose = bt._pose
            for i, photo in enumerate(photos_all, 1):
                if job.cancelled:
                    break
                live.heartbeat("tag", i - 1, len(photos_all),
                               current=photo.path)
                photo_tier = tier_by_path.get(photo.path, 3)
                # Model tagging: personal first; software last and
                # rule-tags only (no expensive model on SDK icons).
                if tagger and photo_tier < 4 and \
                        not is_software_photo(photo):
                    tagger.tag(photo)
                    if hasattr(tagger, "embed"):
                        vec = tagger.embed(photo)
                        if vec:
                            index.set_embedding(photo.path, vec)
                # engines already batched above (fast pass)
                if face_engine and face_clusters and photo_tier < 4 \
                        and not is_software_photo(photo) and \
                        not face_clusters.is_done(
                            photo.path, photo.size, photo.mtime,
                            face_engine.backend):
                    found = face_engine.faces_in(photo.path)
                    summary = face_clusters.add_photo(
                        photo, found, face_engine.backend)
                    faces_n += summary["faces"]
                    auto_named += len(summary["auto_named"])
                live.advance("tag", i, len(photos_all),
                             current=photo.path)
            if photos_all:
                live.advance("tag", len(photos_all), len(photos_all),
                             current=photos_all[-1].path, force=True)
            index.upsert_many(photos_all)
            done_paths = [p.path for p in photos_all]
            if done_paths:
                queue.mark(done_paths, "done")
            if failed:
                queue.mark(failed, "error")
                errors += len(failed)
            done += len(batch)
            done_cost += chunk_cost
            job._eta.observe_chunk(chunk_cost,
                                   max(0.01, time.time() - started))
            job.set_progress(done=done, total=total,
                             done_cost=done_cost, total_cost=total_cost,
                             chunk_done=len(batch),
                             chunk_total=len(batch),
                             current=batch[-1]["path"])
            job.say(f"צ'אנק {chunk_no} הסתיים: {done:,}/{total:,} · "
                    f"{TIER_LABELS.get(tier, tier)}")
        queue.clear_done()
        return (f"הסריקה העמוקה הסתיימה: {done:,} תמונות בצ'אנקים "
                f"לפי עדיפות · {faces_n:,} פנים תויגו לאשכולות"
                + (f" · {auto_named:,} שמות ניתנו אוטומטית" if auto_named
                   else "")
                + (f" · {errors:,} שגיאות" if errors else "")
                + f". באינדקס {index.count():,}")

    def _faces_job(self, job, options):
        from .pipeline import TIER_COST, priority_tier
        index = self._index()
        photos = [p for p in index.all()
                  if not is_software_photo(p)]
        photos.sort(key=lambda p: (
            priority_tier(p.path, p.mtime, p.source, p.width, p.height),
            -p.mtime))
        job.set_progress(phase="תיוג פנים ושמות (מקומי)",
                         done=0, total=len(photos), found=len(photos),
                         done_cost=0,
                         total_cost=sum(TIER_COST.get(
                             priority_tier(p.path, p.mtime, p.source),
                             1.5) for p in photos) or 1)
        result = self._people().cluster_faces(
            photos, log=job.say,
            allow_download=bool(options.get("allow_download")),
            progress=lambda i, n: job.set_progress(done=i, total=n))
        if result["error"]:
            raise ValueError(result["error"])
        unnamed = [c for c in result["clusters"] if not c["name"]]
        return (f"פנים ({result['backend']}): {result['faces']:,} פנים, "
                f"{len(result['clusters'])} אשכולות, "
                f"{len(unnamed)} בלי שם — תן שם פעם אחת "
                "ב'אשכולות פנים' והשאר יתויגו לבד.")

    # ------------------------------------------------------------ engines 1.9.0
    def engines_state(self):
        from .engines import catalog_state
        enabled = load_settings(self.db_path).get("engines_enabled", {})
        return {"engines": catalog_state(enabled),
                "background": self.background_state()}

    def set_engine_enabled(self, engine_id, enabled):
        from .engines import BY_ID, default_enabled
        if engine_id not in BY_ID:
            return {"error": f"מנוע לא מוכר: {engine_id}"}
        cur = load_settings(self.db_path)
        enabled_map = {**default_enabled(),
                       **cur.get("engines_enabled", {})}
        enabled_map[engine_id] = bool(enabled)
        save_settings(self.db_path,
                      {"engines_enabled": enabled_map})
        return self.engines_state()

    def _enabled_engines(self, options=None):
        from .engines import default_enabled
        enabled = {**default_enabled(),
                   **load_settings(self.db_path).get(
                       "engines_enabled", {})}
        if options and options.get("engines") is not None:
            wanted = set(options["engines"])
            return [e for e in enabled if e in wanted]
        return [e for e, on in enabled.items() if on]

    def _engine_install_job(self, job, options):
        from .engines import BY_ID, install_engine
        ids = options.get("engines") or [options.get("engine", "")]
        ids = [i for i in ids if i in BY_ID]
        if not ids:
            raise ValueError("לא נבחר מנוע להתקנה")
        done = []
        for i, eid in enumerate(ids, 1):
            job.set_progress(
                phase=f"מתקין מנוע מקומי: {BY_ID[eid]['name']}",
                done=i - 1, total=len(ids), found=len(ids),
                current=eid)
            result = install_engine(
                eid, log=job.say,
                allow_download=bool(options.get("allow_download",
                                                True)))
            job.say(result["message"])
            done.append(eid)
            job.set_progress(done=i)
        return ("הותקנו מקומית: " + ", ".join(done)
                + ". עכשיו אפשר לתייג איתם בלחיצה.")

    def _engines_job(self, job, options):
        """Tag personal photos with enabled local engines.
        Incremental per engine: unchanged photo+engine = skip."""
        from .engines import EngineDone, EngineTagger
        from .pipeline import TIER_COST, priority_tier
        index = self._index()
        enabled = self._enabled_engines(options)
        tagger = EngineTagger(
            enabled,
            allow_download=bool(options.get("allow_download")),
            log=job.say)
        done_mem = EngineDone(self.db_path)
        photos = [p for p in index.all()
                  if not is_software_photo(p)]
        photos.sort(key=lambda p: (
            priority_tier(p.path, p.mtime, p.source,
                          p.width, p.height), -p.mtime))
        job.set_progress(
            phase="תיוג במנועים מקומיים: " + ", ".join(enabled),
            done=0, total=len(photos), found=len(photos),
            done_cost=0,
            total_cost=sum(TIER_COST.get(
                priority_tier(p.path, p.mtime, p.source), 1.5)
                for p in photos) or 1)
        tagged = skipped = 0
        batch = []
        for i, photo in enumerate(photos, 1):
            if job.cancelled:
                break
            todo = [e for e in enabled
                    if e in ("animals", "objects", "body-pose",
                             "ocr", "nsfw", "quality")
                    and not done_mem.is_done(
                        photo.path, e, photo.size, photo.mtime)]
            if not todo:
                skipped += 1
            else:
                sub = EngineTagger(todo,
                                   allow_download=tagger.allow_download,
                                   log=job.say)
                sub._yolo, sub._pose = tagger._yolo, tagger._pose
                sub._ocr, sub._nsfw = tagger._ocr, tagger._nsfw
                sub._failed = tagger._failed
                if sub.tag(photo):
                    tagged += 1
                tagger._yolo, tagger._pose = sub._yolo, sub._pose
                tagger._ocr, tagger._nsfw = sub._ocr, sub._nsfw
                for e in todo:
                    if e not in tagger._failed:
                        done_mem.mark(photo.path, e, photo.size,
                                      photo.mtime)
                batch.append(photo)
                if len(batch) >= 100:
                    index.upsert_many(batch); batch = []
            job.set_progress(done=i, current=photo.path)
        if batch:
            index.upsert_many(batch)
        return (f"תיוג מנועים מקומיים הסתיים: {tagged:,} תמונות "
                f"קיבלו תגים חדשים · {skipped:,} דולגו מהזיכרון "
                "(ללא שינוי). חפש למשל: כלב, חתול, גוף מלא, "
                "טקסט בתמונה.")

    def face_clusters(self):
        from .faces import FaceClusters
        clusters = FaceClusters(self.db_path, self._people())
        out = []
        for cl in clusters.list_clusters():
            rep = cl["representative"]
            out.append({**cl, "paths": cl["paths"][:50],
                        "thumb": f"/api/thumb?path={quote(rep)}"
                                 f"&t={self.token}" if rep else ""})
        return {"clusters": out}

    def name_cluster(self, cluster_id, name):
        from .faces import FaceClusters
        n = FaceClusters(self.db_path, self._people()).name_cluster(
            cluster_id, name)
        return {"tagged": n, "name": name}

    # ------------------------------------------------------------ jobs
    def start_job(self, kind, options):
        titles = {
            "scan_pc": "בדיקת שינויים בכל המחשב",
            "scan_folder": "בדיקת שינויים בתיקייה",
            "phone": "בדיקת שינויים בטלפון (ADB)",
            "cloud_drive": "סריקת Google Drive",
            "cloud_onedrive": "סריקת OneDrive",
            "cloud_dropbox": "סריקת Dropbox",
            "takeout": "ייבוא Google Takeout",
            "cloud_auth_google": "חיבור חשבון Google",
            "cloud_auth_microsoft": "חיבור חשבון Microsoft / OneDrive",
            "cloud_auth_dropbox": "חיבור חשבון Dropbox",
            "cluster": "אשכולות פנים מקומיים",
            "discover": "שלב 1: איתור כל התמונות בכל המקורות",
            "deep": "שלב 3: סריקה עמוקה בצ'אנקים ברקע",
            "faces": "תיוג פנים ושמות (מקומי)",
            "engines": "תיוג במנועים מקומיים",
            "engine-install": "התקנת מנוע מקומי",
            "adb-install": "התקנת ADB (platform-tools)",
        }
        if kind == "engines":
            # 2.4.0: persistent queue + detached worker processes.
            # UI stays free, other jobs can run, closing the window
            # does not stop tagging.
            from . import background
            ids = background.enqueue_engines(
                self.db_path, self._enabled_engines(options))
            if not ids:
                return {"error": "לא הופעל מנוע תיוג מקומי"}
            background.spawn_supervisor(self.db_path, self.trash_dir)
            job = self._background_job_obj(ids)
            job.say("נכנס לתור רקע קבוע: שלב מהיר קודם, כבד אחר כך. "
                    "אפשר לסגור את החלון — העבודה ממשיכה.")
            return {"job": job.as_dict()}
        # No more "already running, wait" (2.4.0): interactive
        # approvals (connect Google/Microsoft/Dropbox, installs)
        # run immediately in parallel with any scan/tagging;
        # heavy jobs queue and start by themselves. The user
        # approves, then the program works in the background
        # while the interface stays completely free.
        job = Job(kind, titles.get(kind, kind), options or {})
        interactive = kind in self.INTERACTIVE_KINDS or \
            kind.startswith("cloud_auth_")
        with self._jobs_lock:
            self.jobs[job.id] = job
            heavy_running = any(
                j is not job and j.status == "running"
                and j.kind in self.HEAVY_KINDS
                for j in self.jobs.values())
        if kind in self.HEAVY_KINDS and heavy_running:
            job.status = "queued"
            job.set_progress(
                phase="ממתין בתור — יתחיל לבד כשהמשימה הנוכחית "
                      "תסתיים. אפשר להמשיך להשתמש בתוכנה.")
            job.say("נכנס לתור משימות ברקע. הממשק חופשי: אפשר "
                    "לחבר חשבונות ולעבוד כרגיל.")
            return {"job": job.as_dict(), "queued": True}
        self._launch(job, options or {})
        return {"job": job.as_dict()}

    def _tagger(self, job, options):
        if options.get("vlm"):
            from .vlm import OllamaVlmTagger
            vlm = OllamaVlmTagger(model=options["vlm"], log=job.say)
            if vlm.available:
                return vlm
            job.say("VLM לא זמין, עובר ל-CLIP / חוקים")
        if options.get("clip") or options.get("vlm"):
            clip = LocalClipTagger(
                preset=options.get("model", "auto"),
                allow_download=bool(options.get("allow_download")),
                device=options.get("device", "auto"), log=job.say)
            if clip.available:
                job.say(f"מודל CLIP מקומי פעיל: {clip.preset_used} "
                        f"על {clip.device}")
                return clip
            job.say("אין מודל מקומי זמין — תיוג לפי חוקים. להתקנה: "
                    "pip install open-clip-torch")
        return None

    def _store(self, job, index, photos, tagger, only_paths=None,
               stats=None):
        """Tag ONLY new/changed (only_paths), upsert, mark missing.

        Unchanged photos keep stored hash/tags/caption/people and are
        never re-hashed or re-tagged on a rescan.
        """
        job.set_progress(found=len(photos),
                         changes=stats or {})
        if tagger:
            todo = [p for p in photos
                    if only_paths is None or p.path in only_paths]
            if todo:
                job.set_progress(phase="מתייג רק חדשות/שונות", done=0,
                                 total=len(todo), found=len(photos))
                for i, photo in enumerate(todo, 1):
                    tagger.tag(photo)
                    if hasattr(tagger, "embed"):
                        vec = tagger.embed(photo)
                        if vec:
                            index.set_embedding(photo.path, vec)
                    job.set_progress(done=i, current=photo.path)
                    if i % 50 == 0 or i == len(todo):
                        job.say(f"מתייג {i:,}/{len(todo):,} חדשות/שונות")
            else:
                job.say("אין חדשות/שונות — אין מה לתייג מחדש")
        job.set_progress(phase="שומר זיכרון לאינדקס", done=len(photos),
                         total=len(photos), found=len(photos),
                         changes=stats or {})
        index.upsert_many(photos)
        if stats and stats.get("missing_paths"):
            index.mark_missing(stats["missing_paths"])

    def _run_job(self, job, options):
        index = self._index()
        result = ""
        try:
            kind = job.kind

            def scanned(phase, source):
                """progress(done, path) -> structured UI progress."""
                def cb(n, path):
                    job.set_progress(phase=phase, source=source, done=n,
                                     found=n, current=path)
                return cb

            def listed(phase, source):
                """progress(i, total) for explicit file lists."""
                def cb(i, n):
                    job.set_progress(phase=phase, source=source, done=i,
                                     total=n, found=n)
                return cb

            if kind == "discover":
                result = self._discover(job, options)
            elif kind == "deep":
                result = self._deep(job, options)
            elif kind == "faces":
                result = self._faces_job(job, options)
            elif kind == "engines":
                result = self._engines_job(job, options)
            elif kind == "engine-install":
                result = self._engine_install_job(job, options)
            elif kind == "adb-install":
                from .sources import adb_status, install_platform_tools
                existing = adb_status(force_search=True)
                if existing["found"]:
                    # Already on this computer: use it, download nothing.
                    job.say(f"נמצא ADB קיים: {existing['path']} "
                            f"({existing['source']}) — לא הורד כלום.")
                    adb_path = existing["path"]
                    verb = "נמצא ADB קיים במחשב"
                else:
                    job.set_progress(
                        phase="לא נמצא ADB במחשב — מוריד platform-tools "
                              "רשמי מ-Google (באישורך)",
                        source="📱 ADB", total=None)
                    adb_path = install_platform_tools(log=job.say)
                    verb = "ADB הותקן"
                devices, _err = adb_devices()
                result = (f"{verb}: {adb_path}. " +
                          (f"מחובר טלפון: {', '.join(devices)}" if devices
                           else "עכשיו חבר טלפון ב-USB, הפעל USB "
                                "debugging, אשר את המחשב, וסרוק שוב."))
            elif kind == "scan_pc":
                from . import computer
                existing = index.existing_map()
                job.say("בודק שינויים בכל המחשב מול הזיכרון "
                        "(שם/גודל/זמן בלבד, בלי לסרוק הכול מחדש)...")
                job.set_progress(phase="בודק שינויים בכל הכוננים",
                                 source="💻 המחשב", done=0, total=None)
                photos, stats = computer.scan_pc(
                    existing=existing,
                    user_only=bool(options.get("user_only")),
                    drives=options.get("drives") or None,
                    include=options.get("include") or None,
                    exclude=options.get("exclude") or None,
                    include_videos=bool(options.get("videos")),
                    progress=scanned("בודק שינויים במחשב", "💻 המחשב"),
                    on_found=lambda n: job.set_progress(found=n, done=n),
                    on_total=lambda n: job.set_progress(
                        phase="בודק שינויים במחשב", done=0, total=n,
                        found=n),
                    on_batch=lambda b: index.upsert_many(b))
                job.set_progress(changes=stats)
                job.say("בדיקת שינויים: " + changes_summary(stats))
                self._store(job, index, photos, self._tagger(job, options),
                            only_paths=set(stats["changed_paths"]),
                            stats=stats)
                result = (f"מהמחשב: {len(photos):,} תמונות · "
                          f"{changes_summary(stats)}. "
                          f"באינדקס {index.count():,} מכל המקורות")
            elif kind == "scan_folder":
                folder = Path(options.get("folder", "")).expanduser()
                if not folder.exists():
                    raise ValueError(f"התיקייה לא קיימת: {folder}")
                job.say(f"בודק שינויים ב-{folder} מול הזיכרון...")
                job.set_progress(phase="בודק שינויים בתיקייה",
                                 source=f"📁 {folder}", done=0, total=None)
                stats = {}
                photos = scan_folder(
                    folder, include_videos=bool(options.get("videos")),
                    existing=index.existing_map(), stats_out=stats,
                    progress=scanned("בודק שינויים בתיקייה",
                                     f"📁 {folder}"),
                    on_found=lambda n: job.set_progress(found=n, done=n),
                    on_total=lambda n: job.set_progress(
                        phase="בודק שינויים בתיקייה", done=0, total=n,
                        found=n),
                    on_batch=lambda b: index.upsert_many(b))
                job.set_progress(changes=stats)
                job.say("בדיקת שינויים: " + changes_summary(stats))
                self._store(job, index, photos, self._tagger(job, options),
                            only_paths=set(stats["changed_paths"]),
                            stats=stats)
                result = (f"{folder}: {len(photos):,} תמונות · "
                          f"{changes_summary(stats)}. "
                          f"באינדקס {index.count():,}")
            elif kind == "phone":
                # All ready phones (or options.serial = one), each
                # scanned as its own adb:<serial> source.
                from .sources import (PhoneKeepAwake, adb_pull_all,
                                      phones_state,
                                      wait_for_phone_unlock)
                phones = phones_state()
                wanted = str(options.get("serial") or "")
                ready = [d for d in phones["devices"] if d["ready"]
                         and (not wanted
                              or d["serial"] == wanted)]
                if not ready:
                    result = (phones["summary"] +
                              " הטלפון דולג; שאר הגלריה לא נפגעה.")
                    job.finish("done", result)
                    return
                dest = self.db_path.parent / "phone_mirror"
                summaries = []
                for dev in ready:
                    serial = dev["serial"]
                    label = f"📱 {dev['label']}"
                    job.say(f"בודק שינויים ב-{label} ({serial}) "
                            "(כל /sdcard; מושך רק חדשות/שונות)...")
                    job.set_progress(phase="בודק שינויים בטלפון",
                                     source=label, done=0,
                                     total=None)
                    if options.get("background_sync"):
                        job.say(f"🌙 סנכרון רקע אוטומטי: {label} "
                                "בטעינה/בבית — המסך יכול להישאר "
                                "כבוי/נעול, מושך רק חדשות/שונות.")
                    keep_awake = bool(options.get("keep_awake")) or \
                        load_settings(self.db_path)[
                            "phone_keep_awake"]
                    pull_stats = {}
                    with PhoneKeepAwake(serial, enabled=keep_awake,
                                        log=job.say):
                        paths, remote_map = adb_pull_all(
                            serial, dest, log=job.say,
                            include_videos=bool(
                                options.get("videos")),
                            stats_out=pull_stats,
                            progress=listed("בודק שינויים בטלפון",
                                            label))
                        if not paths and dev.get("locked"):
                            ok, _power = wait_for_phone_unlock(
                                serial, log=job.say,
                                should_cancel=lambda: job.cancelled)
                            if ok:
                                paths, remote_map = adb_pull_all(
                                    serial, dest, log=job.say,
                                    include_videos=bool(
                                        options.get("videos")),
                                    stats_out=pull_stats,
                                    progress=listed(
                                        "בודק שינויים בטלפון", label))
                    stats = {}
                    photos = scan_files(
                        paths, source=f"adb:{serial}",
                        remote_map=remote_map,
                        existing=index.existing_map(),
                        stats_out=stats,
                        complete=bool(pull_stats.get("complete")),
                        progress=listed(
                            "בודק שינויים מול הזיכרון", label))
                    job.set_progress(changes=stats)
                    self._store(
                        job, index, photos,
                        self._tagger(job, options),
                        only_paths=set(stats["changed_paths"]),
                        stats=stats)
                    summaries.append(
                        f"{label}: {len(photos):,} תמונות · "
                        f"{changes_summary(stats)}")
                result = (" · ".join(summaries) +
                          f". באינדקס {index.count():,}")
            elif kind in ("cloud_drive", "cloud_onedrive",
                          "cloud_dropbox"):
                # All connected accounts of the service (or
                # options.cloud_account_id = one), each scanned
                # as its own source/mirror.
                from . import cloud
                service = {"cloud_drive": "google",
                           "cloud_onedrive": "microsoft",
                           "cloud_dropbox": "dropbox"}[kind]
                label = cloud.SERVICE_LABELS[service]
                wanted = str(options.get("cloud_account_id") or "")
                accounts = cloud.connected_accounts(service)
                if wanted:
                    accounts = [a for a in accounts
                                if a["id"] == wanted]
                if not accounts:
                    raise ValueError(
                        f"לא מחובר חשבון {label}. פתח ☁️ חיבור "
                        "חשבונות ענן וחבר חשבון (אפשר כמה "
                        "במקביל).")
                summaries = []
                for account in accounts:
                    src = account["source_id"]
                    acct_label = source_label(src)
                    job.set_progress(
                        phase=f"בודק שינויים ב-{acct_label}",
                        source=acct_label, done=0, total=None)
                    mirror_stats = {}
                    paths, id_map = cloud.mirror_account(
                        service, account["id"], log=job.say,
                        stats_out=mirror_stats,
                        progress=listed(
                            f"בודק שינויים ב-{acct_label}",
                            acct_label))
                    stats = {}
                    photos = scan_files(
                        paths, source=src, cloud_map=id_map,
                        existing=index.existing_map(),
                        stats_out=stats,
                        complete=bool(mirror_stats.get("complete")),
                        progress=listed(
                            "בודק שינויים מול הזיכרון", acct_label))
                    self._store(
                        job, index, photos,
                        self._tagger(job, options),
                        only_paths=set(stats["changed_paths"]),
                        stats=stats)
                    summaries.append(
                        f"{acct_label}: {len(photos):,} תמונות · "
                        f"{changes_summary(stats)}")
                result = (" · ".join(summaries) +
                          f". באינדקס {index.count():,}")
            elif kind == "takeout":
                from . import cloud
                source = Path(options.get("source", "")).expanduser()
                if not source.exists():
                    raise ValueError(f"לא קיים: {source}")
                job.set_progress(phase="מייבא Google Takeout",
                                 source="🌈 Google Photos", done=0,
                                 total=None)
                paths, info = cloud.takeout_import(source, log=job.say)
                job.set_progress(found=len(paths))
                stats = {}
                photos = scan_files(
                    paths, source="google-photos-takeout",
                    existing=index.existing_map(), stats_out=stats,
                    complete=False,  # partial import: never mark missing
                    progress=listed("בודק שינויים מול הזיכרון",
                                    "🌈 Google Photos"))
                for photo in photos:
                    meta = info.get(photo.path, {})
                    if meta.get("description") and not photo.caption:
                        photo.caption = meta["description"]
                    if meta.get("people") and not photo.people:
                        photo.people = meta["people"]
                job.set_progress(changes=stats)
                self._store(job, index, photos, self._tagger(job, options),
                            only_paths=set(stats["changed_paths"]),
                            stats=stats)
                people = self._people()
                for photo in photos:
                    for name in photo.people:
                        people.tag_paths([photo.path], name, source="takeout")
                result = (f"יובאו {len(photos):,} תמונות מ-Takeout · "
                          f"{changes_summary(stats)}. "
                          f"באינדקס {index.count():,}")
            elif kind.startswith("cloud_auth_"):
                from . import cloud
                service = kind[len("cloud_auth_"):]
                label = {"google": "Google",
                         "microsoft": "Microsoft / OneDrive",
                         "dropbox": "Dropbox"}.get(service, service)
                job.say(f"נפתח דפדפן לאישור חיבור {label}...")
                job.set_progress(phase=f"מחכה לאישור {label} בדפדפן",
                                 done=0, total=None)
                account = cloud.connect(
                    service, mode=options.get("mode", "regular"),
                    account_id=options.get("account_id") or None,
                    add=bool(options.get("add")), log=job.say)
                who = account.get("email") or \
                    account.get("display_name") or \
                    account.get("name") or ""
                result = (f"מחובר ל-{label}" +
                          (f" ({who})" if who else "") +
                          ". החיבור לא הוריד שום תמונה. עכשיו אפשר "
                          "לאתר תמונות בענן (מטא-דאטה בלבד).")
            elif kind == "cluster":
                people = self._people()
                job.set_progress(phase="מאשכל פנים מקומית", done=0,
                                 total=None)
                result_faces = people.cluster_faces(
                    index.all(), log=job.say,
                    allow_download=bool(options.get("allow_download")))
                if result_faces["error"]:
                    raise ValueError(result_faces["error"])
                result = (f"נמצאו {len(result_faces['clusters'])} אשכולות "
                          "פנים. תן שם מה-CLI: people name-cluster")
            else:
                raise ValueError(f"משימה לא מוכרת: {kind}")
            job.finish("done", result)
        except Exception as e:
            job.finish("error", str(e))
            traceback.print_exc()
        finally:
            self._pump_queue()


# ------------------------------------------------------------------ HTTP
def make_handler(gallery: Gallery):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):        # keep console clean
            pass

        # -- helpers
        def _send(self, code, data, ctype="application/json; charset=utf-8"):
            if isinstance(data, (dict, list)):
                data = json.dumps(data, ensure_ascii=False).encode("utf-8")
            elif isinstance(data, str):
                data = data.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self, params):
            token = (self.headers.get("X-Photo-Token")
                     or params.get("t", [""])[0])
            return secrets.compare_digest(token or "", gallery.token)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return {}

        # -- routes
        def do_GET(self):
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            path = parsed.path
            if path in ("/", "/index.html"):
                html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
                html = html.replace("%%TOKEN%%", gallery.token)
                return self._send(200, html, "text/html; charset=utf-8")
            if path in ("/style.css", "/app.js"):
                f = WEB_DIR / path.lstrip("/")
                ctype = ("text/css" if path.endswith(".css")
                         else "text/javascript")
                return self._send(200, f.read_bytes(),
                                  f"{ctype}; charset=utf-8")
            if path in ("/favicon.ico", "/icon.png"):
                icon = WEB_DIR / "icon.png"
                if icon.exists():
                    return self._send(200, icon.read_bytes(), "image/png")
                return self._send(204, b"")
            if not path.startswith("/api/"):
                return self._send(404, {"error": "not found"})
            if not self._authorized(params):
                return self._send(403, {"error": "unauthorized"})
            try:
                if path == "/api/state":
                    return self._send(200, gallery.state(
                        q=params.get("q", [""])[0],
                        source=params.get("source", [""])[0],
                        category=params.get("category", [""])[0],
                        person=params.get("person", [""])[0],
                        view=params.get("view", ["all"])[0],
                        show_software=params.get(
                            "show_software", ["0"])[0] in ("1", "true"),
                        sort=params.get("sort", ["new"])[0],
                        offset=int(params.get("offset", ["0"])[0] or 0),
                        limit=min(600, int(params.get("limit",
                                                       [str(PAGE_SIZE)])[0]
                                           or PAGE_SIZE))))
                if path == "/api/thumb":
                    data, mime = gallery.thumb_bytes(
                        params.get("path", [""])[0])
                    if data is None:
                        return self._send(404, {"error": "no thumb"})
                    return self._send(200, data, mime)
                if path == "/api/image":
                    data, mime = gallery.image_bytes(
                        params.get("path", [""])[0])
                    if data is None:
                        return self._send(404, {"error": "no image"})
                    return self._send(200, data, mime)
                if path == "/api/job/active":
                    return self._send(200, {"job": gallery.active_job()})
                if path == "/api/jobs/active":
                    return self._send(200,
                                      {"jobs": gallery.active_jobs()})
                if path == "/api/job":
                    job = gallery.jobs.get(params.get("id", [""])[0])
                    if not job:
                        active = gallery.active_job()
                        if active and active["id"] == \
                                params.get("id", [""])[0]:
                            return self._send(200, {"job": active})
                        return self._send(404, {"error": "no job"})
                    if getattr(job, "background", False) and \
                            job.status == "running":
                        gallery._sync_background_job(job)
                    return self._send(200, {"job": job.as_dict()})
                if path == "/api/background":
                    return self._send(200, gallery.background_state())
                if path == "/api/restart-state":
                    return self._send(200, {
                        "restart": gallery.pop_restart_state()})
                if path == "/api/version":
                    from . import updater
                    return self._send(200, {
                        "version": updater.current_version(),
                        "update_url": updater.get_update_url()})
                if path == "/api/update/check":
                    from . import updater
                    try:
                        return self._send(200, updater.check_update())
                    except Exception as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/settings":
                    return self._send(200, load_settings(gallery.db_path))
                if path == "/api/plan":
                    return self._send(200, gallery.plan_state())
                if path == "/api/engines":
                    return self._send(200, gallery.engines_state())
                if path == "/api/face-clusters":
                    return self._send(200, gallery.face_clusters())
                if path == "/api/sources":
                    return self._send(200, gallery.sources_report())
                if path == "/api/cloud/accounts":
                    return self._send(200, gallery.cloud_accounts())
                if path == "/api/phones":
                    return self._send(200, gallery.phones_state(
                        force_search=params.get(
                            "force", ["0"])[0] in ("1", "true")))
                if path == "/api/origin":
                    result = gallery.origin_map(
                        params.get("path", [""])[0])
                    return self._send(400 if result.get("error")
                                      else 200, result)
                return self._send(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            if not self._authorized(params):
                return self._send(403, {"error": "unauthorized"})
            body = self._body()
            try:
                if parsed.path == "/api/cloud/config":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור שמירת הגדרת חיבור"})
                    result = gallery.cloud_save_config(
                        body.get("service", ""),
                        body.get("client_id", ""),
                        body.get("client_secret", ""))
                    return self._send(
                        400 if result.get("error") else 200, result)
                if parsed.path == "/api/cloud/connect":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור חיבור חשבון"})
                    result = gallery.cloud_connect(
                        body.get("service", ""),
                        mode=body.get("mode", "regular"),
                        account_id=body.get("account_id", ""),
                        add=bool(body.get("add")))
                    return self._send(
                        400 if result.get("error") else 200, result)
                if parsed.path == "/api/cloud/disconnect":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור ניתוק חשבון"})
                    result = gallery.cloud_disconnect(
                        body.get("service", ""),
                        account_id=body.get("account_id", ""))
                    return self._send(
                        400 if result.get("error") else 200, result)
                if parsed.path == "/api/cloud/rename":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור שינוי שם חשבון"})
                    result = gallery.cloud_rename(
                        body.get("service", ""),
                        body.get("account_id", ""),
                        body.get("label", ""))
                    return self._send(
                        400 if result.get("error") else 200, result)
                if parsed.path == "/api/phones/connect-wifi":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור חיבור Wi-Fi ADB"})
                    result = gallery.phone_connect_wifi(
                        body.get("address", ""),
                        body.get("pair_address", ""),
                        body.get("pair_code", ""))
                    return self._send(
                        400 if result.get("error") else 200, result)
                if parsed.path == "/api/cloud/dismiss":
                    return self._send(200, gallery.cloud_dismiss_prompt(
                        body.get("days", 7)))
                if parsed.path == "/api/jobs":
                    return self._send(200, gallery.start_job(
                        body.get("kind", ""), body.get("options", {})))
                if parsed.path == "/api/approve":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור מקורות מפורש"})
                    result = gallery.approve_plan(
                        body.get("sources", []), body.get("options", {}),
                        cloud_confirm=body.get("cloud_confirm", []))
                    return self._send(400 if result.get("error")
                                      and not result.get("job") else 200,
                                      result)
                if parsed.path == "/api/engines/toggle":
                    result = gallery.set_engine_enabled(
                        body.get("engine", ""),
                        bool(body.get("enabled")))
                    return self._send(
                        400 if result.get("error") else 200, result)
                if parsed.path == "/api/adb/install":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור התקנת ADB"})
                    return self._send(200, gallery.start_job(
                        "adb-install", {}))
                if parsed.path == "/api/engines/install":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור התקנה והורדת מודל"})
                    return self._send(200, gallery.start_job(
                        "engine-install",
                        {"engine": body.get("engine", ""),
                         "engines": body.get("engines"),
                         "allow_download": bool(
                             body.get("allow_download", True))}))
                if parsed.path == "/api/name-cluster":
                    name = (body.get("name") or "").strip()
                    if not name or not body.get("cluster_id"):
                        return self._send(400, {"error": "צריך אשכול ושם"})
                    return self._send(200, gallery.name_cluster(
                        body["cluster_id"], name))
                if parsed.path == "/api/job/control":
                    job = gallery.jobs.get(body.get("id", ""))
                    if not job:
                        return self._send(404, {"error": "no job"})
                    action = body.get("action")
                    if getattr(job, "background", False):
                        from . import background
                        background.control(gallery.db_path, action)
                        if action == "resume":
                            background.spawn_supervisor(
                                gallery.db_path, gallery.trash_dir)
                        gallery._sync_background_job(job)
                        return self._send(200, {"job": job.as_dict()})
                    if action == "pause":
                        job.paused = True
                    elif action == "resume":
                        job.paused = False
                    elif action == "cancel":
                        job.cancelled = True
                        job.paused = False
                    return self._send(200, {"job": job.as_dict()})
                if parsed.path == "/api/delete-preview":
                    return self._send(200, gallery.delete_preview(
                        body.get("paths", []),
                        everywhere=bool(body.get("everywhere"))))
                if parsed.path == "/api/delete":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור מחיקה מפורש"})
                    return self._send(200, gallery.delete(
                        body.get("paths", []),
                        everywhere=bool(body.get("everywhere")),
                        permanent=bool(body.get("permanent"))))
                if parsed.path == "/api/tag-person":
                    name = (body.get("name") or "").strip()
                    if not name or not body.get("paths"):
                        return self._send(400, {"error": "צריך שם ותמונות"})
                    return self._send(200, gallery.tag_person(
                        body["paths"], name))
                if parsed.path == "/api/update/set-url":
                    from . import updater
                    return self._send(200, {"update_url":
                        updater.set_update_url(body.get("url", ""))})
                if parsed.path in ("/api/update/apply",
                                   "/api/update/rollback"):
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור עדכון מפורש"})
                    from . import updater
                    try:
                        before = updater.current_version()
                        result = (updater.apply_update()
                                  if parsed.path.endswith("apply")
                                  else updater.rollback())
                    except Exception as e:
                        return self._send(400, {"error": str(e)})
                    if not result.get("updated", True):
                        return self._send(200, result)
                    # One click: download+replace done above; now save
                    # place + running scan and restart ourselves.
                    gallery.save_restart_state(
                        body.get("ui_state") or {}, before,
                        result.get("version", ""))
                    result = {**result, "restarting": True}
                    if gallery.on_restart:
                        threading.Timer(0.8, gallery.on_restart).start()
                    return self._send(200, result)
                if parsed.path == "/api/background/task":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור משימת רקע"})
                    from . import background
                    if body.get("action") == "remove":
                        result = background.remove_scheduled_task()
                    else:
                        result = background.install_scheduled_task(
                            gallery.db_path)
                    return self._send(200 if result.get("ok")
                                      else 400, result)
                if parsed.path == "/api/background/benchmark":
                    from . import background
                    return self._send(200, background.benchmark(
                        gallery.db_path))
                if parsed.path == "/api/shutdown":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור סגירה מפורש"})
                    if gallery.on_shutdown:
                        threading.Timer(0.3, gallery.on_shutdown).start()
                    return self._send(200, {"ok": True,
                                            "bye": "להתראות, חיים המלך 👑"})
                if parsed.path == "/api/settings":
                    updates = {}
                    for key in ("allow_extension_control",
                                "phone_keep_awake",
                                "phone_background_sync",
                                "phone_background_night_only"):
                        if key in body:
                            updates[key] = bool(body[key])
                    return self._send(200, save_settings(
                        gallery.db_path, updates))
                if parsed.path == "/api/phones/mdns-connect":
                    if not body.get("confirm"):
                        return self._send(400, {
                            "error": "חסר אישור חיפוש Wi-Fi ADB"})
                    return self._send(
                        200, gallery.phone_mdns_connect())
                if parsed.path == "/api/open-in-chrome":
                    if not load_settings(gallery.db_path)[
                            "allow_extension_control"]:
                        return self._send(403, {"error":
                            "שליטת תוסף כבויה. הדלק אותה בהגדרות "
                            "בסרגל הצד כדי לפתוח בכרום רגיל."})
                    port = getattr(gallery, "port", 8765)
                    how = open_in_regular_chrome(
                        f"http://127.0.0.1:{port}/")
                    return self._send(200, {"ok": True, "how": how})
                if parsed.path == "/api/restore":
                    return self._send(200, gallery.restore())
                if parsed.path == "/api/reveal":
                    return self._send(200, gallery.reveal(
                        body.get("path", "")))
                return self._send(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

    return Handler


def _setup_file_log(db_path: Path):
    """pythonw / hidden launch has no console: send prints, warnings
    and tracebacks to ~/.photo_sorter/gallery.log instead of a black
    window. When a real console exists (debug .bat / CLI) keep it."""
    import warnings
    warnings.filterwarnings("ignore", message=".*Palette images.*")
    if sys.stdout is not None and sys.stderr is not None:
        return None
    try:
        log_path = Path(db_path).parent / "gallery.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
        print(f"--- gallery start {time.strftime('%Y-%m-%d %H:%M:%S')} ---")
        return log_path
    except Exception:
        return None



# ------------------------------------------------------- window / settings
def _settings_path(db_path):
    return Path(db_path).parent / "settings.json"

def load_settings(db_path):
    """User settings in ~/.photo_sorter/settings.json.
    allow_extension_control defaults OFF: the gallery then opens in its
    own app window with a dedicated browser profile, so regular Chrome
    extensions cannot see or control the page."""
    try:
        data=json.loads(_settings_path(db_path).read_text(encoding="utf-8"))
    except Exception:
        data={}
    return {"allow_extension_control":
            bool(data.get("allow_extension_control")),
            "engines_enabled": data.get("engines_enabled") or {},
            "cloud_prompt_snoozed_until":
                data.get("cloud_prompt_snoozed_until") or 0,
            "phone_keep_awake": bool(data.get("phone_keep_awake")),
            "phone_background_sync":
                bool(data.get("phone_background_sync")),
            "phone_background_night_only":
                bool(data.get("phone_background_night_only")),
            "phone_background_last":
                data.get("phone_background_last") or {}}

def save_settings(db_path, settings):
    p=_settings_path(db_path); p.parent.mkdir(parents=True,exist_ok=True)
    cur=load_settings(db_path); cur.update(settings)
    p.write_text(json.dumps(cur,ensure_ascii=False,indent=2),encoding="utf-8")
    return cur

def _find_chromium():
    """Edge first (always on Windows), then Chrome. Returns exe or None."""
    import os, shutil
    cands=[]
    for env in ("ProgramFiles(x86)","ProgramFiles","LOCALAPPDATA"):
        base=os.environ.get(env)
        if base:
            cands += [Path(base)/"Microsoft/Edge/Application/msedge.exe",
                      Path(base)/"Google/Chrome/Application/chrome.exe"]
    for name in ("msedge","chrome","google-chrome","chromium"):
        found=shutil.which(name)
        if found: cands.append(Path(found))
    for c in cands:
        if c.exists(): return str(c)
    return None

def open_gallery_window(url, db_path):
    """Open in a separate app window (no tabs/address bar, own profile
    and taskbar icon) via Edge/Chrome --app mode. Fallback: browser."""
    exe=_find_chromium()
    if exe:
        import subprocess
        profile=Path(db_path).parent/"app-profile"
        profile.mkdir(parents=True,exist_ok=True)
        try:
            popen_hidden([exe,f"--app={url}",
                f"--user-data-dir={profile}",
                "--window-size=1400,900","--no-first-run",
                "--disable-extensions"],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            return "app-window"
        except Exception:
            pass
    webbrowser.open(url); return "browser"

def open_in_regular_chrome(url):
    """Open in the user's regular Chrome profile, where his extensions
    (e.g. Muse / other tools) live and can control the page.
    Only called when allow_extension_control is ON."""
    import os, subprocess
    exe=None
    for env in ("ProgramFiles","ProgramFiles(x86)","LOCALAPPDATA"):
        base=os.environ.get(env)
        if base:
            c=Path(base)/"Google/Chrome/Application/chrome.exe"
            if c.exists(): exe=str(c); break
    if exe:
        try:
            popen_hidden([exe,url],stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return "chrome"
        except Exception:
            pass
    webbrowser.open(url); return "browser"

def _already_running(port):
    """True if our gallery already serves on this port (double-click
    on the desktop icon should just reopen the browser tab, not start
    a second hidden server)."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/",
                                    timeout=1.5) as r:
            return "גלריית התמונות" in r.read(65536).decode(
                "utf-8", "ignore")
    except Exception:
        return False


def _spawn_restart(port, db_path, trash_dir):
    """Spawn the new version hidden (pythonw, no black window).
    It waits for this process to free the port, then serves; the
    existing app window polls and reloads itself in place."""
    exe = sys.executable or "python"
    if os.name == "nt" and exe.lower().endswith("python.exe"):
        pyw = Path(exe).with_name("pythonw.exe")
        if pyw.exists():
            exe = str(pyw)
    app_root = Path(__file__).resolve().parent.parent
    cmd = [exe, "-m", "photo_sorter", "--db", str(db_path),
           "--trash", str(trash_dir), "gui", "--port", str(port),
           "--no-browser", "--restart-wait", "60"]
    kwargs = {"cwd": str(app_root), "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL,
              "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess,
                                           "DETACHED_PROCESS", 0)
                                   | getattr(subprocess,
                                             "CREATE_NO_WINDOW", 0))
    else:
        kwargs["start_new_session"] = True
    popen_hidden(cmd, **kwargs)


def run_web(db_path: Path, trash_dir: Path, port=8765, open_browser=True,
            restart_wait=0):
    _setup_file_log(db_path)
    url = f"http://127.0.0.1:{port}/"
    if restart_wait:
        # New version after an update: wait for the old server to
        # exit and free the port instead of just opening a window.
        deadline = time.time() + restart_wait
        while time.time() < deadline and _already_running(port):
            time.sleep(0.4)
    if _already_running(port):
        print(f"הגלריה כבר רצה: {url} — פותח חלון בלבד")
        if open_browser:
            if load_settings(db_path)["allow_extension_control"]:
                open_in_regular_chrome(url)
            else:
                open_gallery_window(url, db_path)
        return
    gallery = Gallery(db_path, trash_dir)
    server = None
    for candidate in [port] + list(range(port + 1, port + 20)):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate),
                                         make_handler(gallery))
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        raise RuntimeError("לא נמצא פורט פנוי לשרת המקומי")
    url = f"http://127.0.0.1:{port}/"
    gallery.on_shutdown = server.shutdown
    gallery.port = port

    _restart_done = threading.Event()
    def _restart():
        if _restart_done.is_set():
            return  # one restart only; never a spawn loop (2.2.2)
        _restart_done.set()
        try:
            _spawn_restart(port, db_path, trash_dir)
        except Exception:
            traceback.print_exc()
            return
        time.sleep(0.4)
        try:
            server.shutdown()
        finally:
            os._exit(0)  # free the port for the new version now
    gallery.on_restart = _restart
    # A scan that was running across the update resumes by itself;
    # deep chunks also resume via the persistent queue.
    saved_job = gallery.peek_restart_job()
    resumed = gallery.resume_pending()
    if saved_job and not resumed and saved_job.get("kind") != "deep":
        try:
            gallery.start_job(saved_job["kind"],
                              saved_job.get("options") or {})
        except Exception:
            traceback.print_exc()
    print(f"גלריית התמונות פתוחה בכתובת: {url}")
    print("הכול מקומי. סגירה מהכפתור בממשק (⏻) — בלי חלון שחור.")
    if open_browser:
        def _open():
            if load_settings(db_path)["allow_extension_control"]:
                open_in_regular_chrome(url)
            else:
                open_gallery_window(url, db_path)
        threading.Timer(0.6, _open).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print("נסגר. להתראות, חיים המלך 👑")
