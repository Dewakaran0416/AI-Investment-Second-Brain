@echo off
REM Weekly/daily offline refresh: imports every new file in data\raw, re-maps trends, re-analyses.
REM Windows Task Scheduler -> Create Basic Task -> Action: Start a program -> this file.
cd /d %~dp0..
call .venv\Scripts\activate.bat
python main.py backup >> logs\refresh.log 2>&1
python main.py refresh >> logs\refresh.log 2>&1
