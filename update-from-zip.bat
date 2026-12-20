@echo off
chcp 65001 >nul
cd /d %~dp0
title עדכון גלריית התמונות שלי מ-ZIP
if "%~1"=="" (
  echo גרור קובץ ZIP של עדכון על הקובץ הזה, או הרץ:
  echo   update-from-zip.bat "C:\path\photo-sorter.zip"
  pause
  exit /b 1
)
python -m photo_sorter update --zip "%~1"
echo.
echo אם העדכון הצליח: סגור את הגלריה מהכפתור בממשק ופתח שוב מהאייקון בשולחן העבודה.
pause
