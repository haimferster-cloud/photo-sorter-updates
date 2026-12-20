# מדריך מפתחים — גלריית התמונות שלי

מסמך זה נועד לכל מפתח (אדם או AI) שממשיך לעבוד על הפרויקט,
כך שלא יהיה תלוי במפתח אחד. קרא אותו לפני שינוי ראשון,
ועדכן אותו כשמשהו מהותי משתנה.

## 1. מטרת הפרויקט

גלריה אחת מקומית לכל התמונות של חיים, מכל המקומות:
כל מחשב ה-Windows (כל הכוננים ותיקיות המשתמש), כל הטלפון
(כל תיקייה וכל אפליקציה, דרך ADB), Google Drive, OneDrive,
Google Photos (דרך Takeout), ותיקיות מסונכרנות.

עקרונות מנחים, לפי סדר חשיבות:

1. **פרטיות מוחלטת:** שום תמונה לא נשלחת ל-AI חיצוני או לענן.
   כל הסריקה, התיוג והחיפוש רצים מקומית על מחשב ה-Windows.
   מודל מקומי יכול להיות כבד ככל שצריך (גם 100GB), רץ כל הלילה.
2. **חיפוש לפי נושא:** "בחורה בלונדינית", "אישה+ים",
   "אני+בחורה", "צנוע/לא צנוע" (בהגדרה חרדית), ולפי שם אדם
   שהמשתמש תייג ("תמונות שלי עם טאטי").
3. **סדר בלי סיכון:** כפילויות והמלצות מחיקה עם סיבה,
   אבל מחיקה רק באישור מפורש של המשתמש, וברירת מחדל לפח
   מקומי עם שחזור — כדי שתמונה שנמחקה לא "תחזור" מהגיבוי
   ולא תאבד בטעות.
4. **פשטות למשתמש:** אייקון על שולחן העבודה, לחיצה אחת,
   בלי חלון שחור, התקדמות חיה בממשק, עדכונים מהרשת בלחיצה.
   המשתמש מדבר עברית; הממשק עברית RTL.
5. **סריקה עם זיכרון:** לא סורקים הכול מחדש כל פעם.
   סריקה חוזרת היא בדיקת שינויים בלבד (ראה סעיף 7).

## 2. ארכיטקטורה

```
┌─────────────────────────────────────────────────────────┐
│  דפדפן (גלריה web, עברית RTL)                          │
│  photo_sorter/web/{index.html,style.css,app.js}         │
└──────────────────────┬──────────────────────────────────┘
                       │ HTTP על 127.0.0.1 בלבד + טוקן לריצה
┌──────────────────────▼──────────────────────────────────┐
│  שרת מקומי: photo_sorter/webapp.py (stdlib בלבד)       │
│  API + thumbnails + משימות סריקה עם התקדמות חיה        │
└──────────────────────┬──────────────────────────────────┘
┌──────────────────────▼──────────────────────────────────┐
│  ליבה: core.py (אינדקס SQLite, סריקה, חיפוש, מחיקה)    │
│  computer.py │ sources.py │ cloud.py │ people.py        │
│  categories.py │ models.py (CLIP) │ vlm.py (Ollama)     │
│  updater.py (ערוץ עדכונים) │ cli.py (ממשק שורת פקודה)  │
└──────────────────────┬──────────────────────────────────┘
                       │
        ┌──────────────┼──────────────────┐
        ▼              ▼                  ▼
   קבצי תמונות    ADB לטלפון       Drive/OneDrive API
   במחשב          (משיכה למראה)    (הורדה למראה)
```

- **שפה:** Python 3.11+. תלות חובה יחידה: Pillow.
  כל השאר אופציונלי (ראה `requirements.txt`).
- **שרת:** ספריית סטנדרט בלבד (`http.server`), מאזין על
  `127.0.0.1` בלבד, טוקן אקראי לכל ריצה נגד אתרים אחרים,
  תמונות מוגשות רק מתוך האינדקס. אל תחשוף לרשת.
- **אינדקס:** SQLite ב-`%USERPROFILE%\.photo_sorter\`
  (ב-Linux לבדיקות: `~/.photo_sorter/`). שם גם ההגדרות,
  הפח המקומי, מראות טלפון/ענן, מודלים ולוג.
  **האינדקס אף פעם לא בתיקיית ההתקנה** — כך עדכון תוכנית
  לא נוגע בנתוני המשתמש.
- **ממשק ישן:** tkinter (`gui_tk.py`) נשמר כ-fallback:
  `python -m photo_sorter gui --tk`. אל תמחק אותו בלי סיבה.
- **משגר שקט:** `run-gallery.vbs` מריץ `pythonw` בחלון מוסתר;
  קיצור הדרך על שולחן העבודה מצביע אליו. לדיבוג:
  `run-gui-debug.bat` (עם חלון קונסול).

## 3. מבנה תיקיות וקבצים

```
photo-sorter/
├── AGENTS.md            ← כללי עבודה קצרים למפתח/AI (קרא קודם)
├── DEVELOPER-HE.md      ← המסמך הזה
├── README-HE.md         ← מדריך למשתמש (עברית)
├── CHANGELOG-HE.md      ← מה חדש בכל גרסה (עברית)
├── version.json         ← מניפסט ערוץ העדכונים (ראה סעיף 6)
├── requirements.txt
├── icon.ico / icon.png  ← אייקון (בינארי; לא עולה ל-GitHub)
├── install.bat          ← התקנה + קיצור דרך על שולחן העבודה
├── create-shortcut.bat/.ps1
├── run-gallery.vbs      ← משגר שקט (בלי חלון שחור)
├── run-gui.bat / run-gui-debug.bat / run-cli.bat
├── update-from-zip.bat  ← עדכון ידני מגרירת ZIP
├── build-exe.bat        ← בניית EXE עם PyInstaller על Windows
└── photo_sorter/
    ├── __init__.py      ← __version__ (מקור אמת לגרסה בקוד)
    ├── __main__.py
    ├── core.py          ← אינדקס, סריקה, hash, חיפוש, מחיקה, פח
    ├── computer.py      ← סריקת כל המחשב (כוננים, החרגות מערכת)
    ├── sources.py       ← ADB לטלפון + גילוי מקומות גיבוי
    ├── cloud.py         ← Google Drive / OneDrive / Photos Takeout
    ├── people.py        ← תיוג אנשים, אשכולות פנים מקומיים
    ├── categories.py    ← קטגוריות תיוג (כולל צנוע/לא צנוע)
    ├── models.py        ← CLIP מקומי (תיוג + חיפוש סמנטי)
    ├── vlm.py           ← VLM מקומי דרך Ollama (localhost בלבד)
    ├── updater.py       ← בדיקת/החלת עדכונים, גיבוי, rollback
    ├── webapp.py        ← שרת web מקומי + API + משימות
    ├── cli.py           ← כל הפקודות בטרמינל
    ├── gui.py / gui_tk.py ← ממשק tkinter ישן (fallback)
    └── web/             ← index.html, style.css, app.js, icon.png
