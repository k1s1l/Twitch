@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Clipper

where python >nul 2>nul
if errorlevel 1 (
  echo Python не найден. Установи Python 3.12 с python.org и поставь галочку "Add Python to PATH".
  pause
  exit /b
)
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo FFmpeg не найден. Выполни в PowerShell: winget install Gyan.FFmpeg
  echo Потом закрой это окно и запусти снова.
  pause
  exit /b
)

if not exist ".venv\Scripts\python.exe" (
  echo Первый запуск: устанавливаю нужные библиотеки, это займёт минуту...
  python -m venv .venv
)
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
rem yt-dlp часто обновляется под изменения Twitch, держим его свежим
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -U yt-dlp

".venv\Scripts\python.exe" app.py
pause
