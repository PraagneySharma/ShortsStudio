@echo off
rem Makes and uploads today's Shorts once. The scheduled task runs the same command.
cd /d "%~dp0"
py -3.13 -m shorts_builder daily run %*
pause
