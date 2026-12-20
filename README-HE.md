# גלריית תמונות אחת — חיים המלך 👑

כל התמונות מכל המקומות בגלריה אחת על המחשב שלך: כל המחשב
(כל הכוננים ותיקיות המשתמש), כל הטלפון, Google Drive, OneDrive,
Google Photos (Takeout), תיקיות מסונכרנות.
סריקה ותיוג מקומיים בלבד — מודל כבד ככל שתרצה, גם 100GB, רץ כל
הלילה. שום תמונה לא נשלחת ל-AI חיצוני.

## מה חדש בגרסה הזו (1.5.0)
- **חלון נפרד משלה 👑:** האייקון בשולחן העבודה פותח את הגלריה
  בחלון אפליקציה נפרד (Edge/Chrome במצב `--app`, פרופיל ייעודי),
  בלי טאבים ובלי סרגל כתובת — לא בתוך כרום רגיל.
- **אפשר שליטת תוסף/כלי חיצוני (כבוי כברירת מחדל):** מתג בסרגל
  הצד. כבוי = תוספי כרום לא רואים את הגלריה. דולק = מופיע כפתור
  "🌐 פתח בכרום רגיל (לתוספים)", שפותח את הגלריה בכרום הרגיל
  שלך כדי ש-Muse או כלים אחרים יוכלו לשלוט בדף בקלות.
  ההגדרה נשמרת ב-`%USERPROFILE%\.photo_sorter\settings.json`.

## מה חדש בגרסה הקודמת (1.4.0)
- **תיקייה מסונכרנת = ענן:** `OneDrive\Pictures` וכדומה
  (Drive/Dropbox/iCloud/Samsung) מסומנת כמקור ענן עם תג
  על הכרטיס, לא סתם "המחשב". מחיקה מכל המקורות מטפלת
  גם בעותק המסונכרן, כדי שהתמונה לא תחזור מהגיבוי.
- **תמונות תוכנה/פרויקטים מוסתרות כברירת מחדל:** אייקוני
  SDK, `.codex`, נכסי פרויקטים וצילומי פיתוח בקטגוריה
  נפרדת, עם מתג "הצג תמונות תוכנה/פרויקטים". הגלריה
  האישית נקייה; תוכנה מטופלת בסוף, בלי מחיקה אוטומטית.

## מה חדש בגרסה הקודמת (1.3.1)
- **תיעוד מפתחים:** `DEVELOPER-HE.md` ו-`AGENTS.md` בתיקייה —
  כל מה שמפתח צריך כדי להבין את התוכנה ולשנות אותה בעצמו.

## מה חדש בגרסה הקודמת (1.3.0)
- **סריקה עם זיכרון — בדיקת שינויים בלבד:** לא סורקים את כל
  המחשב/טלפון/ענן מחדש כל פעם. האינדקס זוכר נתיב, גודל, זמן
  שינוי, hash ותגים; סריקה חוזרת בודקת רק מה חדש/שונה/נעלם.
  ללא שינוי = דילוג מלא בלי hash ובלי תיוג. בממשק רואים חי:
  חדשות / שונו / ללא שינוי / חזרו / נעלמו. נעלמה מהמקור?
  מוסתרת מהגלריה, לא נמחקת, וחוזרת מהזיכרון אם היא שבה.

## גרסה 1.2.0
- **בלי חלון שחור 👑:** לחיצה על האייקון בשולחן העבודה פותחת
  את הגלריה בדפדפן בלי שום חלון קונסול (משגר שקט `pythonw`).
  סגירה מהכפתור **"⏻ סגור את הגלריה"** בסרגל הצד. לחיצה נוספת
  על האייקון כשהיא כבר רצה רק פותחת לשונית. לדיבוג:
  `run-gui-debug.bat`; לוג: `%USERPROFILE%\.photo_sorter\gallery.log`.
  **אחרי עדכון מגרסה קודמת:** הרץ `create-shortcut.bat` פעם אחת,
  כדי שהאייקון הקיים יעבור למשגר השקט.
