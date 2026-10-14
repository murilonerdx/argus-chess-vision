@echo off
rem Instala tudo (uv, Python, dependencias, Stockfish) numa unica execucao. Downloads ficam em vendor\.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
if errorlevel 1 (echo. & echo Instalacao com problemas - veja as mensagens acima.) else (echo. & echo Pronto! Use run.cmd para abrir o ARGUS.)
pause
