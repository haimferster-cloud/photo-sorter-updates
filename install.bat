@echo off
chcp 65001 >nul
cd /d %~dp0
title התקנת גלריית התמונות שלי
echo מתקין Pillow...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
echo.
echo יוצר אייקון על שולחן העבודה...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0create-shortcut.ps1"
echo.
echo למודל CLIP מקומי (אופציונלי, מומלץ):
echo   python -m pip install open-clip-torch
echo לתיוג פנים אמין מקומי (אופציונלי, מומלץ):
echo   python -m pip install insightface onnxruntime opencv-python-headless
echo.
echo סיום! לחץ פעמיים על "גלריית התמונות שלי" בשולחן העבודה,
echo או הרץ run-gui.bat
pause