```

נתוני משתמש (לא בפרויקט, לא ב-Git):
`%USERPROFILE%\.photo_sorter\` — אינדקס SQLite, הגדרות
(`pc_scan.json`, `cloud.json`, `update.json`), פח מקומי עם
מניפסט, מראות טלפון/ענן, מטמון מודלים, `gallery.log`.

## 4. איך מריצים ובודקים

### הרצה (Windows, כמו המשתמש)
1. Python 3.11+ עם "Add python.exe to PATH".
2. `install.bat` פעם אחת (מתקין Pillow, יוצר קיצור דרך).
3. לחיצה על האייקון "גלריית התמונות שלי" — או `run-gui.bat`.
4. לדיבוג עם חלון: `run-gui-debug.bat`. לוג:
   `%USERPROFILE%\.photo_sorter\gallery.log`.

### הרצה לפיתוח (כל מערכת הפעלה)
```bash
pip install -r requirements.txt
python -m photo_sorter --help
python -m photo_sorter gui          # שרת web מקומי + דפדפן
python -m photo_sorter scan-pc --dry-run   # ספירה בלי לשמור
python -m photo_sorter version
```

### בדיקות יבשות (חובה לפני שחרור גרסה)
אין חבילת טסטים רשמית; הבדיקה היא סקריפט סינתטי זמני:
1. צור תיקיית תמונות סינתטיות (Pillow) כולל כפילות אחת.
2. סרוק, ודא: נמצאו כולן, כפילות זוהתה, המלצות עם סיבות.
3. סרוק שוב, ודא **בדיקת שינויים**: 0 חדשות, 0 hash,
   כולן "ללא שינוי". הוסף/שנה/מחק קובץ וודא זיהוי מדויק.
4. מחיקה בלי אישור (`--yes` / אישור בממשק) לא מוחקת כלום;
   עם אישור עוברת לפח ושחזור מחזיר.
5. הרם שרת מקומי, ודא שהדף נטען, API בלי טוקן נחסם (403),
   חיפוש מחזיר נכון, ודיאלוגים סגורים בפתיחה.
6. `node --check photo_sorter/web/app.js` אם node זמין.
7. **לעולם אל תבדוק מחיקה על תמונות אמיתיות.**

## 5. כללי עבודה עם התוכנה

- **עברית קודם:** ממשק, הודעות, README ו-changelog בעברית,
  RTL בממשק. קוד והערות בקוד באנגלית.
- **בלי חלון שחור:** כל התקדמות/שגיאה מוצגת בממשק עצמו
  (פאנל התקדמות חי עם אחוזים ומונים). לוג לקובץ, לא לקונסול.
- **דיאלוגים:** כל דיאלוג נסגר ב-ביטול / ✕ / Escape /
  לחיצה בחוץ. הגלריה נפתחת תמיד במצב נקי, בלי דיאלוג פתוח.
  זהירות: כלל CSS כמו `.modal{display:flex}` דורס את
  תכונת `hidden` — לכן קיים `[hidden]{display:none!important}`
  ואסור להסיר אותו (זה היה באג חוסם בגרסה 1.1.0).
- **מחיקה תמיד באישור:** ראה סעיף 9. אין מחיקה שקטה, אין
  מחיקה מהמלצה בלי שהמשתמש ראה ואישר.
- **אינדקס לא נמחק בעדכון:** עדכון מחליף קבצי תוכנית בלבד.
- **תלות מינימלית:** תכונה חדשה צריכה לעבוד עם stdlib+Pillow
  או להיות אופציונלית עם fallback ברור (כמו CLIP/VLM/OpenCV).
- **שגיאות בעברית ברורה:** המשתמש לא טכני. "מה קרה + מה לעשות",
  לא traceback בממשק.
- **גרסה גלויה:** מספר הגרסה בסרגל הצד ו-`version` ב-CLI
  תמיד תואמים ל-`version.json` ול-`__version__`.

## 6. ערוץ עדכוני GitHub — איך דוחפים גרסה

הערוץ הקבוע: מאגר ציבורי
**`haimferster-cloud/photo-sorter-updates`**, ענף `main`.

- האפליקציה בודקת כברירת מחדל (מוטמע ב-`updater.py`,
  `DEFAULT_UPDATE_URL`):
  `https://raw.githubusercontent.com/haimferster-cloud/photo-sorter-updates/main/version.json`
- `version.json` במאגר הוא המניפסט:
  ```json
  {
    "version": "1.4.0",
    "zip_url": "https://github.com/haimferster-cloud/photo-sorter-updates/archive/refs/heads/main.zip",
    "changelog": "מה חדש, בעברית, במשפט-שניים"
  }
  ```
  ה-`zip_url` מצביע לארכיון ה-ZIP ש-GitHub מייצר מהמאגר,
  כי כלי ה-push מעלים קבצי טקסט UTF-8 בלבד, לא ZIP בינארי.
  לכן המאגר מכיל את קבצי התוכנית עצמם (טקסט), והאייקונים
  הבינאריים (`.ico`/`.png`) לא עולים — בעדכון הם נשארים
  כפי שהם בהתקנה. אל תנסה להעלות בינארי למאגר.
- עדכון אצל המשתמש: כפתור "🔄 בדוק עדכונים" → הורדת הארכיון
  → החלפת קבצי תוכנית בלבד (רשימת היתר ב-`updater.py`,
  חסימת zip-slip וקבצים זרים) → גיבוי `.backup-<גרסה>-<תאריך>`
  → אפשר `update-rollback`. האינדקס/הגדרות/פח לא נוגעים.
- חלופה בלי שרת: גרירת ZIP על `update-from-zip.bat`.

### תהליך שחרור גרסה (checklist)
1. בצע את השינוי + בדיקה יבשה (סעיף 4).
2. העלה גרסה בשלושה מקומות, כולם אותו מספר:
   `photo_sorter/__init__.py` (`__version__`), `version.json`,
   וכותרת חדשה ב-`CHANGELOG-HE.md` (עברית, מה המשתמש מרגיש).
   עדכן גם את סעיף "מה חדש" ב-`README-HE.md`.
3. ארוז ZIP מעודכן של כל התיקייה (`photo-sorter.zip`)
   לצד התיקייה, למי שמתקין ידנית.
