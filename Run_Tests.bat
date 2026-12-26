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
%PY% -c "import numpy, rasterio"
if errorlevel 1 (
    echo.
    echo The tests did not run because NumPy or rasterio is missing.
    echo Connect to the internet and open this file again.
    pause
    exit /b 1
)
%PY% -m unittest discover -s tests -p "test_*.py" -v
set RESULT=%errorlevel%
pause
exit /b %RESULT%
