@echo off
chcp 65001 >nul
cd /d "%~dp0.."
if not exist venv\Scripts\python.exe ( echo Спершу запустіть SETUP.bat & pause & exit /b 1 )
cd templates\intro
..\..\venv\Scripts\python.exe gen_intro.py %*
start "" .
pause