4. דחוף את כל קבצי הטקסט של הפרויקט למאגר
   `photo-sorter-updates` בענף `main` (בלי אייקונים בינאריים,
   בלי נתוני משתמש, בלי `.photo_sorter`).
5. אמת: כתובת ה-raw של `version.json` מחזירה את הגרסה החדשה,
   ו-ZIP הארכיון נפתח ומכיל אותה.
6. דווח למשתמש בעברית קצרה: מה השתנה, ו"לחץ בדוק עדכונים".

## 7. סריקה עם זיכרון (אינקרמנטלית)

זה לב התוכנה מגרסה 1.3.0. אסור לשבור:

- האינדקס שומר לכל תמונה: נתיב, גודל, זמן שינוי, hash
  (SHA-256 + hash תפיסתי), תגים, תיאור, אנשים, מקור,
  `missing`, `last_seen`.
- סריקה חוזרת = מעבר מטא-דאטה בלבד (שם/גודל/זמן,
  `os.scandir`) מול הזיכרון:
  - **ללא שינוי** → דילוג מלא. בלי hash, בלי פתיחת תמונה,
    בלי תיוג. זה מה שהופך ריצת לילה חוזרת למהירה.
  - **חדשה/שונתה** → hash + תיוג במודל.
  - **נעלמה** → מסומנת `missing`, מוסתרת מהגלריה,
    **לא נמחקת** מהאינדקס. אם חוזרת — משוחזרת מהזיכרון.
- כונן מנותק, ייבוא חלקי (Takeout, ענן עם limit) לעולם
  לא מסמנים נעלמות. סימון נעלמות רק כשידוע שהמקור נסרק במלואו.
- טלפון/ענן: משיכה/הורדה רק כשגודל/זמן שונים מהמראה המקומית.
  רשימת המטא-דאטה עדיין נמנית, אבל קובץ ללא שינוי לא מועבר.
- בממשק: מונים חיים 🆕 חדשות · ✏️ שונו · ✓ ללא שינוי ·
  ↩️ חזרו · 👻 נעלמו + שורת סיכום בעברית.
- מיגרציית אינדקס ישן אוטומטית ובטוחה. שינוי סכמה =
  מיגרציה, לא מחיקת אינדקס. בדוק מיגרציה על DB ישן מדומה.

## 8. מודלים מקומיים, ADB וענן — יכולות ומגבלות

### מודלים מקומיים (דיוק לפני גודל)
- **CLIP** (`models.py`, אופציונלי `open-clip-torch`):
  `--model auto|max|large|balanced|small`. `auto` מנסה
  ViT-bigG-14 (~10–20GB) ויורד אוטומטית ל-ViT-H-14,
  ViT-L-14-336, ViT-B-32, ואז לחוקים. הורדה רק בהרצה
  ראשונה ורק עם `--allow-download`, מטמון מקומי, אחר כך
  אופליין. GPU/CUDA אוטומטי, fp16 על GPU. הטמעות נשמרות
  באינדקס לחיפוש סמנטי (`--semantic`).
- **VLM** (`vlm.py`, אופציונלי דרך Ollama ב-localhost בלבד):
  למשל `qwen2.5vl:72b` (~50–70GB). כותב תיאור חיפושי לכל
  תמונה (שיער, בגד, מקום) + קטגוריות. אם לא זמין —
  fallback ל-CLIP/חוקים. **לעולם לא לשלוח תמונה לשרת חיצוני**;
  שומר localhost ב-`vlm.py` הוא קו אדום.
- **קטגוריות** (`categories.py`): אני+בחורה, אישה+ים,
  צנוע/לא צנוע, אני לבד, חברים, אפייה, פסטיבל, מסמכים,
  צילומי מסך, מטושטשות, תמונות תוכנה/פרויקטים ועוד.
  תיוג הוא **הצעה לבדיקה**,
  במיוחד צנוע/לא צנוע. "אני+בחורה" = גבר+אישה יחד,
  בלי זיהוי פנים חיצוני.
- **אנשים** (`people.py`): תיוג שם ידני, אשכולות פנים
  מקומיים (OpenCV אופציונלי) שהמשתמש נותן להם שם פעם אחת,
  שמות מ-Takeout. בלי זיהוי חיצוני, בלי העלאת פנים לשום מקום.

### ADB / טלפון (`sources.py`)
- `adb-pull-all` סורק את כל `/sdcard`: מצלמה, WhatsApp,
  Instagram, Telegram, Downloads, Screenshots, כל אפליקציה.
  משיכה אינקרמנטלית למראה מקומית עם מבנה תיקיות,
  `remote_path` נשמר לכל תמונה. מחיקה מהטלפון רק עם `--yes`.
- `sources` מגלה מקומות גיבוי: תיקיות מסונכרנות במחשב
  ואפליקציות גיבוי בטלפון (Google Photos, OneDrive,
  Samsung Cloud, Dropbox, WhatsApp...).
- **תיקייה מסונכרנת = מקור ענן** (1.4.0): נתיב בתוך
  OneDrive/Google Drive/Dropbox/iCloud/Samsung מסומן
  כמקור הענן (`synced_source_for_path` / `effective_source`
  ב-`core.py`), עם תג ענן בממשק. נגזר מהנתיב, כך שאינדקס
  ישן מתמיין בלי סריקה מחדש ובלי שינוי סכמה. מחיקה מכל
  המקורות מוחקת את הקובץ המקומי והסנכרון מפיץ לענן.
- **תמונות תוכנה/פרויקטים** (1.4.0): אייקוני SDK, `.codex`,
  נכסי פרויקטים וצילומי פיתוח (`software_reason` ב-`core.py`,
  נתיב/גודל בלבד) בקטגוריה נפרדת, **מוסתרות מהגלריה
  האישית כברירת מחדל** (מתג הצגה / קטגוריה / חיפוש מפורש),
  אישיות קודם ותוכנה אחרונה גם בהמלצות. לעולם לא מומלצות
  למחיקה רק בגלל שהן תוכנה; `delete-recommended` מדלג
  עליהן בלי `--include-software`.

### ענן (`cloud.py`) ומגבלות API מאומתות
- **Google Drive / OneDrive / Dropbox (2.1.0):** דרך רגילה
  בלחיצה דרך הלקוח המובנה של rclone (בלי Azure/כרטיס/
  רישום ידני), או מתקדמת עם OAuth client אישי
  (`cloud.json`). Microsoft Graph הישיר עדיין דורש
  client_id רשום — לא לדרוש אותו מהמשתמש בדרך הרגילה,
  ולא להטמיע/לשאול Client ID של Microsoft. Google הודיעה
  שהלקוח המשותף של rclone ל-Drive יפרוש במהלך 2026.
