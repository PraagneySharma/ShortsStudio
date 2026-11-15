@echo off
setlocal
cd /d "%~dp0"

py -3.13 -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto failed

py -3.13 -m PyInstaller --noconfirm --clean ShortsStudio.spec
if errorlevel 1 goto failed

echo.
echo Windows app built: "%~dp0dist\Shorts Studio\Shorts Studio.exe"
pause
exit /b 0

:failed
echo The build failed. Check the output above.
pause
exit /b 1
