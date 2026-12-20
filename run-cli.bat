@echo off
chcp 65001 >nul
cd /d %~dp0
python -m photo_sorter --help
echo.
echo דוגמאות:
echo   python -m photo_sorter scan "C:\Users\%USERNAME%\Pictures" --clip
echo   python -m photo_sorter adb-pull --scan
echo   python -m photo_sorter search "אני+בחורה"
echo   python -m photo_sorter recommend
cmd /k
