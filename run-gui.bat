@echo off
rem פותח את הגלריה בלי חלון שחור (משגר שקט). לסגירה: כפתור היציאה בממשק.
cd /d %~dp0
start "" wscript.exe "%~dp0run-gallery.vbs"
