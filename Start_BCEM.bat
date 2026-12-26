@echo off
setlocal
cd /d "%~dp0"
set PY=python
where py >nul 2>nul
if not errorlevel 1 set PY=py -3
%PY% -c "import numpy, rasterio" >nul 2>nul
if errorlevel 1 (
    echo Installing the packages that BCEM needs. This happens once and needs internet.
    %PY% -m pip install -r requirements.txt
)
%PY% -m src.cem2d_python.gui
if errorlevel 1 (
    echo.
    echo BCEM could not start. Install Python 3.12 or newer with Tkinter.
    echo The first start also needs internet.
    echo Ensure this file is inside the extracted BCEM project folder.
    pause
)
endlocal
