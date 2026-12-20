@echo off
cd /d "%~dp0"
rem Pick the first Python that has (or can install) pygame. Very new Pythons have no pygame build yet.
for %%P in ("python" "py -3.13" "py -3.12" "py -3.11" "py -3.10" "py -3") do (
  %%~P -c "import pygame" >nul 2>nul && (set "PY=%%~P" & goto :run)
)
for %%P in ("python" "py -3.13" "py -3.12" "py -3.11" "py -3.10" "py -3") do (
  %%~P -m pip install --quiet pygame >nul 2>nul && %%~P -c "import pygame" >nul 2>nul && (set "PY=%%~P" & goto :run)
)
echo No Python with pygame found. Install Python 3.12 from python.org and tick "Add python.exe to PATH".
pause
exit /b 1
:run
%PY% launcher.py