- **Google Photos:** מ-31.3.2025 ה-API רואה רק תוכן
  שהאפליקציה יצרה. **אי אפשר** לרשום/לחפש/למחוק את
  הספרייה הקיימת דרך API. לספרייה מלאה: ייבוא Takeout
  (כולל שמות אנשים/תיאורים מה-JSON); למחיקה: ידנית
  ב-Google Photos + כיבוי גיבוי כפול. אל תבטיח אחרת.
- **Samsung Cloud:** אין API פתוח. רק דרך תיקייה מסונכרנת.
- HEIC חלקי בלי `pillow-heif`.

## 9. בטיחות מחיקה — קווים אדומים

1. מחיקה רק באישור מפורש (`--yes` ב-CLI / דיאלוג אישור
   בממשק). בלי אישור — לא נמחק כלום, גם לא "מומלץ למחוק".
2. ברירת מחדל: פח מקומי עם מניפסט ושחזור (`restore`).
   מחיקה לצמיתות וריקון פח Windows — אופציה מפורשת בלבד.
3. `delete-everywhere` מציג קודם את כל העותקים
   (מחשב/טלפון/Drive/OneDrive) ומוחק רק אחרי אישור,
   כדי שתמונה לא תחזור מהגיבוי.
4. המלצת מחיקה תמיד עם סיבה גלויה: כפולה / צילום מסך ישן /
   מטושטשת / מסמך. המשתמש מחליט.
5. עדכון תוכנה לעולם לא מוחק אינדקס, הגדרות, פח או תמונות.
6. בדיקות רק על תמונות סינתטיות. אף פעם לא על האוסף האמיתי.

## 10. מה אסור לשבור

- `[hidden]{display:none!important}` וסגירת דיאלוגים (סעיף 5).
- סריקה עם זיכרון: דילוג מלא על ללא-שינוי (סעיף 7).
- שרת על `127.0.0.1` בלבד + טוקן; תמונות רק מהאינדקס.
- VLM/CLIP מקומיים בלבד; שום תמונה לא יוצאת מהמחשב.
- מחיקה באישור + פח כברירת מחדל (סעיף 9).
- ערוץ העדכונים: כתובת ברירת המחדל, מבנה `version.json`,
  רשימת ההיתר של ה-updater, גיבוי ו-rollback (סעיף 6).
- משגר שקט בלי חלון שחור + אייקון שולחן עבודה.
- עברית RTL בממשק; גרסה גלויה ותואמת בכל המקומות.
- החרגות סריקת מחשב: Windows, Program Files, ProgramData,
  `$Recycle.Bin`, System Volume Information, AppData ומטמונים,
  junctions, והתוכנית עצמה (`~/.photo_sorter`) — אחרת
  עותקי מראה נספרים ככפילויות וסריקה נתקעת במערכת.

## 11. רעיונות להמשך (לא מחייב)

- חבילת טסטים אמיתית (pytest) מהבדיקות היבשות של סעיף 4.
- EXE חתום ל-Windows במקום ZIP+Python.
- תזמון סריקת לילה אוטומטית מתוך הממשק.
- שיפור דיוק צנוע/לא צנוע עם דוגמאות שהמשתמש מאשר.


## 1.6.0 — צינור סריקה חכם (`pipeline.py`, `faces.py`)

- **שלושה שלבים, תמיד בסדר הזה:** `discover` (מטא-דאטה בלבד בכל
  המקורות, בלי לפתוח/להוריד/לתייג) → אישור מקורות של המשתמש
  (`/api/approve` עם `confirm`) → `deep` בצ'אנקים מהתור הקבוע
  `work_queue` באינדקס. אל תעקוף את האישור.
- **עדיפויות:** `priority_tier` — 0 אישיות חדשות/מצלמה, 1 אישיות,
  2 צילומי מסך/מסמכים, 3 אחר, 4 תוכנה/פרויקטים (חוקים בלבד, בלי
  מודל/פנים). התור ממוין tier ואז חדש-קודם; כל צ'אנק נשמר, וסגירה
  באמצע ממשיכה בפתיחה הבאה (`resume_pending`).
- **ETA יציב:** `StableEta` — עלות משוקללת לפי tier, קצב EMA
  מצ'אנקים גמורים, תצוגה מונוטונית יורדת. אל תחזור ל-rate רגעי.
- **פנים:** `faces.py` — InsightFace/ArcFace → OpenCV SFace/YuNet →
  Haar fallback. הורדת מודל רק עם אישור מפורש, מטמון ב-
  `~/.photo_sorter/models`. שם לאשכול פעם אחת; auto-name רק מעל
  סף מחמיר לפי מנוע (Haar לעולם לא). embeddings מקומיים בלבד.

- **תיקיות מסונכרנות (1.6.1, קריטי):** OneDrive/Drive/Dropbox/
  iCloud/Samsung מוחרגות מסריקת מחשב מקומית תמיד, בלי override.
  placeholder (`is_cloud_placeholder`) לא נפתח לעולם. ענן רק
  דרך API + אישור נפרד לכל מקור (`cloud_confirm`).


## שכבת הבנת מקור (1.8.0)

`photo_sorter/origin.py` מסווג כל תיקייה/תמונה: `local`,
`synced_active`, `synced_disconnected`, `cloud_placeholder`,
`app` (Claude/ChatGPT/Codex/WhatsApp/...), `phone`, `cloud_api`,
`takeout`. כלל הברזל: **שם תיקייה הוא רמז, לא הוכחה.**
`synced_source_for_path` (core) מזהה רק שם; `origin.classify_folder`
מחליט פעיל/מנותק לפי ראיות מטא-דאטה בלבד — שורשי סנכרון
רשומים (OneDrive registry/סביבה, Dropbox `info.json`, כונן
Drive ממופה), תהליכי סנכרון, תצורת חשבון, ודגימת תכונות
placeholder ב-`stat`. שום קובץ ענן לא נפתח לצורך סיווג.

- `is_active_synced_path(path)` הוא השער היחיד להחרגת סריקה
  מקומית (core/computer/webapp). תיקיית OneDrive מנותקת
  נסרקת מקומית; פעילה — רק API באישור נפרד.
- `Photo.synced_source()` מחזיר ענן רק למסונכרנת פעילה, כך
  שאינדקס ישן מתמיין מחדש בלי סריקה ובלי שינוי סכמה.
- `build_origin_map(photo, all)` — עותקים לפי hash, התפזרות
  ואפקט מחיקה לכל עותק; `deletion_preview(...)` — מה יתפשט
  ומה יישאר, לפני אישור. ממשק: `/api/origin`,
  `/api/delete-preview`, פאנל בלייטבוקס; CLI: `origin <נתיב>`.