- **התקדמות סריקה חיה בממשק:** פאנל קבוע למעלה בגלריה עם
  אחוזים, פס התקדמות, נסרקו/נמצאו מתוך סה"כ, מקור ושלב
  נוכחיים, זמן שעבר ונותר משוער. לא צריך חלון שחור כדי לדעת
  כמה נסרק. רענון דף באמצע סריקה מתחבר מחדש להתקדמות.

## גרסאות קודמות (1.1.0)
- **תיקון דיאלוג תקוע:** בפתיחה הופיע דיאלוג אישור/מחיקה שלא
  נסגר ב"ביטול". הסיבה הייתה כללי CSS שדרסו את `hidden`.
  עכשיו הגלריה נפתחת נקייה, וכל דיאלוג נסגר ב-ביטול / ✕ /
  Escape / לחיצה בחוץ. פרטים ב-`CHANGELOG-HE.md`.
- **ערוץ עדכוני גרסאות 🔄:** ראה סעיף "עדכונים" למטה. לא עוד
  ערימת קבצי ZIP של ניסיונות — גרסה אחת גלויה ועדכון בלחיצה.
- **ממשק חדש לגמרי — גלריה אמיתית בדפדפן:** הממשק הישן (tkinter)
  הוחלף בגלריית web מקומית יפה: סרגל צד עם מקורות/אנשים/קטגוריות,
  גריד thumbnails גדול ונקי, כרטיסי תמונה עם תגים ובחירה, חיפוש
  חופשי בולט, תצוגה מקדימה גדולה (lightbox) עם פרטים וחצים,
  מצב כהה/בהיר, עברית RTL, אנימציות עדינות, וכפתורים מעוצבים
  (גרדיאנטים, צללים, hover). הכול רץ על שרת מקומי בלבד
  (`127.0.0.1`, בלי חשיפה לרשת) ונפתח אוטומטית בדפדפן.
  כל הפונקציות בפנים: סריקת מחשב/טלפון ADB/תיקייה/Drive/OneDrive/
  Takeout עם התקדמות חיה, כפילויות, המלצות מחיקה, תיוג אדם,
  מחיקה ומחיקה מכל המקורות — תמיד עם אישור.
- **אייקון על שולחן העבודה 👑:** `install.bat` יוצר קיצור דרך
  **"גלריית התמונות שלי"** על שולחן העבודה עם אייקון `icon.ico`
  (מסגרת תמונה עם כתר). לחיצה כפולה פותחת את הגלריה.
  אפשר גם בנפרד: `create-shortcut.bat`.
- **כל המחשב:** `scan-pc` סורק את כל הכוננים (קבועים/נשלפים/רשת)
  ותיקיות המשתמש — Pictures, Desktop, Downloads, Documents, Videos
  ומסונכרנות (OneDrive/Drive/Dropbox/iCloud) — לתוך אותה גלריה.
  תמיד מוחרג: Windows, Program Files, ProgramData, $Recycle.Bin,
  System Volume Information, AppData ומטמונים, קישורים (junctions),
  והתוכנית עצמה (`~/.photo_sorter`: אינדקס, פח, מראות טלפון/ענן,
  מודלים, ותיקיית ההתקנה) — כדי לא לספור עותקי מראה ככפילויות.
  בחירה/החרגה: `--user-only`, `--drives C D`, `--include <תיקייה>`,
  `--exclude <תיקייה>`, `--dry-run` לתצוגה מקדימה, `--save` לשמירת
  הבחירות לסריקות הבאות (`pc_scan.json`), `--reset-config` לאיפוס.
  בגלריה: כפתור "＋ סריקה" ואז "💻 כל המחשב".
  סריקה אינקרמנטלית: קבצים שלא השתנו (גודל+זמן) מדולגים בלי
  hash/תיוג מחדש, כך שריצת לילה חוזרת מהירה. מקור באינדקס: `pc`,
  כך שכפילויות/חיפוש/המלצות/מחיקה באישור עובדים מול טלפון וענן.
