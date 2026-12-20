@echo off
chcp 65001 >nul
cd /d %~dp0
title גלריית התמונות שלי - מצב דיבוג (חלון שחור)
echo מצב דיבוג: השרת רץ בחלון הזה. לשימוש רגיל לחץ על האייקון בשולחן העבודה.
python -m photo_sorter gui
pause
