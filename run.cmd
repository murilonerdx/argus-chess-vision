@echo off
rem Abre o ARGUS Chess Vision (requer install.cmd executado antes).
if not exist "%~dp0.venv\Scripts\pythonw.exe" (echo Rode install.cmd primeiro. & pause & exit /b 1)
start "" "%~dp0.venv\Scripts\pythonw.exe" -m argus %*
