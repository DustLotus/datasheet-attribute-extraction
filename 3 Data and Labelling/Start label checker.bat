@echo off
title Label checker
cd /d "%~dp0"
set PY=py -3.13
%PY% -c "import sys" 2>nul || set PY=py -3
%PY% -c "import pymupdf, openpyxl" 2>nul
if errorlevel 1 (
  echo This Python is missing PyMuPDF or openpyxl:
  %PY% -c "import sys; print(sys.executable)"
  echo Installing them now, one moment...
  %PY% -m pip install --user pymupdf openpyxl
)
echo Starting the label checker. It opens in your browser.
echo Close this window when you are done (your answers are already saved).
%PY% check_app.py %*
if errorlevel 1 pause
