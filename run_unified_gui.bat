@echo off
cd /d "%~dp0"
if exist "%~dp0dist\Shorts Studio\Shorts Studio.exe" (
    start "" "%~dp0dist\Shorts Studio\Shorts Studio.exe"
    exit /b 0
)
echo Shorts Studio.exe is not built. Starting the Python development version.
py -3.13 -m shorts_builder
if errorlevel 1 (
    echo Install studio dependencies: py -3.13 -m pip install -r requirements.txt
    pause
)