- **כל הטלפון, כל תיקייה:** סריקת `/sdcard` מלאה ב-ADB — מצלמה,
  WhatsApp, Instagram, Telegram, Downloads, Screenshots וכל אפליקציה.
  משיכה אינקרמנטלית (רק חדשות/שונות), עם שמירת מבנה התיקיות.
- **גילוי מקומות גיבוי:** `sources` מראה תיקיות מסונכרנות במחשב
  (Drive/OneDrive/Dropbox/iCloud/Samsung) ואפליקציות גיבוי בטלפון
  (Google Photos, OneDrive, Samsung Cloud, Dropbox, WhatsApp...).
- **ענן:** Google Drive ו-OneDrive מלאים (רשימה, הורדה למראה מקומית,
  מחיקה באישור). Google Photos: ראה מגבלת API למטה + Takeout מלא.
- **גלריה ויזואלית:** גריד גדול, בחירה ב-✓ או קליק ימני, לחיצה
  לתצוגה גדולה, פילטר מקור/קטגוריה/אדם, כפילויות, המלצות, תיוג.
- **חיפוש חופשי עברית/אנגלית:** `בחורה בלונדינית`, `אישה+ים`,
  `blonde woman beach`, וגם לפי שם אדם: `טאטי`, `תמונות שלי עם טאטי`.
  עם CLIP: גם חיפוש סמנטי (`--semantic`) על הטמעות מקומיות.
  עם VLM: כל תמונה מקבלת תיאור טקסטואלי חיפושי (שיער, בגד, מקום...).
- **אנשים בלי זיהוי חיצוני:** אתה מתייג שם ידנית, או אשכולות פנים
  מקומיים (OpenCV) שאתה נותן להם שם פעם אחת. שמות מ-Takeout נקלטים.
- **מחיקה מכל המקורות:** `delete-everywhere` מראה את כל העותקים
  (מחשב/טלפון/Drive/OneDrive) ומוחק רק עם `--yes`.

## התקנה ב-Windows
1. Python 3.11+ מ-python.org (סמן "Add python.exe to PATH")
2. חלץ את ה-ZIP, למשל `C:\PhotoSorter`
3. `install.bat` — מתקין ויוצר אייקון **"גלריית התמונות שלי"**
   על שולחן העבודה
4. לחץ פעמיים על האייקון בשולחן העבודה (או `run-gui.bat`) —
   הגלריה נפתחת בדפדפן, **בלי חלון שחור**. לסגירה: כפתור
   "⏻ סגור את הגלריה" בסרגל הצד. לדיבוג עם חלון:
   `run-gui-debug.bat`. הממשק הישן עדיין קיים:
   `python -m photo_sorter gui --tk`

ל-ADB: Android Platform Tools, USB debugging, בדוק `adb devices`.

## עדכונים 🔄
הגרסה המותקנת מופיעה בסרגל הצד של הגלריה (וגם:
`python -m photo_sorter version`). עדכון מחליף **קבצי תוכנית
בלבד** — האינדקס, ההגדרות, הפח והתמונות ב-
`%USERPROFILE%\.photo_sorter\` לא נוגעים. לפני ההחלפה נשמר
גיבוי של הגרסה הקודמת בתיקיית ההתקנה
(`.backup-<גרסה>-<תאריך>`), ואפשר לחזור אחורה:
`python -m photo_sorter update-rollback`.

**דרך 1 — כפתור בממשק (מומלץ):** לחץ "🔄 בדוק עדכונים"
בסרגל הצד. ערוץ העדכונים הקבוע ב-GitHub כבר מוטמע
באפליקציה — לא מדביקים קישור ולא מורידים ZIP ידנית.
האפליקציה בודקת את
`https://raw.githubusercontent.com/haimferster-cloud/photo-sorter-updates/main/version.json`
ומושכת את הגרסה החדשה ישירות מהרשת.
אם יש גרסה חדשה תראה מה חדש, תאשר, והעדכון יירד ויוחלף.
בסוף: סגור את הגלריה מהכפתור בממשק (⏻), הרץ
`create-shortcut.bat` פעם אחת (למשגר השקט), ופתח שוב מהאייקון.