- מחיקת placeholder חסומה ב-`delete_files` (העברה לפח הייתה
  מורידה אותו). מחיקת עותק אפליקציה מקומי לא מוחקת את
  החשבון/שיחה — המפה אומרת זאת במפורש.
- ראיות ניתנות להזרקה (`evidence=`) לבדיקות יבשות של
  פעיל מול מנותק בכל מערכת הפעלה.


## 1.9.0 — קטלוג מנועי תיוג מקומיים (`engines.py`)
- `CATALOG` קבוע בקוד: פנים InsightFace/SFace, גוף/תנוחה
  (YOLO11x-pose), חיות ואובייקטים (YOLO11x), CLIP, VLM
  (Ollama, אפליקציה נפרדת), OCR (RapidOCR), NSFW (NudeNet,
  הצעה בלבד), איכות (מובנה). חבילות pip קבועות מהקטלוג
  בלבד — לעולם לא קלט משתמש. התקנה רק עם `confirm`
  מפורש (UI/CLI `--yes`), מודלים ל-`~/.photo_sorter/models`.
- הפעלה/כיבוי נשמרים ב-`settings.json` (`engines_enabled`).
  API: `GET /api/engines`, `POST /api/engines/toggle`,
  `POST /api/engines/install` (דורש confirm), משימות
  `engines` ו-`engine-install`. CLI: `engines list|install|tag`.
- תגי מנוע: `source="engine:<id>"`, טקסט OCR נכנס ל-caption.
  זיכרון `engine_done` (path+engine+size+mtime): ללא שינוי
  מדולג. קטגוריות דינמיות ב-state מציגות תגי מנוע עם ספירה.
- מנוע חסר/מודל לא במטמון בלי אישור הורדה = דילוג עם לוג,
  לא קריסה ולא הורדה שקטה.

## 1.9.1 — ADB אופציונלי, כרטיס ענן, הסבר ספירה
- `sources.find_adb()` מחפש ADB בהתקנת הגלריה
  (`~/.photo_sorter/platform-tools`), ב-PATH וב-Android SDK;
  `PHOTO_SORTER_ADB` סמכותי לבדיקות. `install_platform_tools`
  מוריד רק באישור מפורש (`POST /api/adb/install` + confirm,
  משימת `adb-install`) מהכתובת הרשמית של Google.
- ADB/טלפון חסר = מקור `unavailable` עם `action=install_adb`
  באיתור, ודילוג נקי במשימת טלפון. לעולם לא `WinError` גולמי
  למשתמש ולא עצירת שאר המקורות.
- `photo_dict.cloud_only/preview_kind/preview_label`: placeholder,
  מסונכרנת פעילה, או עותק ענן בלי קובץ מקומי => בלי thumb/image,
  כרטיס ☁️ בגריד ובלייטבוקס. לא לפתוח קובץ ענן לתצוגה.
- ספירה: `state.missing_count/count_explanation`; אישור מחזיר
  `missing_names/missing_explanation`. `approve_plan` מסמן
  נעלמות רק למקורות שפורטו באיתור — מקור שדולג לא מוריד ספירה.


## 2.0.0 — מסך חיבור חשבונות ענן + ADB קיים קודם

- `cloud.py`: קטלוג `PROVIDERS` (google-drive, google-photos,
  onedrive, dropbox, icloud, samsung) עם שם/תיאור/הרשאות/
  שלבי הגדרה בעברית; `accounts_state(detected)` קורא רק
  קבצים מקומיים (`cloud.json`/`cloud_tokens.json`, בלי רשת
  ובלי הורדת תמונות) ומחזיר configured/connected, חשבון
  מהמטמון, `has_secret` בוליאני בלבד (הסוד לעולם לא יוצא
  ל-API), `needs_attention`. `save_config`/`disconnect`
  מקומיים בלבד; ניתוק מוחק טוקן בלבד. OAuth loopback עם
  `state`, שגיאת ספק, timeout 600 שניות. אחרי חיבור נשמר
  שם/מייל חשבון (Drive about / Graph me / Dropbox
  get_current_account). Dropbox מלא: list רקורסיבי
  מטא-דאטה, download, delete_v2 לפח באישור, mirror עם
  אותו חוזה stats כמו Drive/OneDrive.
- אין מפתחות OAuth מובנים בקוד/במאגר הציבורי: המשתמש יוצר
  אפליקציית OAuth משלו פעם אחת (שלבים+קישור בכרטיס),
  מדביק Client ID/secret במסך, נשמר רק מקומית עם 0600.
- `webapp.py`: `GET /api/cloud/accounts`,
  `POST /api/cloud/config|connect|disconnect` (כולם עם
  `confirm` מפורש) ו-`/api/cloud/dismiss` (דחיית הקפצה,
  נשמר ב-settings בלי למחוק הגדרות אחרות). זיהוי מקור ענן:
  ספירות מקור באינדקס + תיקיות מסונכרנות פעילות +
  unavailable מהתוכנית האחרונה; `prompt=true` כשהקפצה
  נדרשת ולא נדחתה. Dropbox נכנס לאיתור/אישור נפרד/סריקה
  עמוקה/מחיקה מכל המקורות כמו Drive/OneDrive.
- UI: כפתור ☁️ גדול בסרגל הצד עם תג, מודאל רחב עם כרטיס
  לכל ספק, הקפצה אוטומטית בפתיחה רק כש-`prompt` (חריגה
  יחידה לפתיחה נקייה, דרישת חיים), כפתור חבר גם במסך
  אישור מקורות, וכרטיס סריקת ענן לא מחובר פותח את מסך
  החשבונות במקום עבודה שנועדה להיכשל.
- ADB (`sources.adb_status`): חיפוש בכל המחשב לפני הורדה —
  נתיב נשמר (`~/.photo_sorter/adb-path.json`), PATH כולל
  PATH מהרישום, `ANDROID_HOME`/`ANDROID_SDK_ROOT`, מיקומי
  התקנה מהרישום, תיקיות SDK מוכרות, וחיפוש BFS מוגבל-זמן
  (25 שניות) בתיקיות משתמש/כוננים עם עדיפות לתיקיות
  `platform-tools`/`sdk`/`android`; תיקיות מסונכרנות
  ומערכת מדולגות, שמות בלבד. `install_platform_tools`
  מריץ חיפוש מלא קודם: נמצא = מחזיר קיים, לא מוריד כלום.
  הממשק מציג נתיב+מקור של ADB קיים.

## 2.1.0 — חיבור ענן רגיל דרך rclone, בלי מפתחים

