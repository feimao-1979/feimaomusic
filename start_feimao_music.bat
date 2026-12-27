@echo off
title FeiMao Music
cd /d D:\musicdl
set PYTHONPATH=D:\musicdl
"C:\Users\88983\.workbuddy\binaries\python\envs\default\Scripts\python.exe" -u "D:\musicdl\launch_gui.py"
if %errorlevel% neq 0 (
    echo.
    echo Launch failed. See D:\musicdl\launch_error.log
    pause
)
