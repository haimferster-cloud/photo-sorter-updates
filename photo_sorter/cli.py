"""Command line interface (Hebrew help). Run: python -m photo_sorter --help"""
import argparse
import sys
from pathlib import Path

from .core import (Index, LocalClipTagger, adb_delete, adb_devices, adb_pull,
                   delete_files, delete_recommendations, duplicate_groups,
                   empty_windows_recycle_bin, is_software_photo,
                   parse_cloud_source,
                   restore_trash, scan_files, scan_folder, search,
                   semantic_search, translate_query)
from .categories import CATEGORIES

DEFAULT_HOME = Path.home() / ".photo_sorter"
DEFAULT_DB = DEFAULT_HOME / "index.db"
DEFAULT_TRASH = DEFAULT_HOME / "trash"


def _make_tagger(args):
    """VLM (heavy local) -> CLIP (heavy local) -> rules."""
    if getattr(args, "vlm", ""):
        from .vlm import OllamaVlmTagger
        vlm = OllamaVlmTagger(model=args.vlm)
        if vlm.available:
            return vlm
        print("VLM לא זמין, עובר ל-CLIP / חוקים")
    if getattr(args, "clip", False) or getattr(args, "vlm", ""):
        clip = LocalClipTagger(preset=getattr(args, "model", "auto"),
                               allow_download=getattr(args, "allow_download", False),
                               device=getattr(args, "device", "auto"))
        if clip.available:
            print(f"מודל CLIP מקומי פעיל: {clip.preset_used} על {clip.device}")
            return clip
        print("אין מודל מקומי זמין, תיוג חוקים בלבד. "
              "להתקנה: pip install open-clip-torch, ואז --clip --allow-download")
    return None


def _changes_line(stats):
    parts = [f"{stats.get('new', 0)} חדשות",
             f"{stats.get('changed', 0)} שונו",
             f"{stats.get('unchanged', 0)} ללא שינוי"]
    if stats.get("returned"):
        parts.append(f"{stats['returned']} חזרו")
    if stats.get("missing"):
        parts.append(f"{stats['missing']} נעלמו מהמקור (הוסתרו, לא נמחקו)")
    if stats.get("errors"):
        parts.append(f"{stats['errors']} שגיאות")
    return " · ".join(parts)


def _tag_and_store(index, photos, tagger, stats=None):
    """Tag only new/changed, upsert, mark disappeared as missing."""
    if stats is not None:
        changed = set(stats.get("changed_paths", []))
        photos_todo = [p for p in photos if p.path in changed]
    else:
        photos_todo = photos
    if tagger and photos_todo:
        for i, photo in enumerate(photos_todo, 1):
            tagger.tag(photo)
            if hasattr(tagger, "embed"):
                vec = tagger.embed(photo)
                if vec:
                    index.set_embedding(photo.path, vec)
            print(f"\r  מתייג רק חדשות/שונות {i}/{len(photos_todo)}", end="")
        print()
    elif tagger:
        print("אין חדשות/שונות — אין מה לתייג מחדש")
    index.upsert_many(photos)
    if stats and stats.get("missing_paths"):
        index.mark_missing(stats["missing_paths"])
    return len(photos)


def _add_model_args(p):
    p.add_argument("--clip", action="store_true",
                   help="תייג + הטמע לחיפוש חופשי עם CLIP מקומי גדול")
    p.add_argument("--model", default="auto",
                   choices=["auto", "max", "large", "balanced", "small"])
    p.add_argument("--allow-download", action="store_true",
                   help="אישור הורדת מודל בהרצה ראשונה (אחר כך אופליין)")
    p.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    p.add_argument("--vlm", default="",
                   help="VLM מקומי כבד דרך Ollama, למשל qwen2.5vl:72b")


def _fmt(photo):
    tags = ", ".join(photo.tag_names()) or "-"
    return (f"{photo.path}\n    [{photo.effective_source()}] "
            f"{photo.width}x{photo.height}  {photo.size//1024}KB  תגים: {tags}")