**דרך 2 — ZIP קטן, בלי שרת:** גרור את קובץ ה-ZIP של העדכון
על `update-from-zip.bat` בתיקיית ההתקנה (או:
`python -m photo_sorter update --zip photo-sorter.zip`).
אותו מנגנון בטוח: גיבוי קודם, קבצי תוכנית בלבד.

**דרך 3 — ידני:** חלץ ZIP חדש **מעל** תיקיית ההתקנה הקיימת
ואשר החלפת קבצים. האינדקס לא שם, אז שום דבר לא אובד.

**למי שמפרסם גרסה:** שים במקום קבוע אחד (קישור או תיקייה
מסונכרנת) קובץ `version.json`:
```json
{"version": "1.2.0", "zip_url": "photo-sorter.zip",
 "changelog": "מה חדש בעברית", "sha256": "<אופציונלי>"}
```
ולידו את ה-ZIP. זה כל הערוץ.

## שימוש מהיר
```
python -m photo_sorter sources                 :: איפה עוד יש עותקים?
python -m photo_sorter pc-folders              :: כוננים ותיקיות משתמש
python -m photo_sorter scan-pc --dry-run       :: כמה תמונות יש במחשב?
python -m photo_sorter scan-pc --clip --allow-download   :: כל המחשב
python -m photo_sorter scan-pc --user-only --exclude "D:\Private" --save
python -m photo_sorter scan-pc --drives C D    :: רק כוננים אלה
python -m photo_sorter adb-pull-all --clip --allow-download
python -m photo_sorter scan "C:\Users\Haim\Pictures" --clip
python -m photo_sorter search "בחורה בלונדינית"
python -m photo_sorter search "תמונות שלי עם טאטי"
python -m photo_sorter search "blonde woman beach" --semantic
python -m photo_sorter people tag טאטי --query "אני+בחורה"
python -m photo_sorter people cluster          :: אשכולות פנים מקומיים
python -m photo_sorter people name-cluster טאטי --cluster-id 3
python -m photo_sorter duplicates
python -m photo_sorter recommend
python -m photo_sorter delete-everywhere <נתיב או sha256>       :: תצוגה
python -m photo_sorter delete-everywhere <נתיב או sha256> --yes :: מחיקה
python -m photo_sorter gui        :: הגלריה החדשה בדפדפן
```

## חיבור ענן (פעם אחת)
צור קובץ `%USERPROFILE%\.photo_sorter\cloud.json`:
```json
{"google": {"client_id": "...", "client_secret": "..."},
 "microsoft": {"client_id": "..."}}
```
- **Google:** console.cloud.google.com → OAuth client מסוג Desktop,
  הפעל Drive API ו-Photos Library API. אחר כך:
  `cloud-auth google` ואז `cloud-scan drive`.
- **Microsoft:** entra.microsoft.com → App registration, redirect
  `http://127.0.0.1`, הרשאות `Files.ReadWrite` + `offline_access`.
  אחר כך: `cloud-auth microsoft` ואז `cloud-scan onedrive`.
