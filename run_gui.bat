@echo off
REM Abre a interface do runner Cypress (Python + Tkinter).
cd /d "%~dp0"
set ELECTRON_RUN_AS_NODE=
python runner_gui.py
if errorlevel 1 pause
