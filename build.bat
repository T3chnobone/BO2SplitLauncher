@echo off
rem Builds BO2SplitLauncher.exe. Needs Python 3.9 to 3.13 from python.org (tick "Add python.exe to PATH").
cd /d "%~dp0"
call :findpy || goto :fail
%PY% -m pip install --upgrade pyinstaller || goto :fail
%PY% -m PyInstaller --noconfirm --onefile --windowed --name BO2SplitLauncher --add-binary "xinput1_3.dll;." launcher.py || goto :fail
copy /y dist\BO2SplitLauncher.exe BO2SplitLauncher.exe >nul
echo.
echo Built BO2SplitLauncher.exe in this folder.
pause
exit /b 0
:fail
echo.
echo Build failed. Make sure Python 3.9 to 3.13 is installed and on PATH.
pause
exit /b 1

:findpy
rem Pick the first Python that has (or can install) pygame. Very new Pythons have no pygame build yet.
for %%P in ("python" "py -3.13" "py -3.12" "py -3.11" "py -3.10" "py -3") do (
  %%~P -c "import pygame" >nul 2>nul && (set "PY=%%~P" & exit /b 0)
)
for %%P in ("python" "py -3.13" "py -3.12" "py -3.11" "py -3.10" "py -3") do (
  %%~P -m pip install --quiet pygame >nul 2>nul && %%~P -c "import pygame" >nul 2>nul && (set "PY=%%~P" & exit /b 0)
)
echo No Python with pygame found.
exit /b 1