- `cloud.py`: `connect(service, mode="regular")` הוא ברירת
  המחדל ל-google/microsoft/dropbox. `_rclone_connect` מריץ
  `rclone config create` עם הלקוח המובנה של rclone
  (OneDrive/Dropbox בלי client_id; Google עם
  `scope=drive config_shared_client_id=true`), קונפיג מבודד
  `~/.photo_sorter/rclone.conf`, remotes
  `photo_gallery_*`. מסך ההסכמה אומר rclone — בכנות בממשק.
  חיבור חוזר כושל משחזר את הקונפיג הקודם. פלט rclone
  מסונן מטוקנים לפני לוג/ממשק.
- `find_rclone` מחפש קיים קודם (תיקיית הגלריה, PATH,
  WinGet, Program Files, מיקומים מוכרים) ולא מוריד.
  `_download_rclone` רק ממשימת חיבור מאושרת, מהכתובת
  הרשמית `downloads.rclone.org`, עם בדיקת SHA256 מול
  `SHA256SUMS` כשזמינה, מחלץ רק את הבינארי.
- איתור/הורדה/מחיקה עוברים דרך rclone כשה-remote קיים
  (`lsjson -R --files-only` מטא-דאטה בלבד, `copyto`,
  `deletefile`); מזהי עותק `rclone:<path>` מבדילים מחיבור
  מתקדם ישן, שממשיך לעבוד. ניתוק מוחק remote מקומי בלבד.
- UI/API: `POST /api/cloud/connect {mode}`; ברירת מחדל
  regular בלי שום הגדרה. Client ID אישי מקופל ב-`<details>`
  מתקדם בלבד, עם כפתור חיבור מתקדם נפרד. `accounts_state`
  מחזיר `connection_method/advanced_configured/rclone`.
- CLI: `cloud-auth <service>` רגיל; `--advanced` לאישי.
- מגבלות כנות: לקוח משותף עלול להיות מוגבל קצב; Google
  פורשת את הלקוח המשותף של Drive במהלך 2026. iCloud/
  Samsung/Google Photos בלי OAuth חיצוני לספרייה — לא
  להבטיח חיבור שלא קיים.

## 2.1.1 — תיקון mode בחיבור ענן

- `Gallery.cloud_connect(service, mode="regular")` תואם עכשיו
  ל-`POST /api/cloud/connect {service, mode, confirm}` ול-UI.
  regular מנורמל כברירת מחדל, advanced נשמר כמתקדם, והמצב
  עובר ל-job options ומשם ל-`cloud.connect(service, mode=...)`.
  regular לא דורש config/Client ID; advanced כן.

## 2.1.2 — התקנת rclone עמידה ל-403

- `downloads.rclone.org` (CDN) מחזיר **403 ל-User-Agent של
  python-urllib**; אצל חיים ב-2.1.1 זה הרג את חיבור OneDrive
  לפני פתיחת חלון Microsoft. `_http` שולח עכשיו UA של דפדפן
  כברירת מחדל, והורדות rclone עם `_RCLONE_DL_HEADERS` מפורש.
- `_download_rclone` מנסה שלוש דרכים רשמיות בסדר:
  `downloads.rclone.org` (SHA256SUMS) → GitHub release אחרון
  של `rclone/rclone` דרך API (asset `rclone-v*-<os>-<arch>.zip`,
  SHA256SUMS כשקיים) → WinGet `Rclone.Rclone` ב-Windows
  (`--silent --accept-*-agreements`). כשל בכל הדרכים = שגיאה
  בעברית עם כל הניסיונות + התקנה ידנית מ-rclone.org/downloads.
- חיפוש קיים הורחב: `PHOTO_SORTER_RCLONE`, PATH מהרישום,
  WinGet Packages (glob רקורסיבי)/Links, Scoop, Chocolatey,
  `~/tools`, `~/bin`, `C:\rclone`, וב-`ensure_rclone` גם
  `_rclone_deep_search` מוגבל-זמן בתיקיות משתמש (מטמון שלילי
  10 דקות; `find_rclone` נשאר מהיר ל-accounts_state).


## 2.2.0 — כמה חשבונות ענן + כמה טלפונים במקביל

### חשבונות מרובים (`cloud.py`)
- עד 2.1.2: חשבון אחד לכל שירות (remote יחיד
  `photo_gallery_*`, טוקן יחיד, מקור יחיד). מ-2.2.0: כמה
  חשבונות Microsoft/Google/Dropbox במקביל, רגיל בלחיצה דרך
  rclone (בלי Azure/כרטיס/Client ID) או מתקדם עם Client ID
  אישי (טוקן נפרד לכל חשבון ב-`tokens.json` במבנה
  `{service: {accounts: {id: token}}}`; מבנה שטוח ישן נקרא
  כחשבון הראשון).
- **מיגרציה:** החשבון הראשון הוא `main` ושומר את שמות 2.1.x
  בדיוק — remote `photo_gallery_onedrive`, מקור אינדקס
  `onedrive`, מראה `cloud_mirror/onedrive`, ו-`cloud_id`
  בפורמט `rclone:<path>`. `_ensure_registry()` מגלה remote/
  טוקן קיים ורושם אותו ב-`~/.photo_sorter/cloud_accounts.json`
  כחשבון ראשון, בלי לגעת ב-remote עצמו. עדכון לעולם לא מנתק
  חיבור קיים.
- חשבון נוסף: id אקראי `acct-xxxxxx` (לא ממוחזר), remote
  `photo_gallery_<svc>_acct_xxxxxx`, מקור
  `onedrive:acct-xxxxxx` / `google-drive:acct-...` /
  `dropbox:acct-...`, מראה `cloud_mirror/onedrive-acct-...`,
  ו-`cloud_id` בפורמט `rclone:acct-xxxxxx:<path>`. כך אותה
  תמונה בשני חשבונות היא שני עותקים נפרדים באינדקס, באישור
  מקורות (אישור ענן נפרד לכל מקור-חשבון), בסימון נעלמות
  (`scan_files` לפי source מדויק) ובמחיקה (הולכת רק לחשבון
  של העותק; `_rclone_delete/download` מסרבים חשבון לא תואם).
  לעולם אל תחזור ל-fallback לחשבון אחר של אותו שירות:
  `_require_account_connection` נכשל בקול אם החשבון הספציפי
  לא מחובר.
- `connect(service, mode, account_id=None, add=False)`:
  בלי כלום = ראשון (התנהגות ישנה), `add=True` = חשבון חדש,
  `account_id` = חיבור מחדש של אותו חשבון. כשל בחיבור משחזר
  את `rclone.conf` הקודם — חשבונות אחרים לא נגעו.
  `disconnect(service, account_id)` מנתק רק חשבון אחד.
  שם/מייל: מטוקן מתקדם, או best-effort מטענות JWT של
  Microsoft ב-remote; אחרת "חשבון N" + שם תצוגה שהמשתמש
  קובע (`rename_account`, נשמר ב-registry המקומי בלבד).
