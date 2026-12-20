@echo off
chcp 65001 >nul
cd /d %~dp0
rem בונה EXE ל-Windows עם האייקון והגלריה. יש להריץ על Windows עצמו
python -m pip install pyinstaller Pillow
python -m PyInstaller --onefile --noconsole --name "גלריית התמונות שלי" --icon icon.ico --collect-all PIL --add-data "photo_sorter\web;photo_sorter\web" photo_sorter\__main__.py
echo.
echo ה-EXE נמצא בתיקיית dist
echo שימוש: הרץ אותו עם gui לפתיחת הגלריה
pause