הטוקנים נשמרים מקומית ב-`%USERPROFILE%\.photo_sorter\tokens.json`.
ההורדות למראה מקומית ב-`cloud_mirror\` — משם הכול מתויג ונכנס לגלריה.

## מגבלות API — חשוב לדעת
- **Google Photos:** מ-31.3.2025 ה-Library API רואה **רק תוכן
  שהאפליקציה עצמה יצרה/העלתה**. אי אפשר לרשום, לחפש או למחוק את
  הספרייה הקיימת שלך דרך API — לאף תוכנית. הדרכים האמיתיות:
  1. **Google Takeout** (takeout.google.com → Google Photos): הורד ZIP,
     הרץ `python -m photo_sorter takeout <zip>` — כל הספרייה נכנסת
     לגלריה, כולל שמות אנשים ותיאורים מה-JSON.
  2. מחיקה ב-Google Photos עצמו (photos.google.com / האפליקציה),
     "מחק מהמכשיר ומהענן", וכיבוי גיבוי כפול כדי שלא יחזור.
  `cloud-scan photos` מראה רק פריטים שהאפליקציה יצרה (בדרך כלל ריק).
- **Google Drive:** מלא — רשימה/הורדה/מחיקה לפח Drive (או לצמיתות
  עם `--permanent`). קבצים משותפים של אחרים ו-Google Docs לא תמונות.
- **OneDrive:** מלא דרך Microsoft Graph — מחיקה לסל המחזור של
  OneDrive. חשבון עבודה/SharePoint עשוי לדרוש אישור מנהל.
- **Samsung Cloud:** אין API פתוח. דרך תיקייה מסונכרנת / Samsung
  Gallery sync ל-OneDrive, או הורדה ידנית.
- מחיקת קובץ מתיקייה מסונכרנת מוחקת גם בענן (כך סנכרון עובד) —
  לכן מחיקה תמיד באישור, וברירת מחדל פח מקומי עם שחזור.

## מודל מקומי — דיוק לפני גודל (גם 100GB)
הורדה רק בהרצה ראשונה ורק עם `--allow-download`, מטמון מקומי,
אחר כך אופליין. GPU אוטומטי, fallback למודל קטן, ואז חוקים.

| preset | מודל CLIP | דיסק | RAM / GPU |
|---|---|---|---|
| `max` (auto מנסה קודם) | ViT-bigG-14 | ~10-20GB | GPU 24GB+ / RAM 64GB |
| `large` | ViT-H-14 | ~4-6GB | GPU 12GB+ / RAM 32GB |
| `balanced` | ViT-L-14-336 | ~2GB | GPU 8GB / RAM 16GB |
| `small` | ViT-B-32 | ~600MB | RAM 8GB |

```
pip install open-clip-torch
python -m photo_sorter adb-pull-all --clip --model auto --allow-download
```
VLM כבד במיוחד (תיאור חופשי לכל תמונה, הכי מדויק לצנוע/לא צנוע):
Ollama מקומי בלבד — `ollama pull qwen2.5vl:72b` (~50-70GB),
ואז `--vlm qwen2.5vl:72b`. חלופות: 32b / 7b / llava:34b.
על CPU זה יכול לקחת לילה — וזה התכנון.

## אנשים ופרטיות
- אין זיהוי פנים חיצוני ואין שליחת תמונות החוצה. שמות = מה שאתה
  תייגת, אשכול מקומי שנתת לו שם, או מטא-דאטה של Takeout שלך.
- אשכולות פנים (`pip install opencv-python-headless`) מקבצים פנים
  דומות מקומית; זה קיבוץ, לא זיהוי זהות — בדוק לפני מתן שם.
- תיוג (כולל צנוע/לא צנוע לפי הגדרה חרדית) הוא הצעה לבדיקה.
- שום דבר לא נמחק בלי `--yes` / אישור בממשק.

## קבצים
- `photo_sorter/` — core, cli, webapp+web/ (גלריה), gui_tk (ישן),
  sources (טלפון/גיבויים),
  computer (כל המחשב), cloud (Drive/OneDrive/Photos/Takeout), people,
  categories, models, vlm
- אינדקס, מראות, פח, טוקנים: `%USERPROFILE%\.photo_sorter\`