- `core.parse_cloud_source/is_cloud_source` הם מקור האמת
  לפענוח מקור-חשבון; `cloud.source_label` נותן תווית עם שם
  החשבון. `accounts_state` מחזיר `accounts[]` לכל ספק;
  Google Photos חולק את חשבונות Google (קריאה בלבד בכרטיס).
- CLI: `cloud-auth <svc> --add|--account <id>`,
  `cloud-disconnect <svc> --account <id>`,
  `cloud-scan <svc> [--account <id>]` (ברירת מחדל: כל
  החשבונות, כל אחד בנפרד), `cloud-accounts` מפרט חשבונות.

### טלפונים מרובים (`sources.py`)
- עד 2.1.2 נסרק רק `devices[0]` ומצבי unauthorized/offline
  הוסתרו. מ-2.2.0 `sources.phones_state()` מחזיר ADB
  (קיים-קודם כמו 2.0.0 + נתיב/מקור/מה נבדק) וכל טלפון
  מ-`adb devices -l` עם serial/דגם/USB-Wi-Fi/סטטוס
  (`device`/`unauthorized`/`offline`/...) + פעולה בעברית לכל
  מצב + הוראות (USB debugging, RSA, Wi-Fi). דגמים נשמרים
  ב-`~/.photo_sorter/phones.json` לתוויות מקור.
- כל טלפון מקור `adb:<serial>` + מראה `phone_mirror/<serial>`
  (כבר היה; עכשיו איתור/סריקה/אישור/נעלמות/מחיקה עוברים על
  **כל** הטלפונים המוכנים, או אחד ספציפי ב-`options.serial`).
  מחיקה מכל המקורות מוחקת כל עותק מהטלפון שלו; CLI
  `adb-delete`/`adb-pull` עם כמה טלפונים דורש `--serial`.
  אותו טלפון ב-USB וב-Wi-Fi = שני serial-ים ב-ADB; התיעוד
  אומר לסרוק אחד.
- Wi-Fi ADB: `adb_connect_wifi(address, pair_address,
  pair_code)` — צימוד אנדרואיד 11+ (`adb pair`) ואז
  `adb connect`; הקוד משמש פעם אחת ולא נשמר/נרשם. כתובות
  מאומתות `host:port` לפני הרצה.
- UI: כרטיס טלפונים בראש מסך החשבונות (סטטוס, רשימה,
  הוראות מקופלות, Wi-Fi, בדוק שוב, התקנת ADB רק אם חסר),
  שורת חשבון לכל חשבון ענן עם איתור/חבר-מחדש/שם/נתק-זה,
  וכפתור "הוסף חשבון נוסף". API: `GET /api/phones`,
  `POST /api/phones/connect-wifi`, `POST /api/cloud/connect
  {account_id, add}`, `disconnect {account_id}`,
  `POST /api/cloud/rename` — כולם עם `confirm` מפורש.
- בדיקה יבשה 2.2.0: rclone/ADB מדומים, שני חשבונות לאותו
  שירות עם אותה תמונה, ניתוק אחד לא פוגע בשני, מיגרציית
  חיבור 2.1.2, שני טלפונים מוכנים + unauthorized, Wi-Fi,
  איתור/אישור/עומק לחשבון אחד ולשני טלפונים, מחיקה לכל
  מקור, ו-HTTP smoke. בלי תמונות/חשבונות אמיתיים.

## 2.2.1 — דיאלוג אישור ריק: איתור 0 לא דורס ולא נעלם

- באג: איתור שהחזיר 0 (טלפון מוכן / חשבון ענן / היקף לא מוכר)
  שמר תוכנית ריקה מעל תוכנית טובה, ו-`showApproval` הציג
  "אותרו 0" + רשימת מקורות ריקה, למרות אינדקס מלא.
- `sources.adb_phone_inventory`: שורש `/sdcard/` (trailing
  slash — `/sdcard` הוא symlink ל-`/storage/emulated/0`
  בסמסונג/toybox find עלול לא לרדת בו), קבוצת `-iname`
  בסוגריים `\( ... \)`, בלי `2>/dev/null` (returncode/stderr
  נרשמים), סינון סיומות חוזר בפייתון, וב-0 fallback ל-plain
  find על `/storage/emulated/0/` + `PHONE_KNOWN_DIRS`.
  dedupe מנרמל `/storage/emulated/0/X` ל-`/sdcard/X`.
- `webapp._discover`: נרמול scope aliases, scope לא מוכר =
  `all` עם אזהרה (לא תוכנית ריקה); תיקייה נסרקת רק כשנתיב
  לא ריק (`Path("")` הוא `.`); כל מקור שהחזיר 0 (pc / טלפון
  מוכן / כל חשבון ענן בנפרד / serial מבוקש לא מוכן) נכנס
  ל-`unavailable` עם סיבה+action. מראת Wi-Fi serial מנוקה
  מתווים לא חוקיים ל-Windows (מקור נשאר `adb:<serial>`).
- תוכנית ריקה לא דורסת תוכנית קודמת עם items: נשמר
  `last_empty_discovery {scope, unavailable, indexed_total}`
  על התוכנית הקודמת, המקורות הקודמים נשארים לאישור.
  `plan_state` מחזיר `indexed_total/indexed_sources` תמיד;
  הדיאלוג מציג אותם, סיבות לכל מקור ריק, כפתור איתור-בכל-
  המקורות, ו-approve-ok מושבת בלי מקור מסומן.
  `approve_plan` מסרב תוכנית בלי items.
- בדיקה יבשה 2.2.1: ADB מדומה (/sdcard 0+שגיאה → fallback
  מוצא), תוכנית טובה + איתור טלפון ריק (נשמרת+סיבה), scope
  לא מוכר, חשבון OneDrive ריק, approve ריק נדחה.

## 2.2.2 — אין חלון שחור, אין לולאות

- `photo_sorter/procutil.py`: `run_hidden`/`popen_hidden` — הדרך היחידה להריץ subprocess. ב-Windows: `CREATE_NO_WINDOW` + `STARTUPINFO` מוסתר + stdin DEVNULL. אסור `subprocess.run/Popen` ישיר מחוץ ל-procutil (adb/rclone/tasklist/pip/PowerShell הבהבו קונסול תחת pythonw).
- `sources.phones_state` במטמון 8 שניות (force_search עוקף) — פולינג UI לא מריץ `adb devices` כל שנייה. פולינג משימה ב-JS: 1.5 שניות.
- restart עדכון: `threading.Event` חד-פעמי ב-`run_web._restart`; קריאה חוזרת לא מפעילה שרת נוסף.