def main(argv=None):
    # Hebrew output on Windows consoles
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(
        prog="photo-sorter",
        description="מיון תמונות מקומי לחיים - בלי ענן, בלי AI חיצוני. "
                    "סריקה, כפילויות, תיוג מקומי, חיפוש לפי נושא, "
                    "המלצות מחיקה באישור בלבד.")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="קובץ אינדקס (ברירת מחדל: ~/.photo_sorter/index.db)")
    parser.add_argument("--trash", default=str(DEFAULT_TRASH), help="תיקיית פח מקומית")
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("scan", help="סרוק תיקיות מקומיות / גיבויים מסונכרנים")
    p.add_argument("folders", nargs="+", help="תיקיות לסריקה")
    p.add_argument("--videos", action="store_true", help="כולל וידאו")
    p.add_argument("--clip", action="store_true",
                   help="תייג עם מודל CLIP מקומי גדול (דורש open-clip-torch)")
    p.add_argument("--model", default="auto",
                   choices=["auto", "max", "large", "balanced", "small"],
                   help="גודל מודל CLIP: auto=הכי גדול עם fallback לקטן (ברירת מחדל)")
    p.add_argument("--allow-download", action="store_true",
                   help="אישור הורדת מודל בהרצה ראשונה למטמון מקומי (אחר כך אופליין)")
    p.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"],
                   help="auto=GPU אם יש, אחרת CPU")
    p.add_argument("--vlm", default="",
                   help="מודל VLM מקומי כבד דרך Ollama, למשל qwen2.5vl:72b (localhost בלבד)")

    p = sub.add_parser("adb-list", help="הצג טלפונים מחוברים ב-ADB")
    p = sub.add_parser("adb-pull", help="משוך תמונות מהטלפון למחשב")
    p.add_argument("--serial", default="", help="מספר סידורי (ברירת מחדל: הראשון)")
    p.add_argument("--dest", default=str(DEFAULT_HOME / "phone_mirror"))
    p.add_argument("--remote", nargs="*", default=["/sdcard/DCIM", "/sdcard/Pictures"])
    p.add_argument("--scan", action="store_true", help="סרוק ותייג אחרי המשיכה")

    p = sub.add_parser("search",
                       help="חיפוש חופשי: בחורה בלונדינית / טאטי / אני+בחורה")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--semantic", action="store_true",
                   help="חיפוש סמנטי CLIP (דורש הטמעות מסריקה עם --clip)")
    _add_model_args(p)

    sub.add_parser("categories", help="רשימת קטגוריות")
    sub.add_parser("duplicates", help="הצג קבוצות כפילויות")
    p = sub.add_parser("recommend", help="המלצות מחיקה עם סיבה (לא מוחק)")
    p.add_argument("--screenshot-days", type=int, default=180)

    p = sub.add_parser("delete", help="מחק קבצים שאושרו (מועבר לפח מקומי, ניתן לשחזור)")
    p.add_argument("paths", nargs="+")
    p.add_argument("--yes", action="store_true", help="אישור משתמש מפורש למחיקה")
    p.add_argument("--permanent", action="store_true", help="מחיקה לצמיתות במקום פח")
    p.add_argument("--empty-recycle-bin", action="store_true",
                   help="רוקן גם את פח המחזור של Windows")

    p = sub.add_parser("delete-recommended", help="מחק את כל ההמלצות (דורש --yes)")
    p.add_argument("--include-software", action="store_true",
                   help="כלול גם תמונות תוכנה/פרויקטים (ברירת מחדל: לא, מטופלות בסוף)")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--permanent", action="store_true")
    p.add_argument("--screenshot-days", type=int, default=180)

    p = sub.add_parser("adb-delete", help="מחק קבצים מהטלפון עצמו (דורש --yes)")
    p.add_argument("remote_paths", nargs="+")
    p.add_argument("--serial", default="")
    p.add_argument("--yes", action="store_true")

    p = sub.add_parser("sources", help="גלה מקומות גיבוי/סנכרון: מחשב + טלפון")
    p.add_argument("--serial", default="")

    p = sub.add_parser("origin",
                       help="מפת מקור: תיקייה או תמונה — מי היא, "
                            "לאן מתפזרת, מה מחיקה תעשה")
    p.add_argument("path", help="נתיב תיקייה או תמונה באינדקס")

    p = sub.add_parser("adb-pull-all",
                       help="משוך את כל התמונות מהטלפון, כל תיקייה ב-/sdcard")
    p.add_argument("--serial", default="",
                   help="טלפון ספציפי לפי serial (ברירת מחדל: "
                        "כל הטלפונים המוכנים, כל אחד בנפרד)")
    p.add_argument("--dest", default=str(DEFAULT_HOME / "phone_mirror"))
    p.add_argument("--videos", action="store_true")
    p.add_argument("--no-scan", action="store_true", help="רק משוך, בלי לתייג")
    p.add_argument("--keep-awake", action="store_true",
                   help="באישורך: מסך ער בזמן הסריקה (svc power "
                        "stayon), מוחזר בסוף. לא חובה — סריקת "
                        "רקע עובדת גם עם מסך כבוי/נעול אחרי "
                        "אישור ראשון")
    _add_model_args(p)

    p = sub.add_parser(
        "cloud-auth",
        help="חבר חשבון ענן רגיל בדפדפן דרך rclone, בלי Client ID")
    p.add_argument("service",
                   choices=["google", "microsoft", "dropbox"])
    p.add_argument("--advanced", action="store_true",
                   help="חיבור עם Client ID אישי מ-cloud.json")
    p.add_argument("--add", action="store_true",
                   help="הוסף חשבון נוסף של אותו שירות (במקביל לקיים)")
    p.add_argument("--account", default="",
                   help="חבר מחדש חשבון ספציפי לפי id מ-cloud-accounts")
    sub.add_parser("cloud-accounts",
                   help="מסך חשבונות ענן: סטטוס, חשבון, הרשאות")
    p = sub.add_parser("cloud-disconnect",
                       help="נתק חשבון ענן אחד מקומית (אחרים לא נגעו)")
    p.add_argument("service",
                   choices=["google", "microsoft", "dropbox"])
    p.add_argument("--account", default="",
                   help="id של החשבון לניתוק (ברירת מחדל: הראשון)")

    p = sub.add_parser("cloud-scan",
                       help="סרוק Drive / OneDrive / Dropbox / Photos (מוגבל)")
    p.add_argument("service",
                   choices=["drive", "onedrive", "dropbox", "photos"])
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--account", default="",
                   help="סרוק רק חשבון ספציפי לפי id (ברירת מחדל: "
                        "כל החשבונות המחוברים, כל אחד בנפרד)")
    _add_model_args(p)

    p = sub.add_parser("takeout", help="ייבא Google Takeout (כל ספריית Google Photos)")
    p.add_argument("source", help="תיקיית Takeout או קובץ ZIP")
    _add_model_args(p)

    p = sub.add_parser("people", help="אנשים: רשימה / תיוג שם / אשכולות פנים")
    p.add_argument("action", choices=["list", "tag", "untag", "cluster", "name-cluster"])
    p.add_argument("name", nargs="?", default="")
    p.add_argument("paths", nargs="*")
    p.add_argument("--query", default="", help="תייג את כל תוצאות החיפוש הזה")
    p.add_argument("--cluster-id", type=int, default=0)
    p.add_argument("--allow-download", action="store_true",
                   help="אישור הורדת מודל פנים בהרצה ראשונה")

    p = sub.add_parser("delete-everywhere",
                       help="מחק תמונה מכל המקורות (מחשב/טלפון/Drive/OneDrive)")
    p.add_argument("paths", nargs="+", help="נתיב באינדקס או sha256")
    p.add_argument("--yes", action="store_true", help="אישור מפורש")
    p.add_argument("--permanent", action="store_true")

    p = sub.add_parser("scan-pc",
                       help="סרוק את כל המחשב: כל הכוננים ותיקיות המשתמש "
                            "(בלי מערכת/מטמון/התוכנית עצמה)")
    p.add_argument("--user-only", action="store_true",
                   help="רק Pictures/Desktop/Downloads/Documents/Videos ומסונכרנות")
    p.add_argument("--drives", nargs="*", default=None,
                   help="רק כוננים אלה, למשל: --drives C D")
    p.add_argument("--include", nargs="*", default=None,
                   help="תיקיות נוספות לסריקה (גובר על החרגות מערכת)")
    p.add_argument("--exclude", nargs="*", default=None,
                   help="תיקיות להחרגה מהסריקה")
    p.add_argument("--videos", action="store_true", help="כולל וידאו")
    p.add_argument("--dry-run", action="store_true",
                   help="רק ספור קבצים וגודל, בלי לתייג/לשמור")
    p.add_argument("--list-roots", action="store_true",
                   help="הצג כוננים/תיקיות שייסרקו וצא")
    p.add_argument("--save", action="store_true",
                   help="שמור את הבחירות (include/exclude/drives/user-only) "
                        "לסריקות הבאות")
    p.add_argument("--reset-config", action="store_true",
                   help="מחק בחירות שמורות של סריקת מחשב")
    p.add_argument("--retag-all", action="store_true",
                   help="תייג מחדש גם קבצים שלא השתנו")
    _add_model_args(p)

    sub.add_parser("pc-folders",
                   help="הצג כוננים ותיקיות משתמש שסריקת המחשב תכלול")

    p = sub.add_parser("discover",
                       help="שלב 1: אתר את כל התמונות בכל המקורות "
                            "(מטא-דאטה בלבד, בלי סריקה עמוקה)")
    p.add_argument("--scope", default="all",
                   choices=["all", "scan_pc", "phone", "cloud_drive",
                            "cloud_onedrive", "cloud_dropbox",
                            "scan_folder", "takeout"])
    p.add_argument("--folder", default="", help="תיקייה/Takeout אם נבחר")
    p.add_argument("--user-only", action="store_true")
    p.add_argument("--videos", action="store_true")
    _add_model_args(p)
    p.add_argument("--faces", action="store_true", default=True,
                   help="תיוג פנים בשלב העמוק (ברירת מחדל)")
    p.add_argument("--no-faces", dest="faces", action="store_false")

    p = sub.add_parser("approve",
                       help="שלב 2+3: אשר מקורות והתחל סריקה עמוקה "
                            "בצ'אנקים לפי עדיפות")
    p.add_argument("--all", action="store_true", help="אשר את כל המקורות")
    p.add_argument("--source", nargs="*", default=[],
                   help="מקורות לאישור, למשל pc onedrive")
    p.add_argument("--yes", action="store_true", help="אישור מפורש")
    p.add_argument("--cloud", nargs="*", default=[],
                   help="אישור נפרד למקור ענן/חשבון "
                        "(onedrive, onedrive:acct-..., google-drive:acct-...): "
                        "הסריקה העמוקה תוריד חדשות/שונות דרך ה-API")
    _add_model_args(p)
    p.add_argument("--faces", action="store_true", default=True)
    p.add_argument("--no-faces", dest="faces", action="store_false")

    p = sub.add_parser("deep",
                       help="המשך צ'אנקים ממתינים (אחרי סגירה/עצירה)")
    _add_model_args(p)
    p.add_argument("--faces", action="store_true", default=True)
    p.add_argument("--no-faces", dest="faces", action="store_false")

    p = sub.add_parser("faces",
                       help="תיוג פנים ושמות מקומי (InsightFace/SFace)")
    p.add_argument("--allow-download", action="store_true",
                   help="אישור הורדת מודל פנים בהרצה ראשונה")

    p = sub.add_parser("engines",
                       help="קטלוג מנועי תיוג מקומיים: רשימה/התקנה/תיוג")
    p.add_argument("action", nargs="?", default="list",
                   choices=["list", "install", "tag"])
    p.add_argument("engine", nargs="?", default="",
                   help="מזהה מנוע, או all להתקנת כל המופעלים")
    p.add_argument("--yes", action="store_true",
                   help="אישור התקנה והורדת מודל")
    p.add_argument("--allow-download", action="store_true",
                   help="אישור הורדת מודל בתיוג")

    p = sub.add_parser("background-worker",
                       help="עובד רקע: תור קבוע, תהליכים נפרדים, "
                            "ממשיך גם כשהחלון סגור")
    p.add_argument("--shard", type=int, default=None)
    p.add_argument("--workers", type=int, default=None)
    p = sub.add_parser("background",
                       help="סטטוס רקע / משימה מתוזמנת / מדידת קצב")
    p.add_argument("action", nargs="?", default="status",
                   choices=["status", "install-task",
                            "remove-task", "benchmark"])
    p.add_argument("--yes", action="store_true",
                   help="אישור התקנה/הסרה של משימה מתוזמנת")
    sub.add_parser("restore", help="שחזר מהפח המקומי")
    sub.add_parser("version", help="הצג גרסה מותקנת")
    p = sub.add_parser("update-check", help="בדוק אם יש גרסה חדשה")
    p.add_argument("--url", default="", help="קישור קבוע ל-version.json (נשמר)")
    p = sub.add_parser("update", help="עדכן לגרסה חדשה (קבצי תוכנית בלבד, עם גיבוי)")
    p.add_argument("--url", default="", help="קישור קבוע ל-version.json (נשמר)")
    p.add_argument("--zip", default="", help="עדכן מ-ZIP מקומי קטן")
    sub.add_parser("update-rollback", help="שחזר את הגרסה הקודמת מהגיבוי")
    sub.add_parser("stats", help="סטטיסטיקה")
    p = sub.add_parser("gui",
                       help="פתח את הגלריה המודרנית בדפדפן (מקומי בלבד)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true",
                   help="אל תפתח דפדפן אוטומטית")
    p.add_argument("--restart-wait", type=int, default=0,
                   help="חכה שהשרת הישן ייסגר (הפעלה מחדש אחרי עדכון)")
    p.add_argument("--tk", action="store_true",
                   help="הממשק הישן (tkinter) במקום הגלריה החדשה")

    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return 0

    if args.cmd in ("version", "update-check", "update", "update-rollback"):
        from . import updater
        try:
            if args.cmd == "version":
                print(f"גרסה מותקנת: {updater.current_version()}")
                print(f"קישור עדכונים: {updater.get_update_url() or '(לא הוגדר)'}")
            elif args.cmd == "update-check":
                if args.url:
                    updater.set_update_url(args.url)
                info = updater.check_update()
                print(f"מותקן: {info['current']} | אחרון בערוץ: {info['latest']}")
                print("יש עדכון! הרץ: python -m photo_sorter update"
                      if info["update_available"] else "אתה על הגרסה האחרונה.")
                if info["changelog"]:
                    print("מה חדש:", info["changelog"])
            elif args.cmd == "update":
                if args.zip:
                    r = updater.apply_zip(Path(args.zip).expanduser())
                    print(f"עודכן לגרסה {r['version']} ({len(r['replaced'])} קבצים).")
                    print(f"גיבוי הגרסה הקודמת: {r['backup']}")
                else:
                    if args.url:
                        updater.set_update_url(args.url)
                    r = updater.apply_update()
                    if r.get("updated"):
                        print(f"עודכן מ-{r['from']} ל-{r['version']} "
                              f"({len(r['replaced'])} קבצים).")
                        print(f"גיבוי הגרסה הקודמת: {r['backup']}")
                        if r.get("changelog"):
                            print("מה חדש:", r["changelog"])
                    else:
                        print(f"כבר על הגרסה האחרונה ({r['current']}).")
                print("סגור את הגלריה מהכפתור בממשק ופתח שוב מהאייקון.")
            else:
                r = updater.rollback()
                print(f"שוחזר מגיבוי {r['backup']} — גרסה {r['version']}.")
                print("סגור את הגלריה מהכפתור בממשק ופתח שוב מהאייקון.")
            return 0
        except Exception as e:
            print(f"שגיאת עדכון: {e}")
            return 1

    index = Index(Path(args.db))

    if args.cmd == "categories":
        for cat in CATEGORIES:
            print(cat)
        return 0

    if args.cmd == "scan":
        tagger = _make_tagger(args)
        total = 0
        for folder in args.folders:
            root = Path(folder).expanduser()
            if not root.exists():
                print(f"לא קיים, דולג: {root}")
                continue
            print(f"בודק שינויים ב-{root} מול הזיכרון ...")
            stats = {}
            photos = scan_folder(root, include_videos=args.videos,
                                 existing=index.existing_map(),
                                 stats_out=stats,
                                 progress=lambda n, p: print(f"\r  נבדקו {n}", end=""))
            print()
            _tag_and_store(index, photos, tagger, stats=stats)
            total += len(photos)
            print(f"  {len(photos)} תמונות · {_changes_line(stats)}")
        print(f"סה\"כ באינדקס: {index.count()} (נסרקו עכשיו {total})")
        return 0

    if args.cmd == "adb-list":
        from .sources import phones_state
        phones = phones_state()
        adb = phones["adb"]
        if adb["found"]:
            print(f"✅ ADB קיים במחשב: {adb['path']} ({adb['source']}) "
                  "— לא הורד כלום")
        else:
            print("○ לא נמצא ADB בכל המחשב (נבדקו: "
                  + ", ".join(adb["searched"]) + ") — התקנה "
                  "בלחיצה אחת ממסך החשבונות בגלריה, רק באישורך.")
        print(phones["summary"])
        for dev in phones["devices"]:
            print(f"📱 {dev['label']} ({dev['serial']}, "
                  f"{dev['connection']}): {dev['state_label']}")
            if dev.get("lock_label"):
                print(f"   {dev['lock_label']}"
                      + (" · 🔌 בטעינה" if dev.get("charging")
                         else "")
                      + (f" · 🔋 {dev['battery_level']}%"
                         if dev.get("battery_level") is not None
                         else ""))
            print(f"   {dev['action']}")
        if not phones["devices"]:
            print("מה לעשות:")
            for step in phones["instructions"]:
                print(f"  - {step}")
        return 0

    if args.cmd == "adb-pull":
        devices, err = adb_devices()
        if not args.serial and len(devices) > 1:
            print("מחוברים כמה טלפונים — ציין --serial כדי לא "
                  "לערבב: " + ", ".join(devices))
            return 1
        serial = args.serial or (devices[0] if devices else "")
        if not serial:
            print(err or "לא נמצא טלפון. חבר ב-USB, הפעל USB debugging, ובדוק: adb-list")
            return 1
        files, log = adb_pull(serial, args.remote, Path(args.dest))
        for line in log:
            print(line)
        print(f"נמשכו {len(files)} קבצים ל-{args.dest}")
        if args.scan:
            stats = {}
            photos = scan_folder(Path(args.dest) / serial,
                                 source=f"adb:{serial}",
                                 existing=index.existing_map(),
                                 stats_out=stats, complete=False)
            index.upsert_many(photos)
            print(f"{len(photos)} תמונות מהטלפון · {_changes_line(stats)}")
        return 0

    if args.cmd == "search":
        from .people import People
        photos = index.all()
        results = search(photos, args.query,
                         people_map=People(Path(args.db)).all_map())
        if args.semantic:
            tagger = _make_tagger(args) if (args.clip or args.vlm) else None
            if tagger is None:
                # try cached CLIP without download for the query vector
                clip = LocalClipTagger(preset=args.model, device=args.device)
                tagger = clip if clip.available else None
            if tagger and hasattr(tagger, "embed_text"):
                qvec = tagger.embed_text(translate_query(args.query))
                if qvec:
                    sem = semantic_search(photos, index.embeddings(), qvec,
                                          top=args.limit)
                    seen = {p.path for p in results}
                    results = results + [p for p in sem if p.path not in seen]
                    print(f"(כולל {len(sem)} תוצאות סמנטיות CLIP)")
            else:
                print("אין מודל CLIP במטמון לחיפוש סמנטי; מוצג חיפוש טקסט בלבד.")
        print(f"נמצאו {len(results)} תוצאות עבור '{args.query}'")
        for photo in results[:args.limit]:
            print(_fmt(photo))
        return 0

    if args.cmd == "duplicates":
        groups = duplicate_groups(index.all())
        print(f"{len(groups)} קבוצות כפילויות")
        for i, group in enumerate(groups, 1):
            print(f"\nקבוצה {i}:")
            for photo in group:
                print("  " + _fmt(photo).replace("\n", "\n  "))
        return 0

    if args.cmd == "recommend":
        recs = delete_recommendations(index.all(), screenshot_days=args.screenshot_days)
        print(f"{len(recs)} המלצות מחיקה (שום דבר לא נמחק בלי אישור):")
        for rec in recs:
            print(f"- {rec['photo'].path}\n  סיבה: {rec['reason']}")
        if recs:
            print("\nלמחיקה אחרי בדיקה:  photo-sorter delete-recommended --yes")
        return 0

    if args.cmd == "delete":
        result = delete_files(args.paths, Path(args.trash),
                              approved=args.yes, permanent=args.permanent)
        for line in result["log"]:
            print(line)
        if result["deleted"]:
            index.remove(result["deleted"])
            if args.empty_recycle_bin and args.yes:
                print(empty_windows_recycle_bin())
        return 0

    if args.cmd == "delete-recommended":
        recs = delete_recommendations(index.all(), screenshot_days=args.screenshot_days)
        if not args.include_software:
            recs = [r for r in recs if not is_software_photo(r["photo"])]
        paths = [r["photo"].path for r in recs]
        print(f"{len(paths)} קבצים מומלצים למחיקה")
        result = delete_files(paths, Path(args.trash),
                              approved=args.yes, permanent=args.permanent)
        for line in result["log"]:
            print(line)
        if result["deleted"]:
            index.remove(result["deleted"])
        return 0

    if args.cmd == "adb-delete":
        devices, err = adb_devices()
        if not args.serial and len(devices) > 1:
            print("מחוברים כמה טלפונים — מחיקה חייבת --serial "
                  "ספציפי כדי לא למחוק מהטלפון הלא נכון: "
                  + ", ".join(devices))
            return 1
        serial = args.serial or (devices[0] if devices else "")
        if not serial:
            print(err or "לא נמצא טלפון ב-ADB")
            return 1
        for line in adb_delete(serial, args.remote_paths, approved=args.yes):
            print(line)
        return 0

    if args.cmd == "origin":
        from .origin import build_origin_map, classify_folder
        target = Path(args.path).expanduser()
        photos = index.all()
        photo = next((p for p in photos
                      if p.path == str(target)
                      or p.sha256 == args.path), None)
        if photo is not None:
            m = build_origin_map(photo, photos)
            print(f"🗺️ מפת מקור: {m['path']} · {m['copy_count']} "
                  "עותקים ידועים")
            for c in m["copies"]:
                print(f"\n{c['label']}\n  {c['remote_path'] or c['path']}")
                if c["spreads_to"]:
                    print("  מתפזר ל: " + " · ".join(c["spreads_to"]))
                print(f"  מחיקה מכאן: {c['delete_effect']}")
            for w in m["warnings"]:
                print(f"⚠️ {w}")
            return 0
        o = classify_folder(target)
        print(f"🗺️ {o['path']}\n{o['label']} · מסלול סריקה: "
              f"{o['scan_route']} · ביטחון: {o['confidence']}")
        for e in o["evidence"]:
            print(f"  ראיה: {e}")
        print(f"  מחיקה: {o['delete_propagation']}")
        for w in o["warnings"]:
            print(f"  ⚠️ {w}")
        return 0

    if args.cmd == "sources":
        from .sources import discover_all
        devices, err = adb_devices()
        serial = args.serial or (devices[0] if devices else "")
        report = discover_all(serial=serial)
        from . import computer
        roots, _, _, info = computer.pc_roots()
        print("מחשב: כוננים " + (", ".join(
            f"{letter}: ({kind})" for letter, kind in info["drives"]) or "-")
            + " | סריקת כל המחשב: scan-pc (כל הכוננים, בלי מערכת/מטמון)")
        print("תיקיות משתמש: " + ", ".join(
            f"{f['label']}={f['path']}" for f in info["user_folders"]
            if f["exists"]))
        print("תיקיות במחשב והמקור שלהן (פעיל/מנותק/אפליקציה):")
        from .origin import classify_folder
        for f in report["local_folders"]:
            o = classify_folder(f["path"])
            print(f"  {f['label']}: {f['path']}")
            print(f"    {o['label']} · מסלול סריקה: {o['scan_route']}")
            for e in o["evidence"]:
                print(f"    ראיה: {e}")
            for w in o["warnings"]:
                print(f"    ⚠️ {w}")
        from .sources import phones_state
        phones = phones_state()
        print(f"\n📱 טלפונים: {phones['summary']}")
        for dev in phones["devices"]:
            print(f"  📱 {dev['label']} ({dev['serial']}): "
                  f"{dev['state_label']} — {dev['action']}")
        if serial:
            print(f"\nאפליקציות גיבוי/סנכרון בטלפון {serial}:")
            for app in report["phone_apps"]:
                print(f"  {app['name']} ({app['package']})")
            print("\nתיקיות תמונות ידועות בטלפון:")
            for d in report["phone_dirs"]:
                print(f"  {d}")
        else:
            print("\nלא מחובר טלפון ב-ADB לבדיקת אפליקציות גיבוי.")
        print("\nGoogle Photos בענן: ה-API רואה רק תוכן שהאפליקציה יצרה; "
              "לספרייה המלאה השתמש ב-Takeout.")
        return 0

    if args.cmd == "adb-pull-all":
        from .sources import (PhoneKeepAwake, adb_pull_all,
                              phones_state, wait_for_phone_unlock)
        phones = phones_state()
        ready = [d for d in phones["devices"] if d["ready"]
                 and (not args.serial
                      or d["serial"] == args.serial)]
        if not ready:
            print(phones["summary"])
            for dev in phones["devices"]:
                print(f"📱 {dev['label']} ({dev['serial']}): "
                      f"{dev['state_label']} — {dev['action']}")
            return 1
        for dev in ready:
            serial = dev["serial"]
            print(f"📱 {dev['label']} ({serial})")
            pull_stats = {}
            with PhoneKeepAwake(serial,
                                enabled=args.keep_awake):
                paths, remote_map = adb_pull_all(
                    serial, Path(args.dest),
                    include_videos=args.videos,
                    stats_out=pull_stats,
                    progress=lambda i, n: print(
                        f"\r  בודק שינויים {i}/{n}", end=""))
                if not paths and dev.get("locked"):
                    ok, _power = wait_for_phone_unlock(serial)
                    if ok:
                        paths, remote_map = adb_pull_all(
                            serial, Path(args.dest),
                            include_videos=args.videos,
                            stats_out=pull_stats)
            print()
            if not args.no_scan:
                stats = {}
                photos = scan_files(
                    paths, source=f"adb:{serial}",
                    remote_map=remote_map,
                    existing=index.existing_map(),
                    stats_out=stats,
                    complete=bool(pull_stats.get("complete")),
                    progress=lambda i, n: print(
                        f"\r  בודק מול הזיכרון {i}/{n}", end=""))
                print()
                print(_changes_line(stats))
                _tag_and_store(index, photos,
                               _make_tagger(args), stats=stats)
        print(f"באינדקס: {index.count()} תמונות מכל המקורות")
        return 0

    if args.cmd == "cloud-accounts":
        from . import cloud
        from .sources import phones_state
        phones = phones_state()
        adb = phones["adb"]
        print(f"📱 טלפונים: {phones['summary']}")
        print("   ADB: " + (f"קיים {adb['path']} ({adb['source']})"
                            if adb["found"] else "לא נמצא במחשב"))
        for dev in phones["devices"]:
            print(f"   📱 {dev['label']} ({dev['serial']}): "
                  f"{dev['state_label']}")
        for prov in cloud.accounts_state()["providers"]:
            status = ("מחובר" if prov["connected"] else
                      "ידני / אין API" if prov["manual"] else "לא מחובר")
            print(f"{prov['icon']} {prov['name']}: {status}"
                  + (f" ({prov['accounts_count']} חשבון/ות)"
                     if prov["connected"] else "")
                  + f"\n   {prov['read_label']}")
            print(f"   {prov['delete_label']}")
            for acct in prov.get("accounts", []):
                print(f"   👤 {acct['display_name']}"
                      + (f" · {acct['email']}" if acct["email"]
                         and acct["email"] != acct["display_name"]
                         else "")
                      + f" · id={acct['id']} · מקור={acct['source_id']}"
                      + f" · {'מחובר' if acct['connected'] else 'לא מחובר'}"
                      + (f" · {acct['method']}" if acct["method"]
                         else ""))
        return 0

    if args.cmd == "cloud-disconnect":
        from . import cloud
        result = cloud.disconnect(args.service,
                                  args.account or None)
        print(f"נותק מקומית: {args.service} "
              f"({result['account_id']}). חשבונות אחרים ותמונות "
              "הענן לא נגעו.")
        return 0

    if args.cmd == "cloud-auth":
        from . import cloud
        try:
            account = cloud.connect(
                args.service,
                mode="advanced" if args.advanced else "regular",
                account_id=args.account or None, add=args.add)
            who = account.get("email") or \
                account.get("display_name") or \
                account.get("name") or ""
            nxt = {"google": "drive", "microsoft": "onedrive",
                   "dropbox": "dropbox"}[args.service]
            print(f"מחובר ל-{args.service}"
                  + (f" ({who})" if who else "")
                  + f". החיבור לא הוריד תמונות. עכשיו: cloud-scan {nxt}")
        except Exception as e:
            print(e)
            return 1
        return 0

    if args.cmd == "cloud-scan":
        from . import cloud
        try:
            if args.service == "photos":
                items = cloud.photos_list_app_created(
                    account_id=args.account or "main")
                for item in items[:20]:
                    print(item.get("filename"), item.get("id"))
                print("לספרייה המלאה: הורד Google Takeout והרץ takeout <zip>")
                return 0
            service = {"drive": "google", "onedrive": "microsoft",
                       "dropbox": "dropbox"}[args.service]
            accounts = cloud.connected_accounts(service)
            if args.account:
                accounts = [a for a in accounts
                            if a["id"] == args.account]
            if not accounts:
                print(f"לא מחובר חשבון {cloud.SERVICE_LABELS[service]}"
                      " — חבר במסך החשבונות או cloud-auth "
                      f"{service} (אפשר כמה במקביל: --add)")
                return 1
            for account in accounts:
                print(f"☁️ {cloud.source_label(account['source_id'])}")
                mirror_stats = {}
                paths, id_map = cloud.mirror_account(
                    service, account["id"], limit=args.limit,
                    stats_out=mirror_stats)
                stats = {}
                photos = scan_files(
                    paths, source=account["source_id"],
                    cloud_map=id_map,
                    existing=index.existing_map(),
                    stats_out=stats,
                    complete=bool(mirror_stats.get("complete")))
                print(_changes_line(stats))
                _tag_and_store(index, photos,
                               _make_tagger(args), stats=stats)
        except Exception as e:
            print(e)
            return 1
        print(f"באינדקס: {index.count()} תמונות מכל המקורות")
        return 0

    if args.cmd == "takeout":
        from . import cloud
        from .people import People
        paths, info = cloud.takeout_import(Path(args.source).expanduser())
        stats = {}
        photos = scan_files(paths, source="google-photos-takeout",
                            existing=index.existing_map(), stats_out=stats,
                            complete=False)
        for photo in photos:
            meta = info.get(photo.path, {})
            if meta.get("description"):
                photo.caption = meta["description"]
            if meta.get("people"):
                photo.people = meta["people"]
        print(_changes_line(stats))
        _tag_and_store(index, photos, _make_tagger(args), stats=stats)
        people = People(Path(args.db))
        for photo in photos:
            for name in photo.people:
                people.tag_paths([photo.path], name, source="takeout")
        print(f"באינדקס: {index.count()} תמונות מכל המקורות")
        return 0

    if args.cmd == "people":
        from .people import People
        people = People(Path(args.db))
        if args.action == "list":
            for person in people.list_people():
                print(f"{person['name']}: {person['photos']} תמונות")
            return 0
        if args.action == "cluster":
            result = people.cluster_faces(
                index.all(),
                allow_download=getattr(args, "allow_download", False))
            if result["error"]:
                print(result["error"])
                return 1
            for cl in result["clusters"]:
                print(f"אשכול {cl['cluster_id']}: {cl['photos']} תמונות, "
                      f"למשל {cl['paths'][0]}")
            print("למתן שם: people name-cluster <שם> --cluster-id <מספר>")
            return 0
        if args.action == "name-cluster":
            n = people.name_cluster(args.cluster_id, args.name)
            print(f"תויגו {n} תמונות בשם {args.name}")
            return 0
        paths = list(args.paths)
        if args.query:
            paths += [p.path for p in search(index.all(), args.query,
                                             people_map=people.all_map())]
        if not args.name or not paths:
            print("צריך שם ונתיבים, או --query")
            return 1
        if args.action == "tag":
            n = people.tag_paths(paths, args.name)
            print(f"תויגו {n} תמונות בשם {args.name}. חיפוש: search \"{args.name}\"")
        else:
            print(f"הוסר התיוג {args.name} מ-{people.untag_paths(paths, args.name)}")
        return 0

    if args.cmd == "delete-everywhere":
        from . import cloud
        photos = index.all()
        targets = []
        for key in args.paths:
            targets += [p for p in photos
                        if p.path == key or p.sha256 == key]
        # every copy of the same image, all sources
        hashes = {p.sha256 for p in targets if p.sha256}
        copies = [p for p in photos if p.sha256 in hashes] or targets
        print(f"{len(copies)} עותקים בכל המקורות:")
        from .origin import deletion_preview
        preview = deletion_preview([p.path for p in targets], photos,
                                   everywhere=True)
        for c in preview["copies"]:
            print(f"  [{c['label']}] {c['path']}"
                  + (f"  טלפון:{c['remote_path']}" if c["remote_path"] else "")
                  + (f"  ענן:{c['cloud_id']}" if c["cloud_id"] else ""))
            print(f"    מחיקה מכאן: {c['delete_effect']}")
        for line in preview["spreads"]:
            print(f"  🌍 יתפשט: {line}")
        for line in preview["survives"]:
            print(f"  ⚠️ יישאר: {line}")
        for w in preview["warnings"]:
            print(f"  ⚠️ {w}")
        if not args.yes:
            print("לא נמחק כלום. לאישור הוסף --yes")
            return 0
        for p in copies:
            if p.source.startswith("adb:") and p.remote_path:
                serial = p.source.split(":", 1)[1]
                for line in adb_delete(serial, [p.remote_path], approved=True):
                    print(line)
            service, account_id = parse_cloud_source(
                p.effective_source())
            if service and p.cloud_id:
                print(cloud.delete_copy(
                    service, p.cloud_id, approved=True,
                    account_id=account_id,
                    permanent=args.permanent))
            elif p.synced_source():
                print(f"{p.effective_source()}: עותק בתיקייה מסונכרנת — "
                      f"מחיקת הקובץ המקומי תתפשט לענן: {p.path}")
            if p.source == "google-photos-takeout":
                print("Google Photos: אין מחיקת API. מחק ידנית ב-photos.google.com "
                      "(העותק המקומי יימחק כאן).")
        result = delete_files([p.path for p in copies], Path(args.trash),
                              approved=True, permanent=args.permanent)
        for line in result["log"]:
            print(line)
        index.remove(result["deleted"])
        return 0

    if args.cmd in ("scan-pc", "pc-folders"):
        from . import computer
        if args.cmd == "scan-pc" and args.reset_config:
            computer.save_config({"include": [], "exclude": [],
                                  "drives": [], "user_only": False})
            print("בחירות סריקת המחשב אופסו.")
            return 0
        saved = computer.load_config()
        if args.cmd == "pc-folders":
            user_only = saved["user_only"]
            drives = saved["drives"] or None
            include, exclude = saved["include"], saved["exclude"]
        else:
            user_only = args.user_only or saved["user_only"]
            drives = args.drives if args.drives is not None \
                else (saved["drives"] or None)
            include = list(saved["include"]) + list(args.include or [])
            exclude = list(saved["exclude"]) + list(args.exclude or [])
            if args.save:
                computer.save_config({"include": include, "exclude": exclude,
                                      "drives": drives or [],
                                      "user_only": user_only})
                print(f"הבחירות נשמרו ל-{computer.CONFIG_PATH}")
        roots, _, _, info = computer.pc_roots(
            user_only=user_only, drives=drives,
            include=include, exclude=exclude)
        print("כוננים במחשב: " + (", ".join(
            f"{letter}: ({kind})" for letter, kind in info["drives"])
            or "לא Windows / לא נמצאו"))
        print("תיקיות משתמש:")
        for f in info["user_folders"]:
            print(f"  {f['label']}: {f['path']}"
                  + ("" if f["exists"] else "  (לא קיימת)"))
        print("ייסרק (שורשים):")
        for r in roots:
            print(f"  {r}")
        if exclude:
            print("מוחרג:")
            for e in exclude:
                print(f"  {e}")
        print("תמיד מוחרג: Windows/Program Files/AppData/מטמונים/"
              "התוכנית עצמה (~/.photo_sorter, פח, מראות, מודלים)")
        if args.cmd == "pc-folders" or args.list_roots:
            return 0
        if args.dry_run:
            stats = computer.count_pc_files(
                user_only=user_only, drives=drives, include=include,
                exclude=exclude, include_videos=args.videos)
            print(f"\nתצוגה מקדימה: {stats['count']} קבצי תמונה"
                  f"{'/וידאו' if args.videos else ''}, "
                  f"{stats['bytes'] / 1e9:.2f}GB, "
                  f"דולגו {stats['skipped_dirs']} תיקיות מערכת/מטמון. "
                  "שום דבר לא נשמר.")
            return 0
        existing = index.existing_map()
        print("בודק שינויים בכל המחשב מול הזיכרון (רק שם/גודל/זמן; "
              "ללא שינוי מדולג בלי hash/תיוג)...")
        photos, stats = computer.scan_pc(
            existing=existing, user_only=user_only, drives=drives,
            include=include, exclude=exclude, include_videos=args.videos,
            progress=lambda n, p: print(f"\r  נבדקו {n}", end=""))
        print()
        tagger = _make_tagger(args)
        if tagger:
            changed = set(stats["changed_paths"])
            todo = photos if args.retag_all else \
                [p for p in photos if p.path in changed]
            for i, photo in enumerate(todo, 1):
                tagger.tag(photo)
                if hasattr(tagger, "embed"):
                    vec = tagger.embed(photo)
                    if vec:
                        index.set_embedding(photo.path, vec)
                print(f"\r  מתייג {i}/{len(todo)}", end="")
            print()
        index.upsert_many(photos)
        if stats.get("missing_paths"):
            index.mark_missing(stats["missing_paths"])
        print(f"מהמחשב: {len(photos)} תמונות · {_changes_line(stats)} · "
              f"דולגו {stats['skipped_dirs']} תיקיות מערכת/מטמון")
        print(f"סה\"כ באינדקס (גלריה אחת): {index.count()} מכל המקורות")
        return 0

    if args.cmd == "background-worker":
        from . import background
        if args.shard is not None:
            return background.worker_child(
                Path(args.db), args.shard,
                args.workers or background.worker_count())
        return background.supervisor(Path(args.db), args.workers)

    if args.cmd == "background":
        from . import background
        if args.action == "status":
            state = background.job_state(Path(args.db))
            print(f"workers={background.worker_count()} "
                  f"gpu={background.gpu_available()} "
                  f"scheduled={background.scheduled_task_state()}")
            print(state or "אין עבודת רקע")
            return 0
        if args.action == "benchmark":
            print(background.benchmark(Path(args.db)))
            return 0
        if not args.yes:
            print("לאישור הוסף --yes")
            return 0
        result = (background.install_scheduled_task(Path(args.db))
                  if args.action == "install-task"
                  else background.remove_scheduled_task())
        print(result["message"])
        return 0 if result.get("ok") else 1

    if args.cmd == "engines":
        from .engines import catalog_state
        from .webapp import Gallery, load_settings
        gallery = Gallery(Path(args.db), Path(args.trash))
        enabled = load_settings(Path(args.db)).get(
            "engines_enabled", {})
        if args.action == "list":
            for e in catalog_state(enabled):
                print(f"{e['icon']} {e['id']}: {e['name']} · "
                      f"{'מותקן' if e['installed'] else 'לא מותקן'} · "
                      f"{'מופעל' if e['enabled'] else 'כבוי'} · "
                      f"{e['model_size']}")
            return 0
        if not args.yes and args.action == "install":
            print("התקנה מורידה חבילות ומודל. לאישור הוסף --yes")
            return 0
        from .webapp import Job
        if args.action == "install":
            ids = [e["id"] for e in catalog_state(enabled)
                   if e["enabled"] and not e["builtin"]
                   and not e["external_app"]] \
                if args.engine in ("", "all") else [args.engine]
            job = Job("engine-install", "engine-install")
            gallery.jobs[job.id] = job
            gallery._run_job(job, {"engines": ids,
                                   "allow_download": True})
        else:
            # Parallel background workers, waited on here so CLI
            # still reports a final measured rate.
            from . import background
            ids = background.enqueue_engines(
                Path(args.db), gallery._enabled_engines({}))
            print(f"תור רקע: {ids} · "
                  f"{background.worker_count()} workers")
            background.supervisor(Path(args.db))
            state = background.job_state(Path(args.db), ids[-1])
            print(state)
            return 0
        for line in job.log:
            print(line)
        return 0 if job.status == "done" else 1

    if args.cmd in ("discover", "approve", "deep", "faces"):
        import time as _time
        from .webapp import Gallery, Job
        gallery = Gallery(Path(args.db), Path(args.trash))

        def run_sync(kind, options):
            job = Job(kind, kind)
            gallery.jobs[job.id] = job
            gallery._run_job(job, options)
            for line in job.log:
                print(line)
            return job

        model_opts = {
            "clip": getattr(args, "clip", False),
            "vlm": getattr(args, "vlm", ""),
            "model": getattr(args, "model", "auto"),
            "device": getattr(args, "device", "auto"),
            "faces": getattr(args, "faces", True),
            "allow_download": getattr(args, "allow_download", False),
        }
        if args.cmd == "discover":
            job = run_sync("discover", {
                **model_opts, "scope": args.scope,
                "folder": args.folder, "source": args.folder,
                "user_only": args.user_only, "videos": args.videos})
            if job.status == "done":
                state = gallery.plan_state()
                for src in state["plan"]["sources"]:
                    print(f"  מקור {src['id']}: {src['count']} תמונות "
                          f"({src['new']} חדשות, {src['changed']} שונו, "
                          f"{src['unchanged']} ללא שינוי)")
                print("לאישור: approve --all --yes")
            return 0 if job.status == "done" else 1
        if args.cmd == "faces":
            job = run_sync("faces", model_opts)
            return 0 if job.status == "done" else 1
        if args.cmd == "deep":
            job = run_sync("deep", model_opts)
            return 0 if job.status == "done" else 1
        # approve
        if not args.yes:
            print("לא אושר כלום. לאישור מקורות הוסף --yes")
            return 0
        state = gallery.plan_state()
        if not state["plan"]:
            print("אין תוכנית גילוי. קודם: discover")
            return 1
        sources = [s["id"] for s in state["plan"]["sources"]] \
            if args.all else args.source
        result = gallery.approve_plan(sources, model_opts,
                                      cloud_confirm=args.cloud)
        if result.get("error") and not result.get("job"):
            print(result["error"])
            return 1
        print(f"אושר: {result['queued']} תמונות לצ'אנקים, "
              f"{result['unchanged']} ללא שינוי דולגו")
        job_id = (result.get("job") or {}).get("id")
        while job_id:
            job = gallery.jobs.get(job_id)
            if not job or job.status != "running":
                if job:
                    print(job.result)
                break
            _time.sleep(0.5)
        return 0

    if args.cmd == "restore":
        for line in restore_trash(Path(args.trash)):
            print(line)
        return 0

    if args.cmd == "stats":
        photos = index.all()
        print(f"תמונות באינדקס: {len(photos)}")
        missing_n = index.count(include_missing=True) - len(photos)
        if missing_n:
            print(f"נעלמו מהמקור (מוסתרות, נשמרות בזיכרון): {missing_n}")
        from collections import Counter
        software_n = sum(1 for p in photos if is_software_photo(p))
        print(f"אישיות: {len(photos) - software_n} · "
              f"תמונות תוכנה/פרויקטים: {software_n} (מוסתרות כברירת מחדל)")
        for source, n in Counter(p.effective_source()
                                 for p in photos).most_common():
            print(f"  מקור {source}: {n}")
        counter = Counter(t for p in photos for t in p.tag_names())
        for tag, n in counter.most_common():
            print(f"  {tag}: {n}")
        print(f"קבוצות כפילויות: {len(duplicate_groups(photos))}")
        print(f"המלצות מחיקה: {len(delete_recommendations(photos))}")
        return 0

    if args.cmd == "gui":
        if args.tk:
            from .gui import run_gui_tk
            run_gui_tk(Path(args.db), Path(args.trash))
        else:
            from .gui import run_gui
            run_gui(Path(args.db), Path(args.trash), port=args.port,
                    open_browser=not args.no_browser,
                    restart_wait=args.restart_wait)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
