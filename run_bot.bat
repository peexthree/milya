@echo off
cd /d "%~dp0"
echo Zapusk bota Milyatbot. Zakrytie okna ostanovit bota.
.venv\Scripts\python.exe -m app.bot
pause