## 2.3.0 — סנכרון רקע בלי מסך פתוח

עובדות Android שעליהן זה בנוי: ADB מורשה (RSA "always allow")
יכול `shell`/`pull` מ-`/sdcard` כשהמסך כבוי/נעול, **אחרי**
פתיחת נעילה ראשונה מאז הפעלה מחדש (AFU). לפני פתיחה ראשונה
(BFU) אחסון מוצפן-אישורים לא זמין, וחלק מהיצרנים חוסמים גם
אחר כך — לכן: נסה inventory קודם בלי להעיר מסך; רק 0+נעול
=> `wait_for_phone_unlock` (הוראה, עד 10 דקות, המשך אוטומטי,
בלי עקיפת PIN/ביומטרי). `phone_power_state` קורא
`dumpsys power/window policy/battery` + settings; פרסר טהור
`parse_phone_power` לבדיקות.

- **Watcher רקע** (`Gallery._phone_background_watcher`, כל
  60 שניות, רק אם `phone_background_sync` דולק באישור):
  `adb_mdns_connect` כל 5 דקות (גילוי `_adb-tls-connect._tcp`,
  חיבור לטלפון מצומד בבית בלי IP:port ידני), ואז
  `background_sync_decision` (טהורה): מוכן + (בטעינה או
  Wi-Fi) + אופציית לילה 22–07 + קירור 4 שעות/טריגר הופעה
  חדשה => משימת `phone` אינקרמנטלית אחת, `phone_background_last`
  נשמר ב-settings. מסך נעול לא חוסם.
- **Keep-awake** (`PhoneKeepAwake`, אופציונלי באישור נפרד,
  ברירת מחדל כבוי): `svc power stayon true`, הארכת
  `screen_off_timeout`, wakeup תקופתי (KEYCODE_WAKEUP; אין
  wake lock של shell). ערכים קודמים משוחזרים ב-`__exit__`
  גם בשגיאה. לא פותח נעילה.
- **ענן כמקור:** OneDrive/Dropbox camera-upload + חשבון מחובר
  בגלריה עובדים כשהטלפון כבוי; Google Photos API לא רואה
  ספרייה קיימת (Takeout). מתועד בממשק/הוראות.
- **אפליקציית ליווי:** לא נבנתה כי לא נדרשת לדרך ADB+ענן.
  תידרש רק להעברה בלי מחשב דולק ובלי ענן, או BFU: אז
  WorkManager/MediaStore + הרשאות תמונות/התראות/פטור
  אופטימיזציית סוללה + ערוץ העלאה למחשב/ענן, התקנה וחתימה.
  זו החלטת מוצר נפרדת, לא הבטחה שקטה.
- הגדרות: `phone_keep_awake`, `phone_background_sync`,
  `phone_background_night_only`, `phone_background_last`
  ב-`settings.json`; `POST /api/settings` חלקי (לא דורס
  הגדרות אחרות); `POST /api/phones/mdns-connect` עם confirm.

## 2.3.1 — התקדמות חיה בתוך צ'אנק

- באג UX: `_deep` עדכן `done/done_cost/current` רק בסוף צ'אנק
  (250 תמונות, דקות בהעברת טלפון), אז הבאנר נראה קפוא וקפץ
  בין צ'אנקים. `LiveChunkProgress` (`webapp.py`) מקדם
  `done/done_cost` תמונה-תמונה בשלושת שלבי הצ'אנק
  (transfer -> scan/hash -> tag), במשקולות לפי מה שהצ'אנק
  באמת צריך (יש העברה? תיוג כבד?), מונוטוני, עם throttle
  ~0.5 שניות לכתיבות job (ה-UI עושה poll כל 1.5 שניות).
  `heartbeat` לפני כל תמונה מציג את שמה בלי לספור אותה.
- `Job` חושף `chunk_done/chunk_total/updated_ago_sec`
  (`last_activity` מתעדכן בכל `set_progress`/`say`); הבאנר
  מראה "בתוך הצ'אנק: <שלב> n/250", אחוז עם עשרונית,
  "עודכן לפני X שניות", וקצב <1/שנייה כתמונות/דקה.
- ETA/קצב מהמונה החי: `as_dict` משתמש ב-`done_cost` החי
  (הנותר מתכווץ תוך צ'אנק), לפני צ'אנק גמור ראשון קצב
  זמני מ-`done_cost/elapsed`, וקצב מומר מיחידות-עלות
  לתמונות/שנייה. `observe_chunk` בסוף צ'אנק נשאר כמקודם.
- `scan_files` מקבל `progress(i, n)` מה-`_deep` (היה קיים
  ב-core, לא חובר). בלי שינוי סכמה/אינדקס/מחיקה.

## 2.4.0 — עבודת רקע אמיתית (`background.py`)
- תיוג מנועים: תור קבוע `bg_jobs` ב-SQLite, supervisor מנותק
  (pythonw, DETACHED, below-normal) שמפעיל N workers (2–4 לפי
  ליבות, `PHOTO_SORTER_WORKERS` לעקיפה). סגירת חלון/שרת לא
  עוצרת; `active_job` מתחבר מחדש מה-DB. שלב fast
  (quality/animals/objects/body-pose) לפני heavy (ocr/nsfw),
  barrier לפי סדר התור. shard דטרמיניסטי crc32(path)%workers,
  done counter אטומי, heartbeat+rate מדוד לכל worker, שחזור
  מ-worker מת דרך `engine_done` (ריצה חוזרת מדלגת על גמורות).
- `engines.EngineTagger.tag_batch`: YOLO אחד לחיות+אובייקטים,
  predict באצווה imgsz=640, CUDA half כשיש, pose באצווה,
  quality ב-thread pool. `EngineDone.mark_many` טרנזקציה אחת.
  אינדקס WAL+busy_timeout; `upsert_many` קורא רק נתיבי האצווה.
- סריקה עמוקה: העברת ADB/ענן ThreadPool(4), תיוג מנועים
  מהיר באצווה לצ'אנק; כבד נשאר לשלב הרקע הכבד.
- משימה מתוזמנת Windows `PhotoGalleryBackgroundWorker`
  (schtasks, כל 10 דקות, pythonw מוסתר) — רק באישור מפורש
  בממשק/CLI `--yes`. CLI: `background-worker [--shard N]`,
  `background status|install-task|remove-task|benchmark`.
- תור משימות UI: `HEAVY_KINDS` אחד בכל פעם, השאר `queued`
  ומתחילים ב-`_pump_queue`; אינטראקטיבי (`cloud_auth_*`,
  התקנות) תמיד מיד במקביל. `/api/jobs/active` לרצועת המשימות.
